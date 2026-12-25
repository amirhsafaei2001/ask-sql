"""Start Ask SQL: prepare the sample database, serve the page and open it in the browser."""

import argparse
import socket
import sys
import threading
import time
import urllib.request
import webbrowser
from pathlib import Path

from streamlit.web import cli

from ask_sql.config import load_settings
from ask_sql.db import DatabaseError, PostgresAddress
from ask_sql.sample_data import generate
from ask_sql.text import use_language

LOCAL = "127.0.0.1"
DEFAULT_PORT = 8501


def main() -> None:
    parser = argparse.ArgumentParser(prog="ask-sql", description="Ask your SQLite data questions.")
    parser.add_argument("--host", default=LOCAL, help="address to listen on")
    parser.add_argument("--port", type=int, help=f"default: {DEFAULT_PORT} or the next free one")
    parser.add_argument("--no-browser", action="store_true", help="do not open a browser")
    options = parser.parse_args()
    settings = load_settings()
    if settings.postgres_url:
        use_language("en")  # like the rest of what the terminal shows
        try:
            PostgresAddress.parse(settings.postgres_url.get_secret_value())
        except DatabaseError as error:
            raise SystemExit(f"ASK_SQL_POSTGRES_URL: {error}") from None
    samples = {"fa": settings.sample_db_path, "en": settings.sample_db_path_en}
    if missing := {name: path for name, path in samples.items() if not path.exists()}:
        print("Creating the sample database ...", flush=True)
        for language, path in missing.items():
            generate.build(path, language=language)

    port = options.port or free_port(options.host)
    address = f"http://localhost:{port}"
    print(f"\n  Ask SQL is starting at {address}\n  Press Ctrl+C to stop.\n", flush=True)
    if not options.no_browser and options.host == LOCAL:
        threading.Thread(target=open_when_ready, args=(address, port), daemon=True).start()
    serve(options.host, port, settings.max_upload_mb)


def free_port(host: str) -> int:
    """The usual port, or the next one that nothing else uses."""
    for port in range(DEFAULT_PORT, DEFAULT_PORT + 50):
        with socket.socket() as probe:
            try:
                probe.bind((host, port))
            except OSError:
                continue
            return port
    raise SystemExit("No free port was found; choose one with --port.")


def open_when_ready(address: str, port: int, seconds: float = 90) -> None:
    # A system proxy must not be asked for a page on this computer.
    direct = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        try:
            with direct.open(f"http://{LOCAL}:{port}/_stcore/health", timeout=2):
                webbrowser.open(address)
                return
        except OSError:
            time.sleep(0.4)


def serve(host: str, port: int, max_upload_mb: int) -> None:
    flags = {
        "server.address": host,
        "server.port": port,
        "server.headless": "true",
        "server.enableStaticServing": "true",
        "server.maxUploadSize": max_upload_mb,
        "server.fileWatcherType": "none",
        "browser.gatherUsageStats": "false",
        # Details of unexpected errors belong in the log, not on the page.
        "client.showErrorDetails": "none",
        "client.toolbarMode": "minimal",
        "theme.base": "light",
        "theme.primaryColor": "#006b6e",
        "theme.backgroundColor": "#ffffff",
        "theme.secondaryBackgroundColor": "#eef1f4",
        "theme.textColor": "#17212b",
        "theme.font": "Vazirmatn, Tahoma, sans-serif",
        "theme.baseRadius": "2px",
    }
    sys.argv = [
        "streamlit",
        "run",
        str(Path(__file__).with_name("app.py")),
        *(f"--{name}={value}" for name, value in flags.items()),
    ]
    sys.exit(cli.main())


if __name__ == "__main__":
    main()
