"""Standalone WebView2 (edgechromium) subprocess for MerlinDesk Control Center.

Exits cleanly when window is closed so WebView2 + HTTP API drop back to 0 MB RAM overhead.
"""

from __future__ import annotations

import sys

import webview

from src.core.service import MerlinService
from src.ui.web_panel.server import start_local_server


def main() -> int:
    service = MerlinService()
    server, url, _, _ = start_local_server(service)
    try:
        webview.create_window(
            "MerlinDesk — Control Center",
            url=url,
            width=980,
            height=680,
            min_size=(820, 560),
            background_color="#08101A",
            text_select=True,
        )
        webview.start(gui="edgechromium")
    finally:
        server.shutdown()
        server.server_close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
