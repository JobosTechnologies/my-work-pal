#!/usr/bin/env python3
"""Serve My Work Pal as a static site: landing page plus the app.

Stdlib only. The landing page (ui/landing) is served at the root and
routes in the browser by hash (#/signup, #/welcome/1, ...), so the
server only ever serves files: index.html at the root and the
sample-brief audio under assets/. Paths under /app/ serve the app
(ui/app), with /app and /app/ both serving its index.html.
"""
from __future__ import annotations

import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

BASE = Path(__file__).resolve().parent / "ui"
LANDING_ROOT = BASE / "landing"
APP_ROOT = BASE / "app"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(LANDING_ROOT), **kwargs)

    def send_head(self):
        # Route /app and /app/... to the app tree, everything else to
        # the landing tree. self.directory is read per request, and a
        # connection can carry several requests, so set it every time.
        path = self.path.split("?", 1)[0]
        if path == "/app" or path.startswith("/app/"):
            self.directory = str(APP_ROOT)
            self.path = self.path[len("/app"):] or "/"
            if self.path.startswith("?"):
                self.path = "/" + self.path
        else:
            self.directory = str(LANDING_ROOT)
        return super().send_head()

    def log_message(self, fmt, *args):  # keep logs to real errors
        if args and str(args[1]) not in ('"200"', '"304"'):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
