#! /usr/bin/env python3
"""Build a one-file executable with the project's locked environment."""

import shutil
import subprocess
import sys
from pathlib import Path


def main() -> None:
    uv_path = shutil.which("uv")
    if uv_path is None:
        print('Error: "uv" command not found.', file=sys.stderr)
        raise SystemExit(1)

    project_root = Path(__file__).resolve().parent
    launcher = project_root / "src" / "xbat_cli_launcher.py"
    if not launcher.is_file():
        raise FileNotFoundError(launcher)

    cmd = [
        uv_path,
        "run",
        "--project",
        str(project_root),
        "--locked",
        "python",
        "-m",
        "nuitka",
        "--onefile",
        "--follow-imports",
        f"--output-dir={project_root / 'dist'}",
        "--output-filename=xbat.bin",
        str(launcher),
    ]
    raise SystemExit(
        subprocess.run(cmd, cwd=project_root, check=False).returncode)


if __name__ == "__main__":
    main()
