"""Check site overrides in release ZIPs without printing their contents."""

from pathlib import Path
import sys
from zipfile import BadZipFile, ZipFile


def verify(archives: list[str]) -> None:
    expected = (Path(__file__).resolve().parents[1] / "shared" / "data.json").read_bytes()
    for path in archives:
        with ZipFile(path) as archive:
            if archive.namelist().count("data.json") != 1 or archive.read("data.json") != expected:
                raise ValueError(f"{path} requires a single root data.json matching shared/data.json")


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("Supply at least one Lambda ZIP")
    try:
        verify(sys.argv[1:])
    except (OSError, BadZipFile, ValueError) as error:
        raise SystemExit(f"Packaged configuration verification failed for release. {error}") from None
