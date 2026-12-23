"""Ephemeral localhost HTTP API + subprocess launcher for WebView2 Control Panel.

Security:
  - Binds strictly to 127.0.0.1 on random port 0
  - Requires per-session random in-memory token (X-Merlin-Token header) checked via hmac.compare_digest
  - Lives ONLY while the Control Panel subprocess is open (0 MB idle overhead when closed!)
"""

from __future__ import annotations

import hmac
import json
import secrets
import subprocess
import sys
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from src.config import PROJECT_ROOT
from src.core.service import MerlinService

WEB_PANEL_DIR = Path(__file__).resolve().parent
INDEX_HTML_PATH = WEB_PANEL_DIR / "index.html"


def make_handler(service: MerlinService, auth_token: str) -> type[BaseHTTPRequestHandler]:
    html_bytes = INDEX_HTML_PATH.read_bytes() if INDEX_HTML_PATH.exists() else b"<h1>index.html missing</h1>"

    class _PanelHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            return  # keep stderr clean

        def _is_authorized(self) -> bool:
            provided = str(self.headers.get("X-Merlin-Token", "") or "")
            return bool(provided) and hmac.compare_digest(provided, auth_token)

        def _send_json(self, code: int, payload: dict[str, Any]) -> None:
            raw = json.dumps(payload, ensure_ascii=False).encode("utf-8")
            self.send_response(code)
            self.send_header("Content-Type", "application/json; charset=utf-8")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

        def _read_json(self) -> dict[str, Any]:
            length = int(self.headers.get("Content-Length") or 0)
            if length <= 0 or length > 2_000_000:
                return {}
            raw = self.rfile.read(length)
            try:
                obj = json.loads(raw.decode("utf-8"))
                return obj if isinstance(obj, dict) else {}
            except (UnicodeDecodeError, json.JSONDecodeError):
                return {}

        def do_GET(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path

            if path == "/" or path == "/index.html":
                # Inject ephemeral token strictly into local 127.0.0.1 page memory
                page = html_bytes.decode("utf-8").replace("__MERLIN_TOKEN__", auth_token).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(page)))
                self.end_headers()
                self.wfile.write(page)
                return

            if not path.startswith("/api/"):
                self._send_json(404, {"ok": False, "error": "Not found"})
                return

            if not self._is_authorized():
                self._send_json(401, {"ok": False, "error": "Unauthorized"})
                return

            if path == "/api/state":
                self._send_json(200, service.get_state())
            elif path == "/api/soul":
                self._send_json(200, {"ok": True, "content": service.get_soul()})
            elif path == "/api/memory":
                self._send_json(200, {"ok": True, "content": service.get_memory_md()})
            elif path == "/api/today":
                self._send_json(200, service.get_today_and_audit())
            else:
                self._send_json(404, {"ok": False, "error": "Unknown endpoint"})

        def do_POST(self) -> None:  # noqa: N802
            parsed = urlparse(self.path)
            path = parsed.path
            if not path.startswith("/api/"):
                self._send_json(404, {"ok": False, "error": "Not found"})
                return
            if not self._is_authorized():
                self._send_json(401, {"ok": False, "error": "Unauthorized"})
                return

            body = self._read_json()
            if path == "/api/general":
                self._send_json(200, service.save_general(body))
            elif path == "/api/api":
                self._send_json(200, service.save_api(body))
            elif path == "/api/security":
                self._send_json(200, service.save_security(body))
            elif path == "/api/test-api":
                self._send_json(200, service.test_api(body))
            elif path == "/api/soul":
                self._send_json(200, service.save_soul(str(body.get("content", ""))))
            elif path == "/api/memory":
                self._send_json(200, service.save_memory_md(str(body.get("content", ""))))
            elif path == "/api/forget":
                self._send_json(200, service.forget_topic(str(body.get("topic", ""))))
            elif path == "/api/open-file":
                self._send_json(200, service.open_file(str(body.get("kind", ""))))
            else:
                self._send_json(404, {"ok": False, "error": "Unknown endpoint"})

    return _PanelHandler


def start_local_server(
    service: MerlinService | None = None,
    *,
    auth_token: str | None = None,
) -> tuple[ThreadingHTTPServer, str, str, threading.Thread]:
    """Start ephemeral 127.0.0.1 HTTP server on random port 0."""
    svc = service or MerlinService()
    token = auth_token or secrets.token_urlsafe(32)
    server = ThreadingHTTPServer(("127.0.0.1", 0), make_handler(svc, token))
    port = server.server_address[1]
    url = f"http://127.0.0.1:{port}/"
    thread = threading.Thread(target=server.serve_forever, name="MerlinWebPanelAPI", daemon=True)
    thread.start()
    return server, url, token, thread


def launch_web_panel() -> subprocess.Popen:
    """Spawn the isolated WebView2 Control Panel subprocess (0 MB overhead once closed)."""
    cmd = [sys.executable, "-m", "src.ui.web_panel.app"]
    kwargs: dict[str, Any] = {"cwd": str(PROJECT_ROOT)}
    if sys.platform == "win32":
        kwargs["creationflags"] = 0x08000000  # CREATE_NO_WINDOW
    return subprocess.Popen(cmd, **kwargs)
