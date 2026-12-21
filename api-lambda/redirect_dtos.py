from dataclasses import dataclass
from urllib.parse import unquote, urlsplit, urlunsplit


@dataclass(slots=True)
class UpsertRedirectDTO:
    path: str
    redirect_to: str

    def __post_init__(self):
        for field in ("path", "redirect_to"):
            value = getattr(self, field)
            if not isinstance(value, str):
                raise ValueError(f"{field} must be a string")
            value = value.strip()
            decoded = unquote(value)
            if not 1 <= len(value) <= 2048 or any(ord(c) < 32 or ord(c) == 127 for c in decoded):
                raise ValueError(f"{field} must contain 1–2048 characters without control characters")
            parts = urlsplit(value)
            if not value.startswith("/") or decoded.startswith("//") or "\\" in decoded or parts.netloc:
                raise ValueError(f"{field} must be a root-relative URL")
            if field == "path":
                path = unquote(parts.path)
                if parts.fragment or "?" in path or "#" in path:
                    raise ValueError("path must identify a page with an optional query and no fragment")
                if "." in path:
                    raise ValueError("path must not identify a file")
                value = urlunsplit(("", "", path, parts.query, ""))
                if len(("REDIRECT#" + value).encode()) > 2048:
                    raise ValueError("path exceeds the redirect key size limit")
            setattr(self, field, value)

        target = urlsplit(self.redirect_to)
        destination = urlunsplit(("", "", unquote(target.path), target.query, ""))
        if self.path == destination or self.path == unquote(target.path):
            raise ValueError("a redirect cannot point to itself")
