"""Databases a caller may open, addressed by name and never by path."""

import threading
from pathlib import Path

from .workspace import Workspace

SUFFIXES = {".db", ".sqlite", ".sqlite3"}


class UnknownDatabase(Exception):
    pass


class DatabaseCatalog:
    """The SQLite files placed directly in one directory."""

    def __init__(self, directory: Path, *, allow_sensitive: bool):
        self._directory = Path(directory)
        self._allow_sensitive = allow_sensitive
        self._open: dict[str, tuple[tuple, Workspace]] = {}
        self._lock = threading.Lock()

    def _files(self) -> dict[str, Path]:
        if not self._directory.is_dir():
            return {}
        files = sorted(self._directory.iterdir())
        return {
            f.name: f
            for f in files
            # A link could lead outside the directory.
            if f.suffix.lower() in SUFFIXES and f.is_file() and not f.is_symlink()
        }

    def names(self) -> list[str]:
        return list(self._files())

    def open(self, name: str) -> Workspace:
        path = self._files().get(name)
        if path is None:
            raise UnknownDatabase(f"There is no database named {name!r}.")
        stat = path.stat()
        version = (stat.st_mtime_ns, stat.st_size)
        with self._lock:
            known = self._open.get(name)
            if known is None or known[0] != version:
                known = (version, Workspace(path, allow_sensitive=self._allow_sensitive))
                self._open[name] = known
            return known[1]
