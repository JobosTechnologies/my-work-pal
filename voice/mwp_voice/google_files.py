"""WP72: Docs, Sheets and Drive on a call, on the direct Google path.

Reads run freely: find a file, read a sheet, read a doc. Writes never
run on a word: adding a row to a sheet (``sheets.append``) and creating
a doc (``docs.create``) are queued, read back, and run only after the
owner's yes, through the same approval gate as email and invites.

Everything here is allowlisted (the parity plan's global rule): these
five operations and no others. The Drive query is built here from the
owner's words, escaped; the model's text never reaches Google's query
language raw. Off unless ``MWP_GOOGLE_FILES=1``.
"""
from __future__ import annotations

import os
import re
from dataclasses import dataclass
from typing import Any, Mapping, Sequence

FLAG = "MWP_GOOGLE_FILES"
SHEETS_APPEND = "sheets.append"
DOCS_CREATE = "docs.create"
WRITE_TYPES = (SHEETS_APPEND, DOCS_CREATE)

SHEET_MIME = "application/vnd.google-apps.spreadsheet"
DOC_MIME = "application/vnd.google-apps.document"
FOLDER_MIME = "application/vnd.google-apps.folder"

MAX_FOUND = 5
MAX_ROWS = 20
MAX_COLS = 8
MAX_CELL = 60
MAX_DOC_CHARS = 1500
MAX_ROW_VALUES = 12
MAX_VALUE_CHARS = 200
MAX_TITLE = 120
MAX_DOC_BODY = 1000  # read back in full on a call
MAX_QUERY = 60

_FILE_ID = re.compile(r"^[A-Za-z0-9_-]{10,128}$")
_KIND_MIME = {"sheet": SHEET_MIME, "doc": DOC_MIME}
_MIME_WORD = {SHEET_MIME: "sheet", DOC_MIME: "doc", FOLDER_MIME: "folder"}


# The exact payloads the call queues. An item queued elsewhere (the
# engine's document-preparer can carry a tab range or a folder) is not
# one the call can read back exactly, so the call never runs it.
_KEYS = {SHEETS_APPEND: {"spreadsheet_id", "title", "values"},
         DOCS_CREATE: {"title", "body"}}


class FileRefused(ValueError):
    """A request WorkPal will not queue; the message is safe to say."""


def owns(action_type: str, payload: Any) -> bool:
    """Is this a sheet or doc item the call made, in the call's exact shape?"""
    keys = _KEYS.get(action_type)
    return (
        keys is not None
        and isinstance(payload, Mapping)
        and set(payload) <= keys
        and bool(_one_line(payload.get("title"), MAX_TITLE))
    )


def _spoken(text: Any) -> str:
    return re.sub(r"\s+", " ", str(text or "")).strip()


def enabled(env: Mapping[str, str] | None = None) -> bool:
    return str((env if env is not None else os.environ).get(FLAG, "")).strip() == "1"


def _one_line(text: Any, limit: int) -> str:
    clean = re.sub(r"\s+", " ", str(text or "")).strip()
    clean = "".join(ch for ch in clean if ch.isprintable())
    return clean[:limit].strip()


def file_id_ok(file_id: Any) -> bool:
    return bool(_FILE_ID.match(str(file_id or "")))


def drive_query(words: str, kind: str = "") -> str | None:
    """Google's Drive query for a name search, built here and escaped.

    Only ``name contains '<words>'``, an optional type, and never the
    trash. Backslashes and quotes are escaped as Drive requires, so the
    owner's words can never change the query's shape.
    """
    text = _one_line(words, MAX_QUERY)
    if not text:
        return None
    escaped = text.replace("\\", "\\\\").replace("'", "\\'")
    parts = [f"name contains '{escaped}'", "trashed = false"]
    mime = _KIND_MIME.get(str(kind or "").strip().lower())
    if mime:
        parts.append(f"mimeType = '{mime}'")
    return " and ".join(parts)


def found_text(words: str, files: Sequence[Mapping[str, Any]]) -> str:
    """The files found, for the model: name, kind, id, last change."""
    shown = [f for f in files if isinstance(f, Mapping) and file_id_ok(f.get("id"))][:MAX_FOUND]
    if not shown:
        return (
            f"No file with '{_one_line(words, MAX_QUERY)}' in its name turned up "
            "in the owner's Drive. Ask them for another word from its name; "
            "never guess a file."
        )
    lines = [
        f"- {_one_line(f.get('name'), 80)} ({_MIME_WORD.get(str(f.get('mimeType')), 'file')}, "
        f"id {f['id']}, changed {str(f.get('modifiedTime') or '')[:10] or 'unknown'})"
        for f in shown
    ]
    more = "" if len(shown) == 1 else " If more than one could be it, ask the owner which."
    return "Found in the owner's Drive:\n" + "\n".join(lines) + "\nUse the id with the read or add tools." + more


def sheet_text(name: str, data: Mapping[str, Any]) -> str:
    rows = [r for r in (data.get("values") or []) if isinstance(r, list)]
    if not rows:
        return f"The sheet '{name}' is empty."
    shown = rows[:MAX_ROWS]
    lines = [
        " | ".join(_one_line(c, MAX_CELL) for c in row[:MAX_COLS]) for row in shown
    ]
    tail = f"\n(Showing the first {MAX_ROWS} of {len(rows)} rows.)" if len(rows) > MAX_ROWS else ""
    return f"The sheet '{name}' ({len(rows)} rows; the first is usually the headings):\n" + "\n".join(lines) + tail


def doc_text(data: Mapping[str, Any]) -> str:
    title = _one_line(data.get("title"), MAX_TITLE) or "untitled"
    text = str(data.get("text") or "").strip()
    if not text:
        return f"The doc '{title}' is empty."
    cut = text[:MAX_DOC_CHARS]
    tail = "\n(That is the start; the doc goes on.)" if len(text) > MAX_DOC_CHARS else ""
    return f"The doc '{title}' says:\n{cut}{tail}"


@dataclass(frozen=True)
class SheetRowPlan:
    spreadsheet_id: str
    title: str
    values: tuple[str, ...]

    def payload(self) -> dict[str, Any]:
        return {"spreadsheet_id": self.spreadsheet_id, "title": self.title,
                "values": list(self.values)}

    def summary(self) -> str:
        return f"Add a row to the '{self.title}' sheet"


@dataclass(frozen=True)
class DocPlan:
    title: str
    body: str

    def payload(self) -> dict[str, Any]:
        return {"title": self.title, "body": self.body}

    def summary(self) -> str:
        return f"Create the doc '{self.title}' in your Drive"


def plan_sheet_row(spreadsheet_id: str, file_meta: Mapping[str, Any],
                   values: Sequence[Any]) -> SheetRowPlan:
    if file_id_ok(spreadsheet_id) and not file_meta:
        raise FileRefused("I couldn't open that sheet just now.")
    if not file_id_ok(spreadsheet_id):
        raise FileRefused("I haven't found that sheet yet. Tell me a word from its name.")
    if str(file_meta.get("mimeType") or "") != SHEET_MIME:
        raise FileRefused("that file is not a Google Sheet, so no row can be added to it.")
    cells = tuple(_one_line(v, MAX_VALUE_CHARS) for v in values)
    if not cells or not any(cells):
        raise FileRefused("there is nothing to put in the row.")
    if len(cells) > MAX_ROW_VALUES:
        raise FileRefused(f"a row can hold at most {MAX_ROW_VALUES} values here.")
    title = _one_line(file_meta.get("name"), MAX_TITLE) or "untitled"
    return SheetRowPlan(spreadsheet_id, title, cells)


def plan_doc(title: Any, body: Any) -> DocPlan:
    clean_title = _one_line(title, MAX_TITLE)
    text = str(body or "").strip()
    if not clean_title:
        raise FileRefused("the doc needs a title.")
    if not text:
        raise FileRefused("the doc needs something in it.")
    if len(text) > MAX_DOC_BODY:
        raise FileRefused(
            "that is too long to read back on a call. Keep it to a short "
            "paragraph; you can add more in Docs afterwards."
        )
    return DocPlan(clean_title, text)


def readback(action_type: str, payload: Mapping[str, Any]) -> str:
    """The hard read-back, said before any yes."""
    if action_type == SHEETS_APPEND:
        cells = ", ".join(str(v) for v in payload.get("values") or [])
        return (
            f"To confirm: I'll add a new row at the bottom of your "
            f"'{payload.get('title')}' sheet: {cells}."
        )
    return (
        f"To confirm: I'll create a new Google Doc called '{payload.get('title')}' "
        f"in your Drive, saying: {_spoken(payload.get('body'))}"
    )


def readback_marks(action_type: str, payload: Mapping[str, Any]) -> tuple[str, ...]:
    """What a spoken turn must carry for the read-back to count."""
    if action_type == SHEETS_APPEND:
        return (str(payload.get("title") or ""),) + tuple(
            str(v) for v in payload.get("values") or [] if str(v)
        )
    # The title and the body's first and last words: the whole body is
    # read back, so a turn that skips it does not count.
    body = _spoken(payload.get("body"))
    return (str(payload.get("title") or ""), body[:40].strip(), body[-40:].strip())


def card_fields(action_type: str, payload: Mapping[str, Any]) -> dict[str, Any]:
    if action_type == SHEETS_APPEND:
        return {"kind": "sheet", "file_title": str(payload.get("title") or ""),
                "row": [str(v) for v in payload.get("values") or []]}
    return {"kind": "doc", "file_title": str(payload.get("title") or "")}


def payload_problem(action_type: str, payload: Mapping[str, Any]) -> str | None:
    """Checked before anything is claimed: a malformed item never runs."""
    if not owns(action_type, payload):
        return "it was not set up on a call, so it can't be read back here"
    if action_type == SHEETS_APPEND:
        if not file_id_ok(payload.get("spreadsheet_id")):
            return "it names no sheet"
        values = payload.get("values")
        if not isinstance(values, list) or not values:
            return "it has no values"
        return None
    if action_type == DOCS_CREATE:
        body = str(payload.get("body") or "").strip()
        if not body:
            return "it has no text"
        if len(body) > MAX_DOC_BODY:
            return "its text is too long to read back"
        return None
    return "it is not a sheet or doc action"


def provider_call(client: Any, action: Mapping[str, Any]) -> Any:
    """The one provider call an approved sheet or doc item makes."""
    p = action["payload"]
    if str(action.get("type") or action.get("action_type") or "") == SHEETS_APPEND:
        return client.sheets_append_row(p["spreadsheet_id"], list(p["values"]))
    return client.docs_create(p["title"], p["body"])
