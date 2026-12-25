"""Separate users: each session sees the shared sample and only its own uploads."""

import re
import secrets
import shutil
import threading
import time
from collections import deque
from pathlib import Path
from typing import BinaryIO

from ask_sql.config import Settings
from ask_sql.db import DatabaseError, PostgresAddress, Schema, SQLiteInspector, inspect_database
from ask_sql.text import current_language, format_number, tr

from .catalog import SERVER
from .sources import PostgresSource, Source, as_source
from .workspace import Workspace

CHUNK = 1 << 20
MAX_FILES = 5
SAMPLE = "sample"  # uploads always end in .db


class UploadError(Exception):
    """The file was not accepted. The message is safe to show to users."""


class TooManyQuestions(Exception):
    pass


class UserSession:
    def __init__(self, session_id: str, folder: Path, settings: Settings):
        self.id = session_id
        self.last_used = time.monotonic()
        self._folder = folder
        self._settings = settings
        self._schemas: dict[Source, tuple[object, Schema]] = {}
        self._asked: deque[float] = deque()
        self._lock = threading.Lock()

    def databases(self) -> dict[str, Path | PostgresSource]:
        """Name -> place, for this session only. The sample comes in the current language."""
        found = {}
        samples = [self._settings.sample_db_path, self._settings.sample_db_path_en]
        if current_language() == "en":
            samples.reverse()
        if sample := next((path for path in samples if path.is_file()), None):
            found[SAMPLE] = sample
        if self._settings.postgres_url:
            url = self._settings.postgres_url.get_secret_value()
            found[SERVER] = PostgresSource(PostgresAddress.parse(url))
        if self._folder.is_dir():
            found |= {f.name: f for f in sorted(self._folder.glob("*.db"))}
        return found

    def add_database(self, name: str, content: BinaryIO) -> str:
        """Store an uploaded SQLite file after checking it. Returns its display name."""
        if sum(name.endswith(".db") for name in self.databases()) >= MAX_FILES:
            raise UploadError(
                tr(
                    f"در هر نشست حداکثر {format_number(MAX_FILES)} فایل پذیرفته می‌شود.",
                    f"A session accepts at most {MAX_FILES} files.",
                )
            )
        stem = re.sub(r"[^\w\- ]", "_", Path(name.replace("\\", "/")).stem).strip()[:60]
        target = self._folder / f"{stem or 'database'}.db"
        partial = self._folder / f"{secrets.token_hex(8)}.partial"
        limit = self._settings.max_upload_mb * CHUNK
        self._folder.mkdir(parents=True, exist_ok=True)
        try:
            size = 0
            with partial.open("wb") as file:
                while chunk := content.read(CHUNK):
                    size += len(chunk)
                    if size > limit:
                        raise UploadError(
                            tr(
                                f"حجم فایل بیشتر از {self._settings.max_upload_mb} مگابایت است.",
                                f"The file is larger than {self._settings.max_upload_mb} MB.",
                            )
                        )
                    file.write(chunk)
            _leave_wal_mode(partial)
            schema = inspect_database(SQLiteInspector(partial))
            if not schema.tables:
                raise UploadError(tr("این دیتابیس جدولی ندارد.", "This database has no tables."))
            partial.replace(target)
        except DatabaseError:
            raise UploadError(
                tr("فایل یک دیتابیس SQLite سالم نیست.", "The file is not a valid SQLite database.")
            ) from None
        finally:
            partial.unlink(missing_ok=True)
        return target.name

    def workspace(self, database: str, *, allow_sensitive: bool) -> Workspace:
        source = as_source(self.databases()[database])
        version = source.version()
        with self._lock:
            known = self._schemas.get(source)
            if known is None or known[0] != version:
                known = (version, source.inspect())
                self._schemas[source] = known
        return Workspace(source, allow_sensitive=allow_sensitive, schema=known[1])

    def count_question(self) -> None:
        """Raise when this session asks too often."""
        now = time.monotonic()
        with self._lock:
            while self._asked and now - self._asked[0] > 60:
                self._asked.popleft()
            if len(self._asked) >= self._settings.questions_per_minute:
                raise TooManyQuestions
            self._asked.append(now)

    def close(self) -> None:
        shutil.rmtree(self._folder, ignore_errors=True)


def _leave_wal_mode(path: Path) -> None:
    """Mark our own copy as a plain database file.

    In WAL mode even read-only use leaves -wal and -shm files next to the database. Bytes 18
    and 19 of the header hold the mode: 2 is WAL, 1 is the classic journal.
    """
    with path.open("r+b") as file:
        header = file.read(20)
        if header.startswith(b"SQLite format 3\x00") and header[18:20] == b"\x02\x02":
            file.seek(18)
            file.write(b"\x01\x01")


class SessionManager:
    def __init__(self, settings: Settings):
        self._settings = settings
        self._root = settings.data_dir / "sessions"
        self._sessions: dict[str, UserSession] = {}
        self._lock = threading.Lock()

    def create(self) -> UserSession:
        self.remove_expired()
        session_id = secrets.token_urlsafe(32)
        # The folder name does not reveal the session id.
        folder = self._root / secrets.token_hex(16)
        session = UserSession(session_id, folder, self._settings)
        with self._lock:
            self._sessions[session_id] = session
        return session

    def get(self, session_id: str) -> UserSession | None:
        with self._lock:
            session = self._sessions.get(session_id)
            if session:
                session.last_used = time.monotonic()
            return session

    def remove_expired(self) -> None:
        limit = time.monotonic() - self._settings.session_hours * 3600
        with self._lock:
            expired = [s for s in self._sessions.values() if s.last_used < limit]
            for session in expired:
                del self._sessions[session.id]
            active = {s._folder for s in self._sessions.values()}
        for session in expired:
            session.close()
        # Folders left by an earlier run belong to nobody any more.
        if self._root.is_dir():
            cutoff = time.time() - self._settings.session_hours * 3600
            for folder in self._root.iterdir():
                if folder.is_dir() and folder not in active and folder.stat().st_mtime < cutoff:
                    shutil.rmtree(folder, ignore_errors=True)
