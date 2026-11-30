#!/usr/bin/env python3
"""Serve the My Work Pal landing page (ui/landing) as a static site.

Stdlib only. The page routes in the browser by hash (#/signup,
#/welcome/1, ...), so the server only ever serves files: index.html
at the root and the sample-brief audio under assets/.
"""
from __future__ import annotations

import os
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

ROOT = Path(__file__).resolve().parent / "ui" / "landing"


class Handler(SimpleHTTPRequestHandler):
    def __init__(self, *args, **kwargs):
        super().__init__(*args, directory=str(ROOT), **kwargs)

    def log_message(self, fmt, *args):  # keep logs to real errors
        if args and str(args[1]) not in ('"200"', '"304"'):
            super().log_message(fmt, *args)


if __name__ == "__main__":
    port = int(os.environ.get("PORT", "8080"))
    ThreadingHTTPServer(("0.0.0.0", port), Handler).serve_forever()
