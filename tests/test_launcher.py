import http.server
import socket
import threading

import pytest

from ask_sql.ui import __main__ as launcher


@pytest.fixture
def started(monkeypatch, tmp_path):
    """Run the launcher without a server or a browser and record what it would do."""
    calls = {"serve": [], "open": []}
    monkeypatch.setenv("ASK_SQL_DATA_DIR", str(tmp_path / "new folder"))
    monkeypatch.setattr(launcher, "serve", lambda *args: calls["serve"].append(args))
    monkeypatch.setattr(launcher, "open_when_ready", lambda *args: calls["open"].append(args))

    def run(*arguments):
        monkeypatch.setattr("sys.argv", ["ask-sql", *arguments])
        launcher.main()
        for thread in threading.enumerate():
            if thread.daemon and thread._target is launcher.open_when_ready:
                thread.join()
        return calls

    return run


def test_first_start_creates_the_sample_and_opens_the_browser(started, tmp_path):
    calls = started("--port", "8123")
    assert (tmp_path / "new folder" / "clinics.db").is_file()
    assert (tmp_path / "new folder" / "clinics-en.db").is_file()
    assert calls["serve"] == [("127.0.0.1", 8123, 200)]
    assert calls["open"] == [("http://localhost:8123", 8123)]


def test_browser_stays_closed_on_request_and_on_servers(started):
    assert started("--port", "8123", "--no-browser")["open"] == []
    assert started("--port", "8123", "--host", "0.0.0.0")["open"] == []  # noqa: S104


def test_busy_port_is_skipped():
    with socket.socket() as busy:
        try:
            busy.bind(("127.0.0.1", launcher.DEFAULT_PORT))
            busy.listen()
        except OSError:
            pass  # something else already uses it, which serves the test just as well
        assert launcher.free_port("127.0.0.1") > launcher.DEFAULT_PORT


def test_browser_opens_only_after_the_server_answers(monkeypatch):
    opened = []
    monkeypatch.setattr(launcher.webbrowser, "open", opened.append)
    launcher.open_when_ready("http://localhost:9", 9, seconds=0.5)
    assert opened == []

    class Healthy(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.end_headers()

        def log_message(self, *args):
            pass

    server = http.server.HTTPServer(("127.0.0.1", 0), Healthy)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    # A proxy that does not exist must not matter for a local address.
    monkeypatch.setenv("http_proxy", "http://127.0.0.1:9")
    launcher.open_when_ready("http://localhost:1234", server.server_port, seconds=5)
    server.shutdown()
    assert opened == ["http://localhost:1234"]
