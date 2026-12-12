"""Shared check that a PIN is never stored or shown (WP59).

``PIN not in text`` was flaky: stored PIN state holds timestamps and
hex hashes, and a random run of digits contains "4815" about once in
a hundred runs. A leaked PIN is a value of its own -- "4815" in JSON,
or 4815 between separators -- so it is looked for as a whole token:
not preceded or followed by another digit or hex letter.
"""
from __future__ import annotations

import re


def pin_appears(pin: str, text: str) -> bool:
    """True when ``pin`` appears in ``text`` as a token of its own."""
    return re.search(rf"(?<![0-9A-Fa-f]){re.escape(pin)}(?![0-9A-Fa-f])", text) is not None
