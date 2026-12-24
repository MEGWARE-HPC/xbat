import builtins
import os
from typing import Annotated

import typer
from rich import print

from ..app import app, handle_errors


@app.command(help="Update the xbat API access token.")
@handle_errors
def login(ci: Annotated[
    bool,
    typer.Option("--ci",
                 help="Use non-interactive mode (CI) and output token only."),
] = False, ):
    access_token: str | None = None
    user = os.getenv("XBAT_USER")
    password = os.getenv("XBAT_PASS")
    if not ci:
        print(
            f"[italic white]setting credentials for {app.instance_label}[/italic white]"
        )
    if ci and (not user or not password):
        raise ValueError(
            "When using the option --ci, credentials must be provided "
            "using the environment variables XBAT_USER and XBAT_PASS.")
    if not ci and user and password:
        print("[bold blue]Found credentials in environment![/bold blue]")
        access_token = app.api.authorize(user, password, not ci)
    if not access_token:
        user = user if ci else typer.prompt("User", default=user)
        password = password if ci else typer.prompt("Password",
                                                    hide_input=True)
        assert user, "User was None"
        assert password, "Password was None"
        access_token = app.api.authorize(user, password, not ci)
    if ci:
        builtins.print(access_token)
    else:
        print("Access token was updated.")
