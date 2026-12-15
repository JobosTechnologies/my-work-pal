#!/usr/bin/env python3
"""WP38: the template's core five, reconnected to the call and the app.

The Chief of Staff template ships 26 skills, but until now the voice
worker only reached two of them: daily-briefing and bookkeeper (and
bookkeeper only as counts). The rest of the template's daily value —
the pipeline's stale deals, the deadline tracker's dates, the todo
list, the note-taker's knowledge maintenance — sat in ``skills/`` and
``shared/scripts/`` as code nothing in WorkPal called. This module is
the reconnection, for the CORE FIVE Ibrahim settled on (Nov 30):
briefing, review queue, pipeline, bookkeeper, notes/knowledge.

What lives here:

* Detail collectors that run the template's own logic and return
  NAMES, not just counts: pipeline stale deals via the pipeline
  manager's ``is_stale_deal`` over its store; bookkeeper overdue
  invoices and money due via the same invoice records the foundation's
  bookkeeper panel counts; deadlines via ``shared/scripts/deadlines``
  (statutory when a jurisdiction is configured, custom always); open
  todos from the todo store in the todo skill's own order.
* :func:`choose_one_thing` — the brief's section 8, "the one thing",
  picked by an explicit deterministic tier ordering over those
  candidates (see ONE_THING_RULE). Never an LLM choice: same inputs,
  same pick, on the call and in the app.
* :func:`run_knowledge_maintenance` — the note-taker's silent step:
  the wiki curator runs over the workspace's recent memory and events,
  the day's meeting notes (WP34's output) and Drive changes are folded
  into the wiki's daily page, and every change is written up in the
  wiki's ``change-log.md``. The brief hears about it as exactly one
  line — section 6, "Notes updated" — and nothing more.
* :func:`build_section_lines` — the template's 8 daily sections as
  structured lines (health, today, needs_review, pipeline, money,
  notes, backup, one_thing): one builder behind the workspace API's
  brief payload for the app home, and :func:`enrich_payload`, which
  stamps the same facts into a daily payload so the foundation's own
  text render (``chief_of_staff.render_daily_summary``) shows them in
  the same order on the call.

Honesty rules, the house's: a pipeline the workspace never set up
reports unavailable, never an invented "none"; an empty-but-set-up
pipeline reports "none". Nothing here claims live proof — these are
reads over the workspace's own records, and per-capability proof
status lives in the docs (the wiring audit), not in the brief.
"""
from __future__ import annotations

import json
import os
import sys
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Mapping, Sequence

_VOICE_DIR = Path(__file__).resolve().parent
_REPO_ROOT = _VOICE_DIR.parents[1]
_PATHS = [
    _REPO_ROOT / "shared" / "scripts",
    _REPO_ROOT / "skills" / "daily-briefing" / "scripts",
    _REPO_ROOT / "skills" / "pipeline-manager" / "scripts",
    _REPO_ROOT / "skills" / "bookkeeper" / "scripts",
    _REPO_ROOT / "skills" / "todo-list" / "scripts",
    _REPO_ROOT / "skills" / "note-taker" / "scripts",
]
for _p in _PATHS:
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

# The one-thing ordering (section 8). Candidates are considered tier
# by tier; the first tier with a candidate wins, and each tier's own
# sort is total (every tie ends at a name or id), so the pick is
# deterministic. An overdue deadline outranks a routine (medium/low)
# queue item; a high-risk queue item — the kind that reaches outside
# the business — outranks money and tasks; stale deals and routine
# queue items sit below anything with a date or a person waiting.
ONE_THING_RULE = (
    "1 overdue deadline · 2 high-risk queue item · 3 overdue invoice · "
    "4 medium-risk queue item · 5 overdue then high-priority todo · "
    "6 stale deal · 7 low-risk queue item · 8 deadline due within 7 days"
)

# How far back the silent knowledge run looks for new material.
_KNOWLEDGE_LOOKBACK = timedelta(hours=48)

# The wiki curator's own housekeeping writes (its catalog, overview
# and action log refreshing themselves). They settle the wiki's
# bookkeeping; they are not the owner's notes changing.
_BOOKKEEPING_DETAILS = frozenset(
    {"refresh content catalog", "refresh wiki overview", "append action log"}
)


def _plain(value: Any) -> Any:
    """A config (loader object or mapping) as plain dicts/lists."""
    if hasattr(value, "to_plain_dict"):
        return value.to_plain_dict()
    if isinstance(value, Mapping):
        return {k: _plain(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_plain(v) for v in value]
    return value


def _num(value: Any) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _money(amount: Any) -> str:
    return f"{_num(amount):,.2f}"


# -- pipeline (skills/pipeline-manager) -----------------------------------------


def pipeline_configured(config: Any) -> bool:
    """Whether this workspace has a pipeline set up at all.

    The pipeline manager's own contract: ``sales_stages`` in
    company.yaml is what makes the pipeline real (its loader refuses
    to run without it). A store that already holds deals is the other
    proof. Anything else — a bare workspace, the auto-created empty
    store template — is NOT configured, and the brief must say
    unavailable rather than pretend an empty pipeline.
    """
    plain = _plain(config)
    if isinstance(plain, Mapping):
        stages = plain.get("sales_stages")
        if isinstance(stages, list) and stages:
            return True
    try:
        import state_db

        with state_db._open_db(config) as db:  # noqa: SLF001 — read-only peek
            row = db.get_kv("pipeline")
        deals = row.get("deals") if isinstance(row, Mapping) else None
        return bool(deals)
    except Exception:
        return False


def collect_pipeline_detail(
    config: Any, *, today: date | None = None
) -> dict[str, Any]:
    """Stale deals BY NAME, from the pipeline manager's own logic.

    ``{"configured": False, ...}`` when the workspace has no pipeline
    (see :func:`pipeline_configured`); otherwise the stale deals the
    skill's ``is_stale_deal`` flags, stalest first, with the active
    count alongside. A configured pipeline with nothing stale is an
    honest empty list — the caller renders "none".
    """
    today = today or date.today()
    if not pipeline_configured(config):
        return {"configured": False, "stale": [], "active": 0}
    import pipeline as pipeline_mod

    data = pipeline_mod.load_pipeline_store(config, strict=False)
    deals = data.get("deals") if isinstance(data, Mapping) else None
    stale: list[dict[str, Any]] = []
    active = 0
    for deal in deals or []:
        if not isinstance(deal, Mapping):
            continue
        is_stale, age = pipeline_mod.is_stale_deal(deal, config, today)
        stage = str(deal.get("stage") or "")
        if stage not in pipeline_mod.terminal_stages(config):
            active += 1
        if is_stale:
            stale.append(
                {
                    "id": str(deal.get("id") or ""),
                    "client_name": str(deal.get("client_name") or ""),
                    "stage": stage,
                    "stale_days": int(age) if age is not None else None,
                }
            )
    stale.sort(
        key=lambda d: (
            -(d["stale_days"] if d["stale_days"] is not None else 1 << 30),
            d["client_name"],
            d["id"],
        )
    )
    return {"configured": True, "stale": stale, "active": active}


# -- bookkeeper (skills/bookkeeper records) -------------------------------------


def collect_bookkeeper_detail(
    config: Any, root: str | Path, *, today: date | None = None
) -> dict[str, Any]:
    """Overdue invoices and money due, by name and amount.

    Reads the same invoice records the foundation's bookkeeper panel
    counts (``weekly_summary._load_records``: invoices.yaml first, the
    store as fallback), with the panel's own status filter (paid and
    cancelled/void/written-off are out; drafts count). Money due is
    the outstanding receivables total per currency — every unpaid sent
    invoice, not only the overdue ones.
    """
    today = today or date.today()
    from weekly_summary import _amount, _fallback_currency, _load_records

    sources: dict[str, Any] = {}
    records = _load_records(
        config if isinstance(config, Mapping) else _plain(config),
        "invoices.yaml",
        "invoices",
        "invoices",
        sources,
        root=Path(root),
    )
    fallback_ccy = _fallback_currency(
        config if isinstance(config, Mapping) else _plain(config)
    )
    cancelled = {"cancelled", "void", "written_off"}
    overdue: list[dict[str, Any]] = []
    money_due: dict[str, float] = {}
    bills_due: dict[str, float] = {}
    for inv in records or []:
        if not isinstance(inv, Mapping):
            continue
        status = str(inv.get("status") or "").strip().lower()
        if status == "paid" or status in cancelled:
            continue
        amt = _amount(inv)
        if amt is None:
            continue
        direction = str(inv.get("direction") or "").strip().lower()
        ccy = str(inv.get("currency") or fallback_ccy)
        due = inv.get("due_date")
        due_date: date | None = None
        if isinstance(due, date):
            due_date = due
        elif due:
            try:
                due_date = date.fromisoformat(str(due)[:10])
            except ValueError:
                due_date = None
        if direction == "sent":
            money_due[ccy] = money_due.get(ccy, 0.0) + float(amt)
        elif direction == "received":
            bills_due[ccy] = bills_due.get(ccy, 0.0) + float(amt)
        if due_date is not None and due_date < today:
            overdue.append(
                {
                    "id": str(inv.get("id") or ""),
                    "counterparty": str(
                        inv.get("counterparty") or inv.get("client") or ""
                    ),
                    "direction": direction,
                    "amount": float(amt),
                    "currency": ccy,
                    "due_date": due_date.isoformat(),
                    "days_overdue": (today - due_date).days,
                }
            )
    overdue.sort(key=lambda i: (i["due_date"], i["id"]))
    return {
        "overdue": overdue,
        "money_due": {c: _money(v) for c, v in sorted(money_due.items())},
        "bills_due": {c: _money(v) for c, v in sorted(bills_due.items())},
    }


# -- deadlines (shared/scripts/deadlines.py) -------------------------------------


def collect_deadlines_detail(
    config: Any, *, today: date | None = None
) -> dict[str, Any]:
    """Overdue and near deadlines from the template's deadline engine.

    Statutory deadlines are computed when the company names a
    jurisdiction; custom deadlines from company.yaml always are. Days
    are recomputed against ``today`` so the answer is a pure function
    of the config and the date. Entries marked done are out (the
    engine's own rule). ``available`` is False only when the engine
    itself could not run — a workspace with no deadlines configured
    is available and empty, which the brief renders as "none".
    """
    today = today or date.today()
    import deadlines as deadlines_mod

    plain = _plain(config)
    if not isinstance(plain, Mapping):
        return {"available": False, "overdue": [], "due_soon": [], "error": "config"}
    entries: list[dict[str, Any]] = []
    errors: list[str] = []
    code = deadlines_mod._jurisdiction_code(plain)  # noqa: SLF001 — the engine's resolver
    if code:
        try:
            pack = deadlines_mod.load_jurisdiction_pack(code)
            company = deadlines_mod._company_section(plain)  # noqa: SLF001
            entries.extend(
                deadlines_mod.compute_statutory(
                    pack, {**dict(company), "company": dict(company)}
                )
            )
        except Exception as exc:
            errors.append(type(exc).__name__)
    section = plain.get("deadlines")
    custom_raw = (
        section.get("custom") if isinstance(section, Mapping) else section
    )
    try:
        entries.extend(deadlines_mod.compute_custom(custom_raw))
    except Exception as exc:
        errors.append(type(exc).__name__)
    if errors and not entries:
        return {
            "available": False,
            "overdue": [],
            "due_soon": [],
            "error": errors[0],
        }
    overdue: list[dict[str, Any]] = []
    due_soon: list[dict[str, Any]] = []
    for entry in entries:
        if str(entry.get("status") or "").strip().lower() == "done":
            continue
        try:
            due = date.fromisoformat(str(entry.get("due_date"))[:10])
        except (TypeError, ValueError):
            continue
        days = (due - today).days
        row = {
            "name": str(entry.get("name") or ""),
            "due_date": due.isoformat(),
            "days_until": days,
            "source": str(entry.get("source") or ""),
        }
        if days < 0:
            overdue.append(row)
        elif days <= 30:
            due_soon.append(row)
    overdue.sort(key=lambda r: (r["due_date"], r["name"]))
    due_soon.sort(key=lambda r: (r["due_date"], r["name"]))
    return {"available": True, "overdue": overdue, "due_soon": due_soon, "error": None}


# -- todos (skills/todo-list) -----------------------------------------------------


def collect_todos_detail(
    config: Any, *, today: date | None = None
) -> dict[str, Any]:
    """Open todos in the todo skill's own order, overdue flagged."""
    today = today or date.today()
    import state_db

    data = state_db.load_store("todos", config, validate=False)
    records = data.get("todos") if isinstance(data, Mapping) else None
    try:
        import todo as todo_mod

        sort_key = todo_mod.sort_key
        normalize = todo_mod.normalize
    except Exception:  # the skill's ordering, inlined as a fallback
        order = {"high": 0, "medium": 1, "low": 2}

        def sort_key(t: Mapping[str, Any]) -> tuple[int, str, str]:
            return (
                order.get(str(t.get("priority")), 99),
                str(t.get("due") or "9999-12-31"),
                str(t.get("id", "")),
            )

        def normalize(t: dict[str, Any]) -> dict[str, Any]:
            return t

    open_items: list[dict[str, Any]] = []
    for raw in records or []:
        if not isinstance(raw, Mapping):
            continue
        item = normalize(dict(raw))
        if str(item.get("status") or "") != "open":
            continue
        due_raw = item.get("due")
        due: date | None = None
        if isinstance(due_raw, date):
            due = due_raw
        elif due_raw:
            try:
                due = date.fromisoformat(str(due_raw)[:10])
            except ValueError:
                due = None
        open_items.append(
            {
                "id": str(item.get("id") or ""),
                "title": str(item.get("title") or ""),
                "priority": str(item.get("priority") or ""),
                "due": due.isoformat() if due else None,
                "overdue": bool(due and due < today),
            }
        )
    open_items.sort(key=lambda t: sort_key(t))
    return {"open": open_items}


# -- the review queue as one-thing candidates -------------------------------------


def collect_queue_candidates(config: Any) -> list[dict[str, Any]]:
    """Requested queue items with their risk, oldest first."""
    import state_db
    from action_risk import get_action_risk

    actions = state_db.list_pending_actions(
        config, state="requested", include_expired=False
    )
    out: list[dict[str, Any]] = []
    for action in actions or []:
        if not isinstance(action, Mapping):
            continue
        action_type = str(action.get("type") or action.get("action_type") or "")
        out.append(
            {
                "id": str(action.get("id") or ""),
                "type": action_type,
                "risk": get_action_risk(action_type),
                "summary": str(action.get("summary") or ""),
                "created_at": str(action.get("created_at") or ""),
            }
        )
    return out


# -- the one thing ------------------------------------------------------------------


def choose_one_thing(
    *,
    deadlines_overdue: Sequence[Mapping[str, Any]] = (),
    queue: Sequence[Mapping[str, Any]] = (),
    invoices_overdue: Sequence[Mapping[str, Any]] = (),
    todos: Sequence[Mapping[str, Any]] = (),
    stale_deals: Sequence[Mapping[str, Any]] = (),
    deadlines_due_soon: Sequence[Mapping[str, Any]] = (),
) -> dict[str, Any] | None:
    """The single highest-priority item, by ONE_THING_RULE.

    Pure and deterministic: the inputs are the detail collectors'
    outputs, every tier sorts on a total key, and the first non-empty
    tier wins. Returns ``{"kind", "label", "ref"}`` or None when
    nothing anywhere needs the owner.
    """
    # Tier 1 — overdue deadlines, earliest due first.
    tier = sorted(
        deadlines_overdue,
        key=lambda d: (str(d.get("due_date") or ""), str(d.get("name") or "")),
    )
    if tier:
        d = tier[0]
        return {
            "kind": "deadline",
            "label": f"Overdue deadline: {d.get('name')} (due {d.get('due_date')})",
            "ref": str(d.get("name") or ""),
        }

    def _queue_tier(risk: str) -> Mapping[str, Any] | None:
        items = sorted(
            (q for q in queue if str(q.get("risk") or "") == risk),
            key=lambda q: (str(q.get("created_at") or ""), str(q.get("id") or "")),
        )
        return items[0] if items else None

    def _queue_pick(risk: str) -> dict[str, Any] | None:
        item = _queue_tier(risk)
        if item is None:
            return None
        return {
            "kind": "queue",
            "label": str(item.get("summary") or item.get("id") or ""),
            "ref": str(item.get("id") or ""),
        }

    # Tier 2 — high-risk queue items.
    pick = _queue_pick("high")
    if pick:
        return pick
    # Tier 3 — overdue invoices, earliest due, then largest amount.
    tier = sorted(
        invoices_overdue,
        key=lambda i: (
            str(i.get("due_date") or ""),
            -_num(i.get("amount")),
            str(i.get("id") or ""),
        ),
    )
    if tier:
        inv = tier[0]
        who = f"{inv.get('counterparty')}, " if inv.get("counterparty") else ""
        return {
            "kind": "invoice",
            "label": (
                f"Overdue invoice {inv.get('id')}: {who}"
                f"{inv.get('currency')} {_money(inv.get('amount'))} "
                f"({inv.get('days_overdue')} days overdue)"
            ),
            "ref": str(inv.get("id") or ""),
        }
    # Tier 4 — medium-risk queue items.
    pick = _queue_pick("medium")
    if pick:
        return pick
    # Tier 5 — overdue todos, then high-priority todos.
    overdue_todos = sorted(
        (t for t in todos if t.get("overdue")),
        key=lambda t: (str(t.get("due") or ""), str(t.get("title") or "")),
    )
    if overdue_todos:
        t = overdue_todos[0]
        return {
            "kind": "todo",
            "label": f"Overdue task: {t.get('title')}",
            "ref": str(t.get("id") or ""),
        }
    high_todos = sorted(
        (t for t in todos if str(t.get("priority") or "") == "high"),
        key=lambda t: (str(t.get("due") or "9999-12-31"), str(t.get("title") or "")),
    )
    if high_todos:
        t = high_todos[0]
        return {
            "kind": "todo",
            "label": f"High-priority task: {t.get('title')}",
            "ref": str(t.get("id") or ""),
        }
    # Tier 6 — stale deals, stalest first.
    tier = sorted(
        stale_deals,
        key=lambda d: (
            -(d["stale_days"] if isinstance(d.get("stale_days"), int) else 1 << 30),
            str(d.get("client_name") or ""),
            str(d.get("id") or ""),
        ),
    )
    if tier:
        d = tier[0]
        days = d.get("stale_days")
        suffix = f" ({days} days idle)" if isinstance(days, int) else ""
        return {
            "kind": "deal",
            "label": f"Stale deal: {d.get('client_name')}{suffix}",
            "ref": str(d.get("id") or ""),
        }
    # Tier 7 — low-risk (routine) queue items.
    pick = _queue_pick("low")
    if pick:
        return pick
    # Tier 8 — deadlines due within 7 days.
    tier = sorted(
        (d for d in deadlines_due_soon if _num(d.get("days_until")) <= 7),
        key=lambda d: (str(d.get("due_date") or ""), str(d.get("name") or "")),
    )
    if tier:
        d = tier[0]
        return {
            "kind": "deadline",
            "label": f"Deadline coming: {d.get('name')} (due {d.get('due_date')})",
            "ref": str(d.get("name") or ""),
        }
    return None


# -- knowledge maintenance (skills/note-taker) -------------------------------------


def _note_title(entry: Any) -> str:
    """A meeting-note reference (path or mapping) as a readable title."""
    if isinstance(entry, Mapping):
        for key in ("title", "label", "name"):
            if entry.get(key):
                return str(entry[key])
        entry = entry.get("path") or entry.get("note") or ""
    text = str(entry or "")
    if "/" in text or text.endswith(".md"):
        stem = Path(text).stem
        # WP34 note names are <date>-<slug>.md — drop the date prefix.
        parts = stem.split("-", 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
            stem = parts[3]
        return stem.replace("-", " ").replace("_", " ").strip() or stem
    return text


def _wiki_path(config: Any, root: Path) -> Path:
    import wiki_curator

    return wiki_curator._wiki_path(_plain(config), root)  # noqa: SLF001


def run_knowledge_maintenance(
    config: Any,
    root: str | Path,
    *,
    now: datetime | None = None,
    meeting_notes: Sequence[Any] = (),
    drive_items: Sequence[Any] = (),
) -> dict[str, Any]:
    """The note-taker's silent run over the workspace's knowledge.

    The wiki curator curates the last 48 hours of memory items and
    workspace events into the wiki (the skill's own behaviour, writes
    on). The day's meeting notes and Drive changes are folded into the
    wiki's daily page for today. When anything changed, one entry is
    appended to the wiki's ``change-log.md`` — the record the brief's
    section 6 line ("Notes updated") and the app both read back.

    Returns counts and flags only, never content.
    """
    import wiki_curator

    root = Path(root)
    now = now or datetime.now(timezone.utc)
    curator = wiki_curator.WikiCurator(config, dry_run=False)
    curator.ensure_dirs()

    note_titles = [_note_title(n) for n in meeting_notes]
    note_titles = [t for t in note_titles if t]
    drive_names = [
        str(d.get("name")) if isinstance(d, Mapping) else str(d)
        for d in drive_items
    ]
    drive_names = [n for n in drive_names if n and n != "None"]
    # The fold goes first, so the curator's own catalog refresh in
    # the same run already counts the daily page — a second run over
    # the same material then changes nothing at all.
    folded = _fold_daily_page(curator, now, note_titles, drive_names)

    cutoff = now - _KNOWLEDGE_LOOKBACK
    items = wiki_curator.load_memory_items(curator.project_root, cutoff, now)
    items.extend(wiki_curator.load_recent_events(config, cutoff, now))
    items.sort(key=lambda item: item.timestamp)
    curator.curate_items(items)
    # The curator also refreshes its own catalog/overview/log on the
    # way through; those bookkeeping writes settle the wiki but are
    # not the owner's notes changing, so they never count as an
    # update and never earn a change-log entry on their own.
    material = [
        c
        for c in curator.changes
        if str(getattr(c, "detail", "")) not in _BOOKKEEPING_DETAILS
    ]
    pages_changed = len(material)

    changed = pages_changed > 0 or folded > 0
    changelog: str | None = None
    if changed:
        changelog = str(
            _append_change_log(
                curator.wiki_path,
                now,
                pages_changed=pages_changed,
                changes=material,
                note_titles=note_titles if folded else [],
                drive_names=drive_names if folded else [],
            )
        )
    return {
        "changed": changed,
        "pages_changed": pages_changed,
        "meeting_notes_folded": len(note_titles) if folded else 0,
        "drive_items_noted": len(drive_names) if folded else 0,
        "changelog": changelog,
    }


def _fold_daily_page(
    curator: Any,
    now: datetime,
    note_titles: Sequence[str],
    drive_names: Sequence[str],
) -> int:
    """Fold today's meeting notes / Drive changes into the daily wiki page.

    Idempotent (the curator's bullet append dedupes), so a retry adds
    nothing twice. Returns how many bullets were actually added.
    """
    import wiki_curator

    if not note_titles and not drive_names:
        return 0
    day = now.date().isoformat()
    path = curator.page_path("daily", day)
    existed = path.exists()
    if existed:
        frontmatter, body, _has = wiki_curator.split_frontmatter(
            path.read_text(encoding="utf-8")
        )
    else:
        frontmatter = {
            "title": day,
            "type": "daily",
            "created": now.isoformat(),
            "updated": now.isoformat(),
        }
        body = f"# {day}\n"
    added = 0
    if note_titles:
        body, did = wiki_curator._append_bullets(  # noqa: SLF001
            body, "Meetings", [f"Meeting note: {t}" for t in note_titles]
        )
        added += len(note_titles) if did else 0
    if drive_names:
        body, did = wiki_curator._append_bullets(  # noqa: SLF001
            body, "Files changed", list(drive_names)
        )
        added += len(drive_names) if did else 0
    if added:
        frontmatter["updated"] = now.isoformat()
        content = wiki_curator.join_frontmatter(frontmatter, body)
        curator.maybe_write(
            path, content, "update" if existed else "create", "daily knowledge fold"
        )
    return added


def _append_change_log(
    wiki_path: Path,
    now: datetime,
    *,
    pages_changed: int,
    changes: Sequence[Any],
    note_titles: Sequence[str],
    drive_names: Sequence[str],
) -> Path:
    """One dated entry in the wiki's change-log.md (created on first use)."""
    path = wiki_path / "change-log.md"
    lines: list[str] = []
    if not path.exists():
        lines.append("# Knowledge change log\n")
    lines.append(f"## {now:%Y-%m-%d %H:%M} UTC")
    if pages_changed:
        names = []
        for change in list(changes)[:5]:
            try:
                names.append(Path(change.path).name)
            except Exception:
                continue
        suffix = f" ({', '.join(names)})" if names else ""
        lines.append(f"- Knowledge pages changed: {pages_changed}{suffix}")
    if note_titles:
        lines.append(
            f"- Meeting notes folded: {len(note_titles)} ({', '.join(note_titles[:3])})"
        )
    if drive_names:
        lines.append(
            f"- Drive files noted: {len(drive_names)} ({', '.join(drive_names[:3])})"
        )
    lines.append("")
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as fh:
        fh.write("\n".join(lines))
    return path


def notes_updated_on(config: Any, root: str | Path, day: date) -> bool:
    """Whether the knowledge change log holds an entry dated ``day``."""
    try:
        path = _wiki_path(config, Path(root)) / "change-log.md"
        if not path.exists():
            return False
        prefix = f"## {day.isoformat()}"
        return any(
            line.startswith(prefix)
            for line in path.read_text(encoding="utf-8").splitlines()
        )
    except Exception:
        return False


# -- the 8 section lines -----------------------------------------------------------


def _pipeline_line(detail: Mapping[str, Any]) -> str:
    if not detail.get("configured"):
        return "Pipeline unavailable — no pipeline is set up for this workspace."
    stale = detail.get("stale") or []
    if not stale:
        return "No stale deals."
    parts = []
    for deal in stale[:3]:
        days = deal.get("stale_days")
        idle = f", {days} days idle" if isinstance(days, int) else ""
        parts.append(f"{deal.get('client_name')} ({deal.get('stage')}{idle})")
    suffix = f", and {len(stale) - 3} more" if len(stale) > 3 else ""
    return f"Stale deals: {'; '.join(parts)}{suffix}."


def _money_line(detail: Mapping[str, Any]) -> str:
    overdue = detail.get("overdue") or []
    money_due = detail.get("money_due") or {}
    if not overdue and not money_due:
        return "Nothing overdue, nothing outstanding."
    parts: list[str] = []
    if overdue:
        bits = []
        for inv in overdue[:3]:
            who = f" {inv.get('counterparty')}" if inv.get("counterparty") else ""
            bits.append(
                f"{inv.get('id')}{who}: {inv.get('currency')} "
                f"{_money(inv.get('amount'))} ({inv.get('days_overdue')} days overdue)"
            )
        suffix = f", and {len(overdue) - 3} more" if len(overdue) > 3 else ""
        parts.append(f"Overdue: {'; '.join(bits)}{suffix}")
    if money_due:
        totals = ", ".join(f"{c} {v}" for c, v in money_due.items())
        parts.append(f"Money due: {totals}")
    return ". ".join(parts) + "."


def _pin_lock_active(root: Path, now: datetime) -> bool:
    """Whether the workspace's call PIN approvals are locked (WP40).

    Reads the PIN gate's account state file (``pin_account.json``:
    failure timestamps and the lock's end, never digits) through
    the gate module, which owns the file's shape. No file, no lock
    or an expired lock are all simply False.
    """
    from .pin_gate import account_lock_active

    return account_lock_active(root / "pin_account.json", now=now.timestamp())


def _pin_store_state(root: Path, now: datetime) -> str:
    """"ok", "locked" or "unreadable" (WP79e-1b-2b): an error is never ok."""
    try:
        from .pin_gate import pin_store_state

        return pin_store_state(root / "pin_account.json", now=now.timestamp())
    except Exception:  # noqa: BLE001 - fails closed
        return "unreadable"


# -- connection health (WP53) ---------------------------------------------------
# A failed mail or calendar read used to come back as an empty list, so
# an expired token read as "0 mail, nothing new". The daily briefing
# now marks such a source "unavailable" (the account needs
# reconnecting) or "failed" (a passing failure). These helpers turn
# that into one owner line and a small status file the app reads. The
# file holds statuses only, never the provider's error text.

CONNECTION_HEALTH_FILE = "connection_health.json"
_CONNECTION_SOURCES = (("gmail", "email"), ("calendar", "calendar"))
RECONNECT = "reconnect"
RETRY = "retry"
PARTIAL = "partial"  # WP84: some of the source's reads failed
NO_ACCESS = "no_access"  # WP84e: the grant never allowed this read


def connection_problems(payload: Mapping[str, Any] | None) -> dict[str, str]:
    """{"email"|"calendar": "reconnect"|"retry"|"partial"} for each source whose
    read failed in this payload's live briefing. Empty when all read."""
    sections = payload.get("sections") if isinstance(payload, Mapping) else None
    briefing = sections.get("briefing") if isinstance(sections, Mapping) else None
    live = briefing.get("live") if isinstance(briefing, Mapping) else None
    if not isinstance(live, Mapping) or not live.get("available"):
        return {}
    sources = live.get("sources")
    if not isinstance(sources, Mapping):
        return {}
    out: dict[str, str] = {}
    for name, label in _CONNECTION_SOURCES:
        src = sources.get(name)
        if not isinstance(src, Mapping):
            continue
        status = src.get("status")
        err = str(src.get("error") or "")
        # WP84e: Google only (Microsoft 365 permission gaps stay "reconnect":
        # an admin-consent problem, and the app's row speaks of Google).
        if status == "unavailable" and "SCOPE_NOT_GRANTED" in err and "Google" in err:
            out[label] = NO_ACCESS
        elif status == "unavailable":
            out[label] = RECONNECT
        elif status == "failed":
            out[label] = RETRY
        elif src.get("partial_failure"):
            out[label] = PARTIAL  # WP84: a partly failed read may miss items
    return out


def connection_alert_line(
    problems: Mapping[str, str], alerted: Sequence[str] = ()
) -> str | None:
    """One owner sentence for the failed reads, or None when none failed.

    The same text is spoken on the call and shown in the brief, so it
    never reads out an address: the app's row carries the support
    email, one tap away.
    """
    if not problems:
        return None
    reconnect = [k for k in ("email", "calendar") if problems.get(k) == RECONNECT]
    retry = [k for k in ("email", "calendar") if problems.get(k) == RETRY]
    partial = [k for k in ("email", "calendar") if problems.get(k) == PARTIAL]
    no_access = [k for k in ("email", "calendar") if problems.get(k) == NO_ACCESS]
    parts: list[str] = []
    if no_access:
        them = "them" if len(no_access) > 1 else "it"
        if all(k in alerted for k in no_access):
            parts.append(
                f"WorkPal doesn't have permission to read your {' or '.join(no_access)} "
                f"yet, so I've left {them} out. Our support team has been told and "
                "will fix it within one business day."
            )
        else:
            parts.append(
                f"WorkPal doesn't have permission to read your {' or '.join(no_access)} "
                f"yet, so I've left {them} out. Open the app and tap the first item "
                "on Home to let me in."
            )
    if reconnect:
        # There is no self-serve reconnect yet: support re-imports the
        # account's access, so the line says who fixes it. Once WP58
        # has told support, the owner has nothing to do.
        told = all(k in alerted for k in reconnect)
        if told:
            what = " or ".join(reconnect)
            them = "them" if len(reconnect) > 1 else "it"
            conns = "Both connections have" if len(reconnect) > 1 else "The connection has"
            parts.append(
                f"I couldn't read your {what} today, so I've left {them} "
                f"out. {conns} stopped working. Our support team has been "
                f"told and will reconnect {them} within one business day."
            )
        elif len(reconnect) > 1:
            parts.append(
                "I couldn't read your email or calendar today, so I've left "
                "them out. Both connections have stopped working. Open the "
                "app and tap Email support, and we'll reconnect them within "
                "one business day."
            )
        else:
            parts.append(
                f"I couldn't read your {reconnect[0]} today, so I've left it "
                "out. The connection has stopped working. Open the app and "
                "tap Email support, and we'll reconnect it within one "
                "business day."
            )
    if retry:
        what = " or ".join(retry)
        parts.append(
            f"I couldn't reach your {what} today, so this brief may be "
            "missing items. I'll try again tomorrow."
        )
    if partial:
        parts.append(
            f"I could only read part of your {' and '.join(partial)} today, so "
            "this brief may be missing items. I'll try again tomorrow."
        )
    return " ".join(parts)


def clear_connection_health(
    root: str | Path, *, now: datetime | None = None
) -> None:
    """Record that the connections were just renewed (support re-import).

    Written as a fresh, empty record rather than deleting the file, so
    a daily run that read the old record before the import can see the
    record changed and leave it alone (see connection_health_stamp).
    """
    now = now or datetime.now(timezone.utc)
    _write_record(
        root,
        {"checked_at": now.isoformat(), "problems": {}, "support_alerted": [],
         "cleared": True},
    )


def connection_health_stamp(root: str | Path) -> bytes | None:
    """The record's exact bytes, or None: to notice a change mid-run."""
    try:
        return (Path(root) / CONNECTION_HEALTH_FILE).read_bytes()
    except OSError:
        return None


def _write_record(root: str | Path, record: Mapping[str, Any]) -> None:
    path = Path(root) / CONNECTION_HEALTH_FILE
    tmp = path.with_name(f"{path.name}.{os.getpid()}.tmp")
    tmp.write_text(json.dumps(record, sort_keys=True), encoding="utf-8")
    os.replace(tmp, path)


def write_connection_health(
    root: str | Path,
    payload: Mapping[str, Any] | None,
    *,
    now: datetime | None = None,
    support_alerted: Sequence[str] = (),
) -> dict[str, str] | None:
    """Record this run's connection statuses for the app, atomically.

    Only written when the payload carries a live briefing, so a run
    that never tried to read leaves the last record standing.
    """
    sections = payload.get("sections") if isinstance(payload, Mapping) else None
    briefing = sections.get("briefing") if isinstance(sections, Mapping) else None
    live = briefing.get("live") if isinstance(briefing, Mapping) else None
    if not isinstance(live, Mapping) or not live.get("available"):
        return None
    problems = connection_problems(payload)
    now = now or datetime.now(timezone.utc)
    # WP58: support was told about these breaks; kept only while the
    # connection is still broken, so a new break alerts again.
    # WP84e: a grant that can't read is alerted like a reconnect, so
    # it is remembered the same way (or support is emailed every day).
    alerted = sorted(
        k for k in set(support_alerted) if problems.get(k) in (RECONNECT, NO_ACCESS)
    )
    record = {
        "checked_at": now.isoformat(),
        "problems": problems,
        "support_alerted": alerted,
    }
    _write_record(root, record)
    return problems


def read_connection_health(root: str | Path) -> dict[str, Any] | None:
    """The last recorded connection statuses, or None when unknown."""
    try:
        record = json.loads(
            (Path(root) / CONNECTION_HEALTH_FILE).read_text(encoding="utf-8")
        )
    except Exception:
        return None
    if not isinstance(record, Mapping):
        return None
    problems = record.get("problems")
    if not isinstance(problems, Mapping):
        return None
    clean = {
        str(k): str(v)
        for k, v in problems.items()
        if k in ("email", "calendar") and v in (RECONNECT, RETRY, PARTIAL, NO_ACCESS)
    }
    raw_alerted = record.get("support_alerted")
    alerted = sorted(
        str(k)
        for k in (raw_alerted if isinstance(raw_alerted, list) else [])
        if clean.get(str(k)) in (RECONNECT, NO_ACCESS)
    )
    return {
        "checked_at": record.get("checked_at"),
        "problems": clean,
        "support_alerted": alerted,
    }


def recorded_support_alerts(root: str | Path) -> list[str]:
    """The connections support has already been told about (WP58)."""
    record = read_connection_health(root)
    return list(record["support_alerted"]) if record else []


def build_section_lines(
    config: Any,
    root: str | Path,
    *,
    payload: Mapping[str, Any] | None = None,
    knowledge_changed: bool | None = None,
    now: datetime | None = None,
) -> dict[str, Any]:
    """The template's 8 daily sections as structured lines.

    One builder for both doors: the app home (via the workspace API)
    and any text render. ``payload`` (a foundation daily payload, when
    the caller already built one) supplies the health/briefing facts;
    without it they are collected locally — state and store reads
    only, never a provider call. Every collector is contained: a
    failing source degrades its own line, never the whole brief.
    """
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    today = now.date()

    def _contained(fn: Any, fallback: Any) -> Any:
        try:
            return fn()
        except Exception:
            return fallback

    pipeline_detail = _contained(
        lambda: collect_pipeline_detail(config, today=today),
        {"configured": False, "stale": [], "active": 0},
    )
    bookkeeper_detail = _contained(
        lambda: collect_bookkeeper_detail(config, root, today=today),
        {"overdue": [], "money_due": {}, "bills_due": {}},
    )
    deadlines_detail = _contained(
        lambda: collect_deadlines_detail(config, today=today),
        {"available": False, "overdue": [], "due_soon": []},
    )
    todos_detail = _contained(
        lambda: collect_todos_detail(config, today=today), {"open": []}
    )
    queue = _contained(lambda: collect_queue_candidates(config), [])

    sections = payload.get("sections") if isinstance(payload, Mapping) else None
    sections = sections if isinstance(sections, Mapping) else {}

    # 1 — system health.
    health_panel = sections.get("system_health")
    if not isinstance(health_panel, Mapping):
        import chief_of_staff

        health_panel = _contained(
            lambda: chief_of_staff.collect_system_health_panel(
                config, str(root / "company.yaml")
            ),
            {},
        )
    if health_panel.get("status") == "ok":
        health = "System health: ok."
    else:
        notes = list(health_panel.get("errors") or []) + list(
            health_panel.get("warnings") or []
        )
        health = "System health: needs attention"
        health += f" ({notes[0]})" if notes else ""
        health += "."
    alerted = _contained(lambda: recorded_support_alerts(root), [])
    if isinstance(payload, Mapping):
        problems = _contained(lambda: connection_problems(payload), {})
    else:
        record = _contained(lambda: read_connection_health(root), None)
        problems = record["problems"] if record else {}
    alert = connection_alert_line(problems, alerted)
    if alert:
        # WP53: a failed mail or calendar read is a health fact.
        # Added to the line, never replacing another health problem.
        if health == "System health: ok.":
            health = "System health: needs attention."
        health = f"{health} {alert}"
    pin_state = _pin_store_state(root, now)
    if pin_state != "ok":
        # WP40: an active account-wide PIN lock is a health fact the
        # owner must hear — call approvals are locked, and why.
        # WP79e-1b-2b: an unreadable PIN record is too, in its own words.
        from .pin_gate import STORE_PAUSED_BRIEF

        health = STORE_PAUSED_BRIEF if pin_state == "unreadable" else (
            "System health: needs attention (call PIN approvals are "
            "locked after repeated failed PIN attempts; the lock "
            "clears on its own)."
        )
        if alert:
            health += f" {alert}"
    # WP82b-2b: calling in paused after wrong call PINs on a shared line.
    from . import call_unlock

    unlock_note = call_unlock.alert_line(
        _contained(lambda: call_unlock.read_alert(root), None))
    if unlock_note:
        if health == "System health: ok.":
            health = "System health: needs attention."
        health = f"{health} {unlock_note}."

    # 2 — today.
    today_line = _today_line(
        sections, deadlines_detail, todos_detail, today
    )

    # 3 — needs review.
    waiting = len(queue)
    needs_line = (
        f"{waiting} waiting for your yes."
        if waiting
        else "Nothing waiting for your yes."
    )

    # 7 — state safety.
    state_panel = sections.get("state")
    if not isinstance(state_panel, Mapping):
        import chief_of_staff

        state_panel = _contained(
            lambda: chief_of_staff.collect_state_safety_panel(config), {}
        )
    stuck = int(state_panel.get("stuck_executing_count") or 0)
    malformed = int(state_panel.get("malformed_count") or 0)
    if state_panel.get("status") == "ok" and not stuck and not malformed:
        backup = "State safety: ok."
    else:
        backup = f"State safety: {stuck} stuck, {malformed} malformed file(s)."

    # 6 — knowledge.
    if knowledge_changed is None:
        knowledge_changed = notes_updated_on(config, root, today)
    notes = "Notes updated." if knowledge_changed else "Notes up to date."

    # 8 — the one thing.
    one_thing = choose_one_thing(
        deadlines_overdue=deadlines_detail.get("overdue") or [],
        queue=queue,
        invoices_overdue=bookkeeper_detail.get("overdue") or [],
        todos=todos_detail.get("open") or [],
        stale_deals=pipeline_detail.get("stale") or [],
        deadlines_due_soon=deadlines_detail.get("due_soon") or [],
    )

    return {
        "health": health,
        "today": today_line,
        "needs_review": waiting,
        "needs_review_line": needs_line,
        "pipeline": _pipeline_line(pipeline_detail),
        "money": _money_line(bookkeeper_detail),
        "notes": notes,
        "backup": backup,
        "one_thing": one_thing,
        "connections": problems,
        "one_thing_line": (
            f"The one thing: {one_thing['label']}."
            if one_thing
            else "Nothing needs you right now."
        ),
    }


def _today_line(
    sections: Mapping[str, Any],
    deadlines_detail: Mapping[str, Any],
    todos_detail: Mapping[str, Any],
    today: date,
) -> str:
    briefing = sections.get("briefing")
    if isinstance(briefing, Mapping):
        live = briefing.get("live")
        if isinstance(live, Mapping) and live.get("available"):
            sources = live.get("sources") if isinstance(live.get("sources"), Mapping) else {}
            parts = []
            for name, label in (("gmail", "mail"), ("calendar", "calendar")):
                src = sources.get(name)
                if isinstance(src, Mapping):
                    if src.get("status") in ("unavailable", "failed"):
                        label = "email" if name == "gmail" else label
                        # WP53: a failed read is not zero items.
                        parts.append(f"{label} not checked")
                    else:
                        parts.append(f"{int(src.get('count') or 0)} {label}")
            overdue_n = len(deadlines_detail.get("overdue") or [])
            urgent = int(live.get("urgent_count") or 0) + overdue_n
            parts.append(f"{urgent} urgent")
            date_label = str(live.get("date") or today.isoformat())
            return f"{date_label}: {', '.join(parts)}."
    due_today = sum(
        1
        for d in deadlines_detail.get("due_soon") or []
        if _num(d.get("days_until")) == 0
    )
    tasks_today = sum(
        1 for t in todos_detail.get("open") or [] if t.get("due") == today.isoformat()
    )
    overdue_n = len(deadlines_detail.get("overdue") or [])
    return (
        f"{today.isoformat()}: {due_today} deadline(s) due today, "
        f"{tasks_today} task(s) due today, {overdue_n} overdue deadline(s)."
    )


_SECTION_HEADINGS = (
    ("health", "1. System health"),
    ("today", "2. Briefing"),
    ("needs_review_line", "3. Needs review"),
    ("pipeline", "4. Pipeline / CRM"),
    ("money", "5. Bookkeeper"),
    ("notes", "6. Knowledge maintenance"),
    ("backup", "7. State safety"),
    ("one_thing_line", "8. Recommended next"),
)


def render_brief_text(lines: Mapping[str, Any]) -> str:
    """The 8 section lines as text, in the template's order."""
    out = ["Daily brief", ""]
    for key, heading in _SECTION_HEADINGS:
        out.append(heading)
        out.append(f"  {lines.get(key, '')}")
        out.append("")
    return "\n".join(out).rstrip() + "\n"


def enrich_payload(
    payload: dict[str, Any],
    config: Any,
    root: str | Path,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Stamp the core-five facts into a foundation daily payload.

    Adds the ``deadlines`` section, the ``one_thing`` section and the
    knowledge panel's ``maintenance_updated`` flag, so
    ``chief_of_staff.render_daily_summary`` renders the same 8
    sections the app shows. Contained per fact: a failing collector
    leaves its section absent rather than breaking the brief.
    """
    root = Path(root)
    now = now or datetime.now(timezone.utc)
    today = now.date()
    sections = payload.setdefault("sections", {})

    deadlines_detail: Mapping[str, Any] = {"overdue": [], "due_soon": []}
    try:
        deadlines_detail = collect_deadlines_detail(config, today=today)
        sections["deadlines"] = {
            "available": bool(deadlines_detail.get("available")),
            "overdue": deadlines_detail.get("overdue") or [],
            "due_soon": deadlines_detail.get("due_soon") or [],
        }
    except Exception:
        pass

    try:
        pipeline_panel = sections.get("pipeline") or {}
        bookkeeper_panel = sections.get("bookkeeper") or {}
        todos_detail = collect_todos_detail(config, today=today)
        sections["one_thing"] = choose_one_thing(
            deadlines_overdue=deadlines_detail.get("overdue") or [],
            queue=collect_queue_candidates(config),
            invoices_overdue=bookkeeper_panel.get("overdue_invoices") or [],
            todos=todos_detail.get("open") or [],
            stale_deals=pipeline_panel.get("stale_deal_details") or [],
            deadlines_due_soon=deadlines_detail.get("due_soon") or [],
        )
    except Exception:
        sections.setdefault("one_thing", None)

    try:
        knowledge = sections.get("knowledge")
        if isinstance(knowledge, dict):
            knowledge["maintenance_updated"] = notes_updated_on(
                config, root, today
            )
    except Exception:
        pass

    try:
        # WP53: a failed mail or calendar read rides the health
        # section the same way, so the brief and the call say it.
        alert = connection_alert_line(
            connection_problems(payload), recorded_support_alerts(root)
        )
        health_panel = sections.get("system_health")
        if alert and isinstance(health_panel, dict):
            warnings = health_panel.setdefault("warnings", [])
            if isinstance(warnings, list):
                warnings.insert(0, alert)
            if health_panel.get("status") == "ok":
                health_panel["status"] = "warn"
    except Exception:
        pass

    try:
        # WP40: the owner alert for an account-wide PIN lock rides
        # the health section — a warning the text render prints and
        # the app line leads with — while the lock is live.
        health_panel = sections.get("system_health")
        pin_state = _pin_store_state(root, now)
        if pin_state != "ok" and isinstance(health_panel, dict):
            from .pin_gate import STORE_PAUSED_PANEL

            warnings = health_panel.setdefault("warnings", [])
            if isinstance(warnings, list):
                warnings.append(
                    STORE_PAUSED_PANEL if pin_state == "unreadable" else
                    "Call PIN approvals are locked after repeated "
                    "failed PIN attempts; the lock clears on its own."
                )
            if health_panel.get("status") == "ok":
                health_panel["status"] = "warn"
    except Exception:
        pass
    return payload
