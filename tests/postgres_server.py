"""A PostgreSQL server of our own, in a temporary folder and on a free port.

It never touches a server that is already installed and running. Set
ASK_SQL_TEST_POSTGRES_BIN to a folder with initdb and postgres if they are not found.
"""

import glob
import os
import shutil
import socket
import sqlite3
import subprocess
from contextlib import closing
from pathlib import Path

import psycopg

PLACES = (
    "C:/Program Files/PostgreSQL/*/bin",
    "/usr/lib/postgresql/*/bin",
    "/opt/homebrew/opt/postgresql@*/bin",
    "/usr/local/opt/postgresql@*/bin",
)
DATES = {"opened_on", "hired_on", "birth_date", "registered_on", "booked_on", "paid_on"}


def find_programs() -> Path | None:
    if chosen := os.environ.get("ASK_SQL_TEST_POSTGRES_BIN"):
        return Path(chosen)
    if found := shutil.which("initdb"):
        return Path(found).parent
    folders = [Path(f) for place in PLACES for f in glob.glob(place)]
    return max((f for f in folders if any(f.glob("initdb*"))), default=None, key=str)


def start(programs: Path, folder: Path) -> int:
    data = folder / "data"
    setup = [programs / "initdb", "-D", data, "-U", "boss", "-A", "trust", "-E", "UTF8"]
    made = subprocess.run([*setup, "--no-locale", "--no-sync"], capture_output=True)  # noqa: S603
    if made.returncode:
        raise RuntimeError((made.stdout + made.stderr).decode("utf-8", "replace"))
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    options = f"-p {port} -c listen_addresses=127.0.0.1 -c fsync=off"
    if os.name != "nt":
        options += f" -c unix_socket_directories={folder}"
    # pg_ctl also works for administrators on Windows, where postgres itself refuses to run.
    _control(programs, data, "start", "-w", "-o", options, "-l", str(folder / "log"))
    return port


def stop(programs: Path, folder: Path) -> None:
    if (folder / "data" / "postmaster.pid").exists():
        _control(programs, folder / "data", "stop", "-m", "immediate")


def _control(programs: Path, data: Path, *arguments: str) -> None:
    # The server would inherit a pipe and keep it open, so its output is not captured.
    quiet = {
        "stdin": subprocess.DEVNULL,
        "stdout": subprocess.DEVNULL,
        "stderr": subprocess.DEVNULL,
    }
    command = [programs / "pg_ctl", "-D", data, *arguments]
    subprocess.run(command, check=True, timeout=60, **quiet)  # noqa: S603


def boss(port: int) -> psycopg.Connection:
    return psycopg.connect(
        host="127.0.0.1", port=port, user="boss", dbname="postgres", autocommit=True
    )


def load_clinics(conn: psycopg.Connection, sample: Path) -> None:
    """The sample database with real PostgreSQL types."""
    with closing(sqlite3.connect(sample)) as source:
        tables = source.execute(
            "SELECT name FROM sqlite_master WHERE type = 'table' ORDER BY rowid"
        ).fetchall()
        links = []
        for (table,) in tables:
            info = source.execute(f"PRAGMA table_info({table})").fetchall()
            keys = source.execute(f"PRAGMA foreign_key_list({table})").fetchall()
            parts = []
            for _, name, kind, required, _, _ in info:
                kind = "date" if name in DATES else kind
                kind = "timestamp" if name == "scheduled_at" else kind
                parts.append(f"{name} {kind}{' NOT NULL' if required else ''}")
            primary = [c[1] for c in sorted(info, key=lambda c: c[5]) if c[5]]
            parts.append(f"PRIMARY KEY ({', '.join(primary)})")
            links += [
                f"ALTER TABLE {table} ADD FOREIGN KEY ({k[3]}) REFERENCES {k[2]} ({k[4]})"
                for k in keys
            ]
            conn.execute(f"CREATE TABLE {table} ({', '.join(parts)})")
            with conn.cursor().copy(f"COPY {table} FROM STDIN") as copy:
                for row in source.execute(f"SELECT * FROM {table}"):
                    copy.write_row(row)
    for link in links:  # checked once for the whole table, not for every row
        conn.execute(link)


EXTRAS = """
CREATE TYPE mood AS ENUM ('good', 'bad');
CREATE TABLE "Mixed Case" (
    "Id" serial PRIMARY KEY, "Total Amount" numeric(12, 2), active boolean, feeling mood,
    seen timestamptz, extra jsonb, photo bytea, tags text[], code uuid, span interval, late date
);
INSERT INTO "Mixed Case"
    ("Total Amount", active, feeling, seen, extra, photo, tags, code, span, late)
SELECT n * 1.5, n % 3 = 0, CASE WHEN n % 2 = 0 THEN 'good' ELSE 'bad' END::mood,
       timestamptz '2025-01-01 10:00+00' + n * interval '1 day', jsonb_build_object('n', n),
       '\\x0102'::bytea, ARRAY['a', 'b'], gen_random_uuid(), n * interval '1 hour',
       CASE WHEN n = 1 THEN 'infinity'::date ELSE date '2025-01-01' + n END
FROM generate_series(1, 300) AS n;
CREATE VIEW contacts AS SELECT id, phone AS contact FROM patients;
CREATE TABLE secrets (id int PRIMARY KEY, content text);
INSERT INTO secrets VALUES (1, 'TOP-SECRET');
CREATE SCHEMA hidden;
CREATE TABLE hidden.salaries (id int PRIMARY KEY, amount int);
INSERT INTO hidden.salaries VALUES (1, 12345);
CREATE FUNCTION wipe() RETURNS int LANGUAGE sql AS 'DELETE FROM public.payments; SELECT 1';
CREATE TABLE events (id int, at date NOT NULL, PRIMARY KEY (id, at)) PARTITION BY RANGE (at);
CREATE TABLE events_2025 PARTITION OF events FOR VALUES FROM ('2025-01-01') TO ('2026-01-01');
INSERT INTO events SELECT n, date '2025-01-01' + n FROM generate_series(1, 300) AS n;
CREATE ROLE reader LOGIN; CREATE ROLE writer LOGIN; CREATE ROLE nobody LOGIN;
CREATE ROLE clinic LOGIN;
CREATE ROLE filer LOGIN IN ROLE pg_read_server_files;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO reader, clinic;
REVOKE SELECT ON "Mixed Case", events, contacts, secrets FROM clinic;
REVOKE SELECT ON secrets FROM reader;
GRANT ALL ON ALL TABLES IN SCHEMA public TO writer;
GRANT ALL ON SCHEMA hidden TO writer;
GRANT ALL ON hidden.salaries TO writer;
GRANT ALL ON ALL SEQUENCES IN SCHEMA public TO writer;
GRANT CREATE ON SCHEMA public TO writer;
"""
