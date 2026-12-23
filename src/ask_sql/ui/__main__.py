"""Start the web interface: python -m ask_sql.ui [--host 127.0.0.1] [--port 8501]"""

import argparse
import sys
from pathlib import Path

from streamlit.web import cli

from ask_sql.config import load_settings


def main() -> None:
    parser = argparse.ArgumentParser(prog="ask-sql")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=8501)
    options = parser.parse_args()
    settings = load_settings()
    flags = {
        "server.address": options.host,
        "server.port": options.port,
        "server.headless": "true",
        "server.enableStaticServing": "true",
        "server.maxUploadSize": settings.max_upload_mb,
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
