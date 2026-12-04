"""WP79b: the call side's handle on changes in the owner's connected apps.

The rules live in ``shared/scripts/composio_writes.py`` (the reviewed list
of writes, their read-backs, and the checks before and during a run). This
module only puts that file on the path, so the bridge and the call can use
it by one plain name.
"""
from __future__ import annotations

from typing import Any

from .app_reads import _reads

_reads()  # shared/scripts on the path

import composio_writes as _writes  # noqa: E402


def __getattr__(name: str) -> Any:
    return getattr(_writes, name)
