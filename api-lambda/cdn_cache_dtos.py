import re
from dataclasses import dataclass


def validate_cache_paths(paths: list[str] | None) -> list[str]:
    if not isinstance(paths, list) or not paths:
        raise ValueError("paths must be a nonempty list of files")
    if len(paths) > 3000:
        raise ValueError("paths cannot exceed 3000 files per invalidation")
    for path in paths:
        if (not isinstance(path, str) or not re.fullmatch(r"/(?:[\w.~-]+/)*[\w.~-]+\.[\w-]+", path)
                or any(part in {".", ".."} for part in path.split("/"))):
            raise ValueError("paths must be exact file paths such as /styles.css")
    return list(dict.fromkeys(paths))


@dataclass(slots=True)
class DropCDNCacheDTO:
    paths: list[str] | None = None

    def __post_init__(self):
        self.paths = validate_cache_paths(self.paths)
