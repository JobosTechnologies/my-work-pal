"""WP79c: the owner's own morning-brief questions.

The owner adds up to ``MAX_QUESTIONS`` questions in their own words, each
answered from a read WorkPal already has for the business: an app they
connected (``app:<read id>``, app_reads) or a flow listed for them
in the hub (hub_reads). Nothing else can be asked.

A question is checked before it is kept (``check``): the read runs now
and its answer goes through the same one-sentence step and checks as the
operator's brief questions (WP67b, hub_brief.summarize): every number in
the data, a name or number from the data, no number words, no links.
If it can't be answered, nothing is kept and the request is noted.

Each morning the questions run beside the brief's other app lines
(hub_brief.start), with their own day cache. The store is
``<root>/brief-questions.json`` (0600): the owner's words, the read and
the words passed to it. Nothing secret.

On a call or in Slack (WP79c-2) a checked question is held for ten
minutes (``hold``) while it is read back; ``take`` adds exactly what
was read back, only after the owner's yes. Nothing else can be added.

Off unless ``MWP_BRIEF_QUESTIONS=1`` (worker and web).
"""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import threading
import time
import uuid
from dataclasses import dataclass
from datetime import date, datetime
from pathlib import Path
from typing import Any, Callable, Mapping

from . import connect_cards, hub_brief, hub_client, hub_reads

logger = logging.getLogger("mwp_voice.brief_questions")

FLAG = "MWP_BRIEF_QUESTIONS"
FILE = "brief-questions.json"
CACHE = ".brief-questions-day.json"
PENDING = ".brief-question-pending.json"
PENDING_SECONDS = 600
MAX_QUESTIONS = 3
MAX_QUESTION = 120
MAX_QUERY = 80
APP_PREFIX = "app:"
ANY_APP = connect_cards.ALL_APPS   # the noted request when no app came close
# Reads the brief already answers in its own fixed lines (WP79a, WP79a-2).
FIXED = {"app:quickbooks.overdue": "which invoices are overdue",
         "app:hubspot.deals": "which deals have gone quiet"}
_LOCK = threading.Lock()


class QuestionRefused(ValueError):
    """Nothing was kept; the message is the owner's sentence."""


class _ReadDown(Exception):
    """The read itself failed (an outage, a timeout): try again, note nothing."""

    def __init__(self, kind: str) -> None:
        super().__init__(kind)
        self.kind = kind


def on(env: Mapping[str, str] | None = None) -> bool:
    env = os.environ if env is None else env
    return str(env.get(FLAG) or "").strip() == "1"


@dataclass(frozen=True)
class Source:
    id: str            # "app:hubspot.deals" or a hub flow name
    name: str          # what the owner sees: "HubSpot", or the flow's plain name
    about: str         # what it covers
    query_hint: str    # what "Look for" means, when the read takes it

    @property
    def needs_query(self) -> bool:
        return bool(self.query_hint)


def _app_reads() -> Any:
    from .app_reads import _reads

    return _reads()


def sources(config: Any, root: Path, env: Mapping[str, str] | None = None) -> list[Source]:
    """The reads a question can be answered from for this business, now."""
    out: list[Source] = []
    cr = _app_reads()
    labels = cr.app_labels()
    for r in cr.connected_reads(root, env):
        out.append(Source(APP_PREFIX + r.id, labels[r.app], r.about,
                          r.query_hint))
    try:
        hub = hub_reads.HubReads(config, env, root=root, check_business=True)
        if hub.enabled():
            for s in hub_reads.sources_from_config(config):
                out.append(Source(s.tool, s.about, s.about,
                                  "the words to look for" if s.input else ""))
    except Exception as exc:  # noqa: BLE001 - one road down never hides the other
        logger.warning("brief questions: hub sources unavailable (%s)", type(exc).__name__)
    return out


# -- the store ------------------------------------------------------------------------------


def _path(root: Path) -> Path:
    return Path(root) / FILE


def load(root: Path) -> list[dict[str, str]]:
    try:
        data = json.loads(_path(root).read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return []
    if not isinstance(data, list):
        return []
    keep = []
    for q in data:
        if (isinstance(q, Mapping) and all(isinstance(q.get(k), str) for k in
                                           ("id", "question", "source", "query"))):
            keep.append({k: str(q.get(k) or "") for k in
                         ("id", "question", "source", "query", "name", "added", "via")})
    return keep[:MAX_QUESTIONS]


def _write(path: Path, value: Any) -> None:
    tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            json.dump(value, fh)
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


def _save(root: Path, questions: list[dict[str, str]]) -> None:
    _write(_path(root), questions)


def _clean(text: Any, limit: int) -> str:
    out = " ".join(str(text or "").replace("<", " ").replace(">", " ").split())
    return out[:limit].strip()


def _same(a: str, b: str) -> bool:
    norm = lambda s: re.sub(r"[^a-z0-9]", "", s.lower())  # noqa: E731
    return norm(a) == norm(b)


# -- checking a question --------------------------------------------------------------------


@dataclass(frozen=True)
class Checked:
    question: str
    source: Source
    query: str
    answer: str         # today's answer sentence; "" when there is nothing today


def _model(env: Mapping[str, str] | None) -> Any:
    from .slack_chat import LiveKitTextModel
    from .voice_config import resolve_llm_model

    return LiveKitTextModel(resolve_llm_model(env))


def _answer(config: Any, root: Path, source: Source, question: str, query: str, *,
            today: date, tz: str, env: Mapping[str, str] | None,
            model_factory: Callable[[], Any]) -> str | None:
    """Today's answer: a checked sentence, "" for nothing, None when the
    sentence can't be trusted. Raises _ReadDown when the read failed."""
    if source.id.startswith(APP_PREFIX):
        cr = _app_reads()
        try:
            _read, data = cr.run(root, source.id[len(APP_PREFIX):], query, today=today, tz=tz,
                                 quiet_after=cr.quiet_after(config), env=env)
        except cr.ReadFailed as exc:
            logger.warning("brief questions: %s failed (%s)", source.id, exc.kind)
            raise _ReadDown(exc.kind) from None
    else:
        try:
            _chosen, data = hub_reads.HubReads(config, env, root=root,
                                               check_business=True).read(source.id, query)
        except (hub_reads.ReadRefused, hub_client.HubError) as exc:
            logger.warning("brief questions: %s failed (%s)", source.id,
                           getattr(exc, "kind", "refused"))
            if isinstance(exc, hub_reads.ReadRefused):
                return None  # the hub refused this read: a request, not an outage
            raise _ReadDown(str(getattr(exc, "kind", "down"))) from None
        if data is None:
            return ""
    asked = hub_reads.ReadSource(tool=source.id, about=source.name, brief=question)
    return hub_brief.summarize(asked, str(data), model_factory())


def check(config: Any, root: Path, question: Any, source_id: Any, query: Any = "", *,
          today: date, tz: str = "UTC", env: Mapping[str, str] | None = None,
          model_factory: Callable[[], Any] | None = None,
          note_request: Callable[[str, str], Any] | None = None) -> Checked:
    """Check a question can be answered, now, before anything is kept.
    Raises QuestionRefused with the owner's sentence; a refusal that is a
    request for something WorkPal can't read yet is noted."""
    asked = _clean(question, MAX_QUESTION)
    if len(re.sub(r"[^A-Za-z0-9]", "", asked)) < 3:
        raise QuestionRefused("What should I check for you each morning?")
    kept = load(root)
    words = _clean(query, MAX_QUERY)
    for q in kept:
        if _same(q["question"], asked) or (q["source"] == str(source_id) and
                                           _same(q["query"], words)):
            raise QuestionRefused(f"That's already in your brief, as '{q['question']}'.")
    if str(source_id) in FIXED:
        raise QuestionRefused(f"That's already in your brief, as "
                              f"'{FIXED[str(source_id)]}'.")
    if len(kept) >= MAX_QUESTIONS:
        said = [f"'{q['question']}'" for q in kept]
        names = ", ".join(said[:-1]) + " and " + said[-1]
        raise QuestionRefused(f"Your brief already has three: {names}. Which one should I "
                              "swap out?")
    found = {s.id: s for s in sources(config, root, env)}.get(str(source_id or ""))

    def refuse(app: str | None) -> QuestionRefused:
        if note_request is not None:
            try:
                note_request(app or ANY_APP, asked)
            except Exception:  # noqa: BLE001 - a note never breaks the answer
                logger.warning("brief questions: request not noted")
        if app:
            return QuestionRefused(f"I can't answer that from {app} yet, so I didn't add it. "
                                   "I've noted that you asked, and we'll let you know when "
                                   "it's ready.")
        return QuestionRefused("None of your connected apps can answer that yet, so I didn't "
                               "add it. I've noted that you asked, and we'll let you know when "
                               "it's ready.")

    if found is None:
        raise refuse(None)
    if found.needs_query and not words:
        raise QuestionRefused(f"What should I look for in {found.name}? ({found.query_hint})")
    try:
        answer = _answer(config, root, found, asked, words if found.needs_query else "",
                         today=today, tz=tz, env=env,
                         model_factory=model_factory or (lambda: _model(env)))
    except _ReadDown as exc:
        if exc.kind == "no_name":
            raise QuestionRefused(f"What should I look for in {found.name}? "
                                  f"({found.query_hint})") from None
        # An outage is not a request: nothing is noted.
        raise QuestionRefused(f"I couldn't reach {found.name} just now, so I didn't add it. "
                              "Try again in a few minutes.") from None
    if answer is None:
        raise refuse(found.name)
    return Checked(asked, found, words if found.needs_query else "", answer)


def add(root: Path, checked: Checked, *, via: str, today: date) -> dict[str, str]:
    """Keep a checked question. Checked again for room and repeats under the lock."""
    with _LOCK:
        kept = load(root)
        if len(kept) >= MAX_QUESTIONS:
            raise QuestionRefused("You have three. Remove one to add another.")
        for q in kept:
            if _same(q["question"], checked.question) or (
                    q["source"] == checked.source.id and _same(q["query"], checked.query)):
                raise QuestionRefused(f"That's already in your brief, as '{q['question']}'.")
        q = {"id": "q-" + uuid.uuid4().hex[:10], "question": checked.question,
             "source": checked.source.id, "query": checked.query, "name": checked.source.name,
             "added": today.isoformat(),
             "via": via if via in ("call", "slack") else "app"}
        _save(root, kept + [q])
    return q


def remove(root: Path, question_id: str) -> dict[str, str] | None:
    with _LOCK:
        kept = load(root)
        gone = [q for q in kept if q["id"] == str(question_id)]
        if not gone:
            return None
        _save(root, [q for q in kept if q["id"] != str(question_id)])
    return gone[0]


# -- on a call or in Slack (WP79c-2) --------------------------------------------------------

_PROMPT = (
    "- Morning brief: the owner can add up to three questions of their own, answered "
    "each morning. When they ask (for example \"add to my brief: who owes me money\"), "
    "pick the source from hub_sources, {filler}call check_brief_question with their "
    "question, the source id and any words to look for, and say what it returns. Call "
    "add_brief_question only after a clear yes to that read-back.{slack} To hear their "
    "questions use brief_questions; to drop one, remove_brief_question with their words.\n"
)


def prompt_line(*, slack: bool = False, env: Mapping[str, str] | None = None) -> str:
    """The instruction bullet, or nothing while the switch or reads are off,
    so the live prompt is unchanged until both are set."""
    if not on(env) or not hub_reads.reads_on(env):
        return ""
    return _PROMPT.format(
        filler="" if slack else "say \"One moment, I'll see if I can answer that.\", then ",
        slack=(" This is not an approval: it only changes WorkPal's own brief settings, "
               "so the owner's typed yes is enough for it.") if slack else "")



def hold(root: Path, checked: Checked, now: float, *, via: str = "call") -> None:
    """Keep a checked question while it is read back; one at a time, and
    only for the channel (call or Slack) it was read back on."""
    _write(Path(root) / PENDING, {
        "question": checked.question, "source": checked.source.id, "name": checked.source.name,
        "query": checked.query, "answer": checked.answer, "at": now, "via": via})


def held_at(root: Path, via: str) -> float | None:
    """When the question waiting on this channel was read back, if one is."""
    try:
        held = json.loads((Path(root) / PENDING).read_text(encoding="utf-8"))
        return float(held["at"]) if held.get("via") == via else None
    except (OSError, ValueError, TypeError, KeyError, AttributeError):
        return None


def take(root: Path, now: float, *, via: str = "call") -> Checked | None:
    """The question last read back on this channel, if it was held in the
    last ten minutes. Taken once, in any process: the file is claimed by an
    atomic rename, so two yeses (a call and Slack) can't both add it."""
    path = Path(root) / PENDING
    claimed = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.{uuid.uuid4().hex}")
    try:
        os.replace(path, claimed)
    except OSError:
        return None
    try:
        held = json.loads(claimed.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        claimed.unlink(missing_ok=True)
        return None
    if isinstance(held, Mapping) and held.get("via") != via and not path.exists():
        # Read back on the other channel: not ours to take; put it back.
        try:
            os.replace(claimed, path)
        except OSError:
            pass
        claimed.unlink(missing_ok=True)
        return None
    claimed.unlink(missing_ok=True)
    if not isinstance(held, Mapping) or held.get("via") != via:
        return None
    try:
        fresh = 0 <= now - float(held.get("at")) <= PENDING_SECONDS
    except (TypeError, ValueError):
        return None
    if not fresh or not all(isinstance(held.get(k), str) for k in
                            ("question", "source", "name", "query", "answer")):
        return None
    return Checked(held["question"], Source(held["source"], held["name"], "", ""),
                   held["query"], held["answer"])


def _join(items: list[str]) -> str:
    return items[0] if len(items) == 1 else ", ".join(items[:-1]) + " or " + items[-1]


def readback_line(checked: Checked) -> str:
    today = f"Today: {checked.answer}" if checked.answer else "Today: nothing to report."
    return (f"Each morning I'll check {checked.source.name} and answer: "
            f"'{checked.question}' {today} Shall I add it?")


_COUNT = {1: "one", 2: "two", 3: "three"}


def list_line(root: Path) -> str:
    kept = load(root)
    if not kept:
        return ("You haven't added any brief questions yet. Just say 'add to my brief' "
                "and the question.")
    said = [f"'{q['question']}' from {q['name'] or 'your app'}" for q in kept]
    joined = said[0] if len(said) == 1 else ", ".join(said[:-1]) + ", and " + said[-1]
    return f"You have {_COUNT.get(len(kept), str(len(kept)))}: {joined}."


def _words(text: str) -> set[str]:
    stop = {"the", "a", "an", "my", "me", "of", "to", "in", "is", "are", "which", "what",
            "who", "how", "one", "question", "about", "brief"}
    return {w for w in re.findall(r"[a-z0-9]+", text.lower()) if w not in stop}


def remove_by_words(root: Path, words: Any) -> tuple[dict[str, str] | None, str]:
    """Remove the one question the owner means. (removed, sentence)."""
    asked = _clean(words, MAX_QUESTION)
    kept = load(root)
    if not kept:
        return None, "You don't have any brief questions to remove."
    exact = [q for q in kept if _same(q["question"], asked)]
    if len(exact) == 1:
        gone = remove(root, exact[0]["id"])
        if gone is not None:
            return gone, f"Removed '{gone['question']}'. It's out of your brief from tomorrow."
        return None, "That one was already removed."
    # Not the exact words: nothing is removed until the owner confirms which.
    want = _words(asked)
    near = [q for q in kept if want and len(want & _words(q["question"])) * 2 >= len(want) + 1]
    options = _join([f"'{q['question']}'" for q in (near or kept)])
    if len(near) == 1:
        return None, f"Remove '{near[0]['question']}'?"
    if not near:
        return None, f"I couldn't find that one. Which one: {options}?"
    return None, f"Which one: {options}?"


def added_line(checked: Checked) -> str:
    today = f"Today's answer: {checked.answer}" if checked.answer else "Today: nothing to report."
    return f"Added. {today} You'll hear it in tomorrow's brief."


# -- the morning brief ----------------------------------------------------------------------


def cant_line(question: str) -> str:
    return f"Couldn't answer '{question}' today. I'll try again tomorrow."


def lines(config: Any, root: str | Path, *, now: datetime, tz: Any,
          env: Mapping[str, str] | None = None,
          model_factory: Callable[[], Any] | None = None,
          budget: float = hub_brief.BUDGET,
          clock: Callable[[], float] = time.time) -> tuple[list[str], list[str]]:
    """(spoken, full) brief lines for the owner's own questions."""
    if not on(env):
        return [], []
    root = Path(root)
    kept = load(root)
    if not kept:
        return [], []
    config = hub_reads.workspace_config(hub_brief._Bridge(config, root))
    asked = "|".join(f"{q['source']}:{q['question']}:{q['query']}" for q in kept)
    day = (now.astimezone(tz).date().isoformat() + "#"
           + hashlib.sha256(asked.encode()).hexdigest()[:12])
    with hub_brief._LOCK:
        cached = hub_brief._read_cache(root, day, clock(), CACHE)
    if cached is not None:
        return cached["spoken"], cached["full"]
    found = {s.id: s for s in sources(config, root, env)}
    factory = model_factory or (lambda: _model(env))
    tz_name = getattr(tz, "key", None) or "UTC"
    results: dict[int, tuple[str | None, str, bool]] = {}

    def one(i: int, q: Mapping[str, str]) -> None:
        try:
            source = found.get(q["source"])
            if source is None:
                results[i] = (None, cant_line(q["question"]), False)
                return
            try:
                answer = _answer(config, root, source, q["question"], q["query"],
                                 today=now.astimezone(tz).date(), tz=tz_name, env=env,
                                 model_factory=factory)
            except _ReadDown:
                answer = None
            if answer is None:
                results[i] = (None, cant_line(q["question"]), False)
            elif answer == "":
                results[i] = (None, f"{q['question']}: nothing today.", True)
            else:
                line = f"From {source.name}: {answer}"
                results[i] = (line, line, True)
        except Exception as exc:  # noqa: BLE001 - one question never breaks the brief
            logger.warning("brief questions: one failed (%s)", type(exc).__name__)
            results[i] = (None, cant_line(q["question"]), False)

    threads = [threading.Thread(target=one, args=(i, q), name="brief-question", daemon=True)
               for i, q in enumerate(kept)]
    deadline = time.monotonic() + budget
    for t in threads:
        t.start()
    for t in threads:
        t.join(max(0.0, deadline - time.monotonic()))
    spoken: list[str] = []
    full: list[str] = []
    complete = True
    for i, q in enumerate(kept):
        said, shown, keep = results.get(i, (None, cant_line(q["question"]), False))
        complete = complete and keep and i in results
        if said:
            spoken.append(said)
        full.append(shown)
    logger.info("brief questions: %s line(s) from %s question(s)", len(spoken), len(kept))
    if complete:
        with hub_brief._LOCK:
            hub_brief._write_cache(root, day, clock(), spoken, full, CACHE)
    return spoken, full
