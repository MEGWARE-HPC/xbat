# xbat Command Line Interface (CLI)

## Quickstart

1. Install [uv](https://docs.astral.sh/uv/).
2. Set up the project by running `uv sync --locked`.
3. _Optionally_, create a `.env` configuration file from `.env.example` and test the CLI by running `uv run --env-file .env xbat --help`.
4. Package the app with `uv build --wheel`.

## Development

- Upgrade dependencies by running `uv sync --upgrade` and `uv lock --upgrade`.
- Run `uvx ruff check --fix` and `uvx ruff format .` to reformat the code.
- Use `uv run mypy ./src/` to perform static type checking.
- Run `uv run python -m unittest discover -s tests -v` for local regression tests.

## Installation

1. Using [pipx](https://pipx.pypa.io/stable/) and `pipx install ./dist/xbat_cli*.whl` the application can be installed in an isolated environment.
2. For development, run with `uv run --env-file .env xbat ...`. If using an installed CLI, export only the non-secret connection settings in your shell profile; do not persist passwords or tokens there.

## Advanced Topics

### Stand-alone Executable

To use the xbat CLI without relying on Python being installed on the system, compile a stand-alone binary using [Nuitka](https://nuitka.net/) by running `python3 build-standalone.py`, which creates `./dist/xbat.bin`.  
:warning: This may take roughly 30 minutes and the resulting file is over 50 MB instead of 5 kB for the python binary package.

### Locked Down xbat

If the xbat API and Web UI are only accessible via the system that running them, enable local port forwarding.  
Your `$HOME/.ssh/config` should have an entry for connecting to the system without a password:

```ssh
Host xbat-host
    HostName example.org
    User alice
    IdentityFile ~/.ssh/id_ed25519
```

Before using the CLI, export `XBAT_SSH_FORWARDING_TARGET="xbat-host"`. Set `XBAT_BASE_URL` to the HTTP(S) endpoint as reachable from that SSH host (e.g. `http://localhost:7000`).  
Optionally, you can also export `XBAT_SSH_FORWARDING_PORT=1234`, if the remote port is not available locally. TLS verification remains enabled by default. For HTTPS tunneling, use a certificate valid for the forwarded address, or a separately configured tunnel/hostname with a trusted certificate. Use `--insecure` (or `XBAT_INSECURE=1`) only if you explicitly accept the TLS verification risk. Prefer an OS-backed keyring for interactive login; use an environment token on headless systems.

### Non-interactive Use

When running in CI, provide `XBAT_USER` and `XBAT_PASS` via the CI secret environment (do not interpolate secrets into shell source). Then:

```bash
token=$(xbat login --ci) || exit 1
export XBAT_ACCESS_TOKEN="$token"
unset token
xbat pull --job-id 249755 --output-path measurements.csv
```

JSON downloads select one metric (add `--group` when the name is ambiguous):

```bash
xbat pull --job-id 249755 --group cpu --metric FLOPS --json
```

Exports below node level require `--node`; job-level exports do not accept it.
If registration of a submitted Slurm job times out, check Slurm/XBAT using the printed Slurm job ID before submitting again. For headless plots, use `xbat plot metric measurements.json --output-path plot.png` (choose a table if necessary). Matplotlib's backend is not overridden by the CLI.

Roofline JSON retains the `node_benchmarks` and `jobs` structure and adds a `node_hashes_complete` flag to each exported job. CSV uses a single header with a `record_type` column (node or job), replacing the previous two concatenated tables. Roofline plotting uses per-node performance against single-node ceilings. Re-download old files without `performance_per_node`. Jobs with known incomplete node-hash metadata cannot be plotted against verified node ceilings.
