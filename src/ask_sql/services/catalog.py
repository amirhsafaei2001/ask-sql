"""Databases a caller may open, addressed by name and never by path."""

import threading
from pathlib import Path

from .sources import PostgresSource, as_source
from .workspace import Workspace

SUFFIXES = {".db", ".sqlite", ".sqlite3"}
SERVER = "postgres"  # files always have a suffix


class UnknownDatabase(Exception):
    pass


class DatabaseCatalog:
    """The SQLite files placed directly in one directory, and the configured server."""

    def __init__(
        self, directory: Path, *, allow_sensitive: bool, server: PostgresSource | None = None
    ):
        self._directory = Path(directory)
        self._allow_sensitive = allow_sensitive
        self._server = server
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
        return [*self._files(), *([SERVER] if self._server else [])]

    def open(self, name: str) -> Workspace:
        place = self._server if name == SERVER else self._files().get(name)
        if place is None:
            raise UnknownDatabase(f"There is no database named {name!r}.")
        source = as_source(place)
        version = source.version()
        with self._lock:
            known = self._open.get(name)
            if known is None or known[0] != version:
                known = (version, Workspace(source, allow_sensitive=self._allow_sensitive))
                self._open[name] = known
            return known[1]
