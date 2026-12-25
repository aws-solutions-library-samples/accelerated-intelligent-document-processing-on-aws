# Copyright Amazon.com, Inc. or its affiliates. All Rights Reserved.
# SPDX-License-Identifier: MIT-0
"""A local proxy that refuses every request and remembers who asked.

Every client and handler of a run uses it for any host other than this one. A handler
that calls a real AWS endpoint therefore fails, and the run fails too even when the
handler swallows the error, because the attempt is on record.
"""

from __future__ import annotations

import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class RefusingProxy:
    def __init__(self) -> None:
        self.attempts: list[str] = []
        attempts = self.attempts

        class Handler(BaseHTTPRequestHandler):
            def _refuse(self) -> None:
                attempts.append(self.path)
                self.send_error(403, "The emulator tests have no route off this host")

            do_CONNECT = do_GET = do_HEAD = do_POST = do_PUT = do_DELETE = _refuse

            def log_message(self, format: str, *args: object) -> None:
                """Silent: the attempts are reported by the verdict."""

        self._server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._server.daemon_threads = True
        threading.Thread(target=self._server.serve_forever, daemon=True).start()

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self._server.server_address[1]}"

    def close(self) -> None:
        self._server.shutdown()
        self._server.server_close()
