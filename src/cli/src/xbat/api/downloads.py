import json
import tempfile
from collections.abc import Callable
from pathlib import Path

import requests


def write_download(
    response: requests.Response,
    output_path: Path,
    progress_callback: Callable[[float], None] | None = None,
    *,
    validate_json: bool = False,
) -> Path:
    """Replace the target only after a successful, complete download."""

    content_length = response.headers.get("content-length")

    total = int(content_length) if content_length is not None else None

    encoded = (response.headers.get("content-encoding", "identity").lower()
               != "identity")

    downloaded = 0
    temp_path: Path | None = None

    try:
        with tempfile.NamedTemporaryFile(
                mode="wb",
                dir=output_path.parent,
                delete=False,
        ) as handle:

            temp_path = Path(handle.name)

            for chunk in response.iter_content(chunk_size=8192):
                if not chunk:
                    continue

                handle.write(chunk)
                downloaded += len(chunk)

                if progress_callback and total and not encoded:
                    progress_callback(min(downloaded / total, 1.0))

        if total is not None and not encoded and downloaded != total:
            raise requests.exceptions.ChunkedEncodingError(
                f"Incomplete download: expected {total} bytes, "
                f"got {downloaded}.")

        if validate_json:
            with temp_path.open(encoding="utf-8") as handle:
                json.load(handle)

        if progress_callback:
            progress_callback(1.0)

        temp_path.replace(output_path)

        return output_path

    finally:
        if temp_path is not None:
            temp_path.unlink(missing_ok=True)
