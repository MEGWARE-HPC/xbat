import contextlib
import os
import shlex
import sys
from collections.abc import Callable
from functools import wraps
from pathlib import Path
from typing import Annotated, Any
from urllib.parse import urlparse

import click  # type: ignore[import-not-found]
import invoke.exceptions
import typer
from fabric import Connection  # type: ignore[import-untyped]
from invoke import Context
from rich import print

from .api import AccessTokenError, Api


def warn(*args: Any, category: str = "Warning", **kwargs: Any) -> None:
    print(f"[bold yellow]{category}:[/bold yellow]", *args, **kwargs, file=sys.stderr)


class App(typer.Typer):
    base_url: str
    instance_label: str
    local_port: int

    _api: Api | None = None

    connection: Connection | None = None
    forward_ctx: contextlib.ExitStack | None = None

    @property
    def api(self) -> Api:
        if self._api is None:
            raise RuntimeError("API client has not been initialized.")

        return self._api

    def __call__(self, *args: Any, **kwargs: Any) -> Any:
        try:
            try:
                return super().__call__(*args, **kwargs)
            finally:
                api = self._api
                self._api = None

                try:
                    if api is not None:
                        api.close()
                finally:
                    try:
                        if self.forward_ctx:
                            self.forward_ctx.close()
                    finally:
                        self.forward_ctx = None

                        if self.connection:
                            try:
                                self.connection.close()
                            finally:
                                self.connection = None
        except invoke.exceptions.ThreadException as e:
            if "Address already in use" in str(e):
                print(
                    f"[bold red]Error![/bold red] Local port {app.local_port} is already in use."
                )
                print(
                    "(Close the other application or use a different port: --ssh-forwarding-port <PORT>)"
                )
                raise SystemExit(1)
            raise

    def exec_cmd(self, cmd: str) -> tuple[int, str, str]:
        runner = self.connection if self.connection is not None else Context()
        result = runner.run(cmd, hide=True, warn=True)
        assert result is not None
        return result.exited, result.stdout.strip(), result.stderr.strip()

    def check_command_exits(self, command: str) -> bool:
        return self.exec_cmd(f"command -v {shlex.quote(command)}")[0] == 0

    def check_file_exists(self, path: Path | str) -> bool:
        if self.connection is None:
            return Path(path).is_file()
        return self.exec_cmd(f"test -f {shlex.quote(str(path))}")[0] == 0


app = App(
    no_args_is_help=True,
    context_settings={"help_option_names": ["-h", "--help"]},
    help="extended benchmarking automation tool (xbat) CLI.",
)


@app.callback()
def main(
    ctx: typer.Context,
    ssh_forwarding_target: Annotated[
        str | None,
        typer.Option(
            envvar="XBAT_SSH_FORWARDING_TARGET",
            help="SSH target for proxying xbat CLI through.",
        ),
    ] = None,
    ssh_forwarding_port: Annotated[
        int | None,
        typer.Option(
            envvar="XBAT_SSH_FORWARDING_PORT",
            help="Local port being forwarded. (Otherwise, use remote port.)",
        ),
    ] = None,
    base_url: Annotated[
        str, typer.Option(envvar="XBAT_BASE_URL")
    ] = "https://demo.xbat.dev",
    api_version: Annotated[str, typer.Option(envvar="XBAT_API_VERSION")] = "v1",
    access_token: Annotated[
        str | None,
        typer.Option(
            envvar="XBAT_ACCESS_TOKEN",
            help="Alternative to keyring (prefer XBAT_ACCESS_TOKEN over command-line tokens).",
        ),
    ] = None,
    insecure: Annotated[
        bool,
        typer.Option(
            "--insecure",
            envvar="XBAT_INSECURE",
            help="Disable HTTPS certificate verification (unsafe).",
        ),
    ] = False,
):
    # Plotting only reads local files; never open SSH/API connections here.
    if ctx.invoked_subcommand == "plot":
        return

    base_url = base_url.rstrip("/")
    try:
        configured_url = urlparse(base_url)
        remote_port = configured_url.port
        if remote_port is None:
            remote_port = 443 if configured_url.scheme == "https" else 80
        if not 1 <= remote_port <= 65535:
            raise ValueError("Remote port must be between 1 and 65535.")
    except ValueError as exc:
        raise typer.BadParameter(str(exc), param_hint="--base-url") from exc
    if (
        configured_url.scheme not in ("http", "https")
        or configured_url.hostname is None
        or configured_url.username is not None
        or configured_url.password is not None
        or configured_url.query
        or configured_url.fragment
    ):
        raise typer.BadParameter(
            "Expected an HTTP(S) URL without credentials, query or fragment.",
            param_hint="--base-url",
        )
    app.base_url = base_url
    app.instance_label = base_url
    app.local_port = (
        ssh_forwarding_port if ssh_forwarding_port is not None else remote_port
    )
    if not 1 <= app.local_port <= 65535:
        raise typer.BadParameter(
            "Port must be between 1 and 65535.", param_hint="--ssh-forwarding-port"
        )

    show_help = "-h" in sys.argv or "--help" in sys.argv
    if ssh_forwarding_target and not show_help:
        app.connection = Connection(ssh_forwarding_target)
        app.forward_ctx = contextlib.ExitStack()
        forward = app.connection.forward_local(
            app.local_port,
            remote_port=remote_port,
            remote_host=configured_url.hostname,
            local_host="127.0.0.1",
        )
        app.forward_ctx.enter_context(forward)
        app.base_url = configured_url._replace(
            netloc=f"127.0.0.1:{app.local_port}"
        ).geturl()
        app.instance_label += (
            f" ({app.local_port}:{ssh_forwarding_target}:{remote_port})"
        )

    app._api = Api(
        app.instance_label,
        app.base_url,
        api_version,
        access_token,
        verify_ssl=not insecure,
    )


def handle_errors(func: Callable) -> Callable:

    @wraps(func)
    def wrapper(*args: Any, **kwargs: Any) -> Any:
        try:
            return func(*args, **kwargs)
        except Exception as e:
            if isinstance(e, typer.Exit):
                sys.exit(e.exit_code)
            if isinstance(e, click.exceptions.Abort):
                raise
            print("[bold red]Error![/bold red]", e, file=sys.stderr)
            if isinstance(e, AccessTokenError) and e.no_credentials:
                app_name = os.path.basename(sys.argv[0])
                print(
                    f"Authenticate by running [green]{app_name} login[/green]!",
                    file=sys.stderr,
                )
            raise typer.Exit(code=1)

    return wrapper


@handle_errors
def validate_access_token() -> None:
    app.api.validate_access_token()


def require_valid_access_token() -> Callable:

    def decorator(func: Callable) -> Callable:

        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> Any:
            validate_access_token()
            return func(*args, **kwargs)

        return wrapper

    return decorator
