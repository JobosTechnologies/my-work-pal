#!/usr/bin/env python3
"""WP30: the worker's internal workspace API — the app's road to the queue.

The web service (the app) keeps its own accounts store, but the real
Review Queue lives here, in the worker's workspace ``state.db``, and
the latest scan lives in that workspace's ``.runs`` folders. The web
service cannot read this worker's volume, so the worker serves its
own workspace over a small internal HTTP API, reached server-to-server
over Railway's private network and gated by a shared secret
(``MWP_WORKSPACE_API_TOKEN``). The API exists only when that token is
set AND a real workspace is configured (``MWP_WORKSPACE_DIR``); in
sample mode, or with no token, nothing listens.

Endpoints (all require ``Authorization: Bearer <token>``):

* ``GET /internal/queue`` — the workspace's waiting Review Queue
  items, with the fields the app renders (summary, what, why, risk,
  and the read-back fields: to, subject, body), plus queue counts.
* ``GET /internal/meetings`` — WP71: the app's "From your meetings"
  card: recent meeting notes (title, start, summary, decisions,
  follow-ups, how many wait for approval). Never the transcript.
* ``POST /internal/meetings/ask`` — WP71b: ``{question}`` answered
  from the meeting notes, with the meetings it came from.
* ``GET /internal/scan`` — the latest daily run's record from the
  workspace's ``.runs`` (run id, date, outcome, start/finish), or
  ``{"scan": null}`` when no daily run is recorded. The scan counts
  the daily loop computes (scanned, findings, urgent) are logged at
  run time and are not persisted in the run record, so the API does
  not invent them. WP38 adds a sibling ``brief`` field: the template's
  8 daily section lines (health, today, needs_review, pipeline,
  money, notes, backup, one_thing) built live from the workspace's
  own records by ``core_five.build_section_lines`` — the same lines,
  in the same order, the morning call speaks — or null when they
  cannot be built. The ``scan`` field's shape is unchanged. WP53
  adds ``connections``: the last daily run's failed mail/calendar
  reads as ``{"checked_at", "problems": {"email"|"calendar":
  "reconnect"|"retry"}}``, or null before any run has read them.
  WP57b adds ``owner_brief``: the last morning brief as the app card
  shows it (``is_today``, ``label``, ``sentences``, ``next_brief``),
  or null before the first brief. It carries the owner's own names,
  topics and amounts, so it is only ever served to the mapped owner.
* ``POST /internal/queue/<id>/approve`` — approve one item through
  the SAME door a call uses: the bridge's :class:`ApprovalGateway`
  signs a clear yes, then the bridge executes through the
  foundation's guarded path. The phone rules are not weakened for
  this channel; the two gates the call enforces become 409s here:

  - the read-back: on a call, a yes counts only after the item has
    been read back in full. Here the read-back fields ride in the
    queue payload, the app shows them in its confirmation view, and
    the approve request must carry ``{"readback_confirmed": true}``
    to say that presentation happened. Without it: 409
    ``readback_required``, row unchanged.
  - the PIN: a critical item (foundation risk ``high``) needs the
    owner's PIN whenever one is configured — since WP44 that is the
    effective hash (``MWP_OWNER_PIN_HASH``, else the workspace's
    provisioned ``owner.pin_hash``). WP30 collected no PIN here, so
    a critical item with a PIN configured was 409 ``pin_required``;
    WP44 keeps that answer for a request without a PIN, and judges a
    request carrying one against the same hash: a wrong PIN is 409
    ``pin_incorrect`` and the item stays queued. Since WP51 the two
    doors judge alike. The app PIN goes through the workspace's own
    PinGate (``bridge.make_pin_gate``), so a wrong PIN here burns the
    same per-item attempts and the same account-wide limit as the
    keypad; a held item or a running account lock is 409
    ``pin_locked`` with ``scope`` ``item`` or ``account``, and
    ``pin_incorrect`` carries ``attempts_left``. With no PIN
    configured the app refuses too — 409 ``pin_not_set`` — instead
    of approving on the read-back attestation alone (WP40's fallback
    door): a signed-in session is one factor, and a send that leaves
    the business needs the second.

* ``POST /internal/queue/<id>/revise`` (WP79b-3b) — ``{"fields": {...}}``:
  change a waiting connected-app item before the yes. The new item is
  planned in code (same reads and checks), the old one is cancelled only
  while still waiting, and the new one is queued for its own read-back
  and yes. 200 ``{new_id}``; 409 ``not_changed`` (with the owner's
  sentence; the old item is untouched), ``not_waiting`` (approved or
  settled meanwhile; nothing changed) or ``not_requeued``. Nothing runs.
* ``POST /internal/queue/<id>/reject`` — settle a waiting item as
  rejected: the bridge's cancel, the foundation's own dismissal
  path, recorded with the reason "rejected by owner in the app".
  (A spoken "no" on a call only defers an item; the app's Reject is
  a deliberate dismissal, so it settles the row.)
* ``POST /internal/provision`` (WP44) — register a business from
  its finished wizard record and create its workspace from the
  templates (workspace_provision.py). Idempotent: a re-provision
  updates the wizard-owned fields and never wipes state, queue, or
  an existing token.
* ``POST /internal/google-token`` (WP44) — write a consented Google
  token record into its workspace's ``google-token.json`` (0600,
  atomic). The answer names the granted scopes only; token values
  never appear in a response or a log.
* ``GET /internal/settings`` (WP31) — the worker's currently
  resolved settings: the call rules (WP27's resolution over the
  workspace config), the assistant's name and the voice choice
  (voice_config's WP31 resolution, environment first). This is the
  truth the app's Settings open on. WP47 adds ``email_connected``:
  whether the served workspace has a usable email connection
  (voice_config.resolve_email_connected — a Google token record
  granting a gmail scope, or a configured M365 refresh token).
  The WP46 finish-setup checklist's "Connect your email" row
  reads exactly this key from the settings payload. WP49 adds
  ``daily_jobs``: the four everyday-jobs switches (voice_config's
  DailyJobs resolution over the config's ``daily_jobs`` section,
  every switch defaulting to on), which the app's Everyday jobs
  page reads and the daily loop honours.
* ``POST /internal/slack/event`` (WP70a) — one Slack event, checked
  and forwarded by the web service. Off (404) unless
  MWP_SLACK_EVENTS=1; answered at once, the reply runs in the
  background (slack_events.py).
* ``POST /internal/support/reconnect`` (WP81) — ``{"what":
  "email"|"calendar"}``: the owner asked support to reconnect a
  Google connection the WP53 health record says needs it. Recorded
  as a reconnect card in the workspace (connect_cards); refused
  (409) when the record does not back the ask.
* ``POST /internal/jobs`` (WP47) — start a starter job: the body
  carries ``{"kind": ...}``, one of jobs.JOB_KINDS. The job is
  recorded pending in the workspace's jobs store and the daily
  loop runs it on its next tick. A start while the same kind is
  pending or running returns the existing job (``created``
  false), never a second run. An unknown kind is a 400.
* ``GET /internal/jobs`` (WP47) — the most recent starter jobs
  with kind, status, created/started/finished times and, once
  settled, the result summary (and detail) the app shows.
* ``GET /internal/brief-questions`` (WP79c) — the owner's own
  morning-brief questions and the reads they can be answered from.
  ``POST`` with ``{"action": "add", "question", "source", "query"}``
  checks the question now (the read runs, the answer is checked) and
  keeps it, or says why not; ``{"action": "remove", "id"}`` drops one.
  Off (404) unless MWP_BRIEF_QUESTIONS=1 (brief_questions.py).
* ``GET /internal/usage`` (WP48) — the usage summary
  (``mwp_voice/usage.py``): counts of the work the workspace's
  own records show, for the current calendar month, the last
  30 days, and each of the last 7 days — daily runs (scans),
  call outcomes from the call log, settled starter jobs by
  kind, approvals executed and turned down from the
  ``pending_actions`` table, and the spend ledger's recorded
  paid data calls with their recorded cost per currency. No
  call minutes: no record carries a call duration, so none is
  reported. Every source read is contained; a damaged store
  contributes zeros for its categories, never an error.
* ``POST /internal/settings`` (WP31) — the app Settings' write road
  into the same config the worker reads. The body may carry the six
  call-rule fields plus ``assistant_name`` and ``voice``, and the
  call-opening preference ``opening_style`` (``check_in`` or
  ``business``, in the ``assistant`` section like the other two). Every
  given field is validated first (the call rules with
  voice_config.call_rules_errors, the same parsers resolution
  uses): one bad field refuses the whole update with a 400 naming
  it, and the config file stays byte-identical. A good update is
  written to the workspace ``company.yaml`` atomically (the
  ``call_rules`` and ``assistant`` sections; every other line,
  comment and unknown field preserved) and mirrored into the
  bridge's live config, so the scheduler driver's next planning
  cycle and the next call see it without a worker restart. WP49
  adds a third body member: ``daily_jobs``, an object carrying
  any of the four everyday-jobs switches with boolean values,
  validated by voice_config.daily_jobs_errors in the same
  all-or-nothing way (an unknown key or a non-boolean value
  refuses the whole update), written to the ``daily_jobs``
  section and mirrored the same way. The daily loop resolves the
  switches from the file on every tick, so a write here gates
  the standing work from the next tick on.
* ``POST /internal/pin`` (WP45) — the app Settings' Call PIN write
  road. The body carries ``{"pin_hash": ...}``: a hash, never a
  PIN (the web tier hashes with the wizard's scheme; plaintext
  never reaches this API). A value that is not a pin_gate-format
  hash is a 400 and nothing is written. A good hash lands in
  company.yaml's ``owner.pin_hash`` atomically (the settings
  writer's third section; every other line preserved), is mirrored
  into the bridge's live config, and the service re-resolves the
  effective hash (voice_config.resolve_effective_pin_hash), so
  both approval doors — this API's approve and the phone gate,
  which resolves from the same live config per call — judge
  against the new PIN at once. The answer is
  ``{"pin_configured": true}``; the hash is never echoed. Since
  WP51, changing a PIN that is already set needs
  ``"current_pin"`` too, judged by the workspace's PinGate
  (``check_for_change``): failures count against the account-wide
  lock, so this road is not a free PIN oracle. Missing is 409
  ``current_pin_required``, wrong is 409 ``current_pin_incorrect``,
  a running lock is 409 ``pin_locked``. A first-time set needs no
  current PIN. The
  settings GET reports ``pin_configured`` from the same live
  resolution.

Failure containment is the house rule: the server runs on its own
daemon thread, every handler error becomes a JSON 500 rather than a
dropped connection, a bind failure logs and disables the API, and
nothing here can raise into the worker or a live call. Mutations are
serialised through one lock, so an app approval never interleaves
with another app approval halfway through the gateway.
"""
from __future__ import annotations

import hmac
import json
import logging
import os
import re
import socket
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Mapping
from urllib.parse import unquote, urlparse

from .app_voice import (
    AGENT_NAME,
    VoiceNotConfigured,
    close_room,
    mint_app_session,
    workspace_id,
)
from .daily_loop import DAILY_COMMAND
from .foundation_bridge import ApprovalRefused, VoiceBridge
from .jobs import JOB_KINDS, JobsStore
from .pin_gate import is_critical_risk
from . import call_unlock
from .voice_config import (
    OPENING_STYLES,
    call_rules_errors,
    daily_jobs_errors,
    resolve_assistant_name,
    resolve_business_registry,
    resolve_call_rules,
    resolve_daily_jobs,
    resolve_effective_pin_hash,
    resolve_email_connected,
    resolve_email_read_missing,
    resolve_opening_style,
    resolve_voice_choice,
    resolve_voice_note,
    resolve_workspace_api_settings,
    voice_menu,
    voice_pinned,
    voice_to_store,
    resolve_workspace_dir,
)
from .workspace_provision import WorkspaceProvisioner

logger = logging.getLogger("mwp_voice.workspace_api")

_MAX_BODY_BYTES = 64 * 1024
_APPROVER = "owner via app"
_REJECT_REASON = "rejected by owner in the app"
_ACTION_ROUTE = re.compile(
    r"^/internal/queue/([^/]+)/(approve|reject|revise|options|save_email)$")

# The stored-PIN shape (WP45): the only value POST /internal/pin
# accepts. pin_gate.hash_pin produces it and pin_gate.verify_pin_hash
# parses it — the scheme, a positive iteration count, a 16-byte salt
# and a 32-byte digest, both hex. This check is the same parse,
# strict, so a plaintext PIN (or anything else) is refused before
# anything is written.
_PIN_HASH_RE = re.compile(
    r"^pbkdf2_sha256\$[1-9][0-9]*\$[0-9a-fA-F]{32}\$[0-9a-fA-F]{64}$"
)


def is_pin_hash(value: Any) -> bool:
    """True when ``value`` is a stored PIN hash in pin_gate's format."""
    return isinstance(value, str) and _PIN_HASH_RE.match(value) is not None

# The settings vocabulary (WP31): the call-rule fields, in
# company.yaml's ``call_rules`` section shape — the same keys the
# POST body carries and the GET answer reports. WP39 adds the call
# brain's three fields (min gap between attention calls, the batch
# and urgent thresholds); WP40 adds the PIN gate's three (the
# account failure limit, its window and the lockout cooldown) —
# the mapping is mechanical: the same resolve_call_rules
# validation, the same normalized shapes.
_RULE_KEYS = (
    "morning_time",
    "quiet_start",
    "quiet_end",
    "urgent_limit",
    "followup_gap_hours",
    "followup_cap",
    "min_gap_minutes",
    "batch_threshold",
    "urgent_threshold",
    "pin_failure_limit",
    "pin_failure_window_minutes",
    "pin_lockout_minutes",
)


def _normalized_rule_values(updates: Mapping[str, Any]) -> dict[str, Any]:
    """Validated rule updates in their canonical section shape.

    Times become "HH:MM" strings, counts ints, the follow-up gap a
    number of hours (an int when whole), the brain's min gap a
    number of minutes (an int when whole), the thresholds ints —
    the shapes resolve_call_rules reads and the file keeps. Callers
    validate first (call_rules_errors), so every parse here
    succeeds.
    """
    rules = resolve_call_rules(updates)
    by_key = {
        "morning_time": rules.morning_call_time.strftime("%H:%M"),
        "quiet_start": rules.quiet_start.strftime("%H:%M"),
        "quiet_end": rules.quiet_end.strftime("%H:%M"),
        "urgent_limit": rules.urgent_daily_limit,
        "followup_cap": rules.followup_daily_cap,
        "batch_threshold": rules.batch_threshold,
        "urgent_threshold": rules.urgent_threshold,
        "pin_failure_limit": rules.pin_failure_limit,
    }
    gap_hours = rules.followup_gap.total_seconds() / 3600
    by_key["followup_gap_hours"] = (
        int(gap_hours) if float(gap_hours).is_integer() else gap_hours
    )
    gap_minutes = rules.min_call_gap.total_seconds() / 60
    by_key["min_gap_minutes"] = (
        int(gap_minutes) if float(gap_minutes).is_integer() else gap_minutes
    )
    window_minutes = rules.pin_failure_window.total_seconds() / 60
    by_key["pin_failure_window_minutes"] = (
        int(window_minutes) if float(window_minutes).is_integer() else window_minutes
    )
    lockout_minutes = rules.pin_lockout_cooldown.total_seconds() / 60
    by_key["pin_lockout_minutes"] = (
        int(lockout_minutes)
        if float(lockout_minutes).is_integer()
        else lockout_minutes
    )
    return {key: by_key[key] for key in updates if key in by_key}


# -- the latest scan ------------------------------------------------------------


def latest_daily_run(root: str | Path) -> dict[str, Any] | None:
    """The workspace's latest recorded daily run, or None.

    Reads only the engine's own run records under ``.runs``: a folder
    whose ``summary.json`` names the daily command. The newest wins
    (by the summary's ``started_at``, falling back to the run id,
    whose UTC timestamp prefix sorts chronologically). Anything
    unreadable is skipped, never an error — the same tolerance the
    daily loop's due-ness check applies.
    """
    runs_dir = Path(root) / ".runs"
    if not runs_dir.is_dir():
        return None
    try:
        entries = list(runs_dir.iterdir())
    except OSError:
        return None
    best: dict[str, Any] | None = None
    best_key = ""
    for entry in entries:
        if not entry.is_dir():
            continue
        try:
            summary = json.loads((entry / "summary.json").read_text())
        except Exception:
            continue  # an interrupted or unreadable run is not a record
        if not isinstance(summary, Mapping):
            continue
        command = str(summary.get("command") or "")
        if not command.startswith(DAILY_COMMAND):
            continue
        run_id = str(summary.get("run_id") or entry.name)
        started_at = summary.get("started_at")
        finished_at = summary.get("finished_at")
        date = _run_date(run_id, started_at)
        record = {
            "run_id": run_id,
            "date": date,
            "outcome": summary.get("outcome"),
            "started_at": started_at,
            "finished_at": finished_at,
        }
        key = str(started_at or run_id)
        if best is None or key > best_key:
            best, best_key = record, key
    return best


def _run_date(run_id: str, started_at: Any) -> str | None:
    """The run's calendar date (UTC), from its start time or its id."""
    if isinstance(started_at, str) and len(started_at) >= 10:
        return started_at[:10]
    if len(run_id) >= 8 and run_id[:8].isdigit():
        return f"{run_id[:4]}-{run_id[4:6]}-{run_id[6:8]}"
    return None


# -- writing settings back into company.yaml (WP31) ------------------------------
# The settings write is line-based, for the same reason the web
# service's company.yaml sync (WP29) is: the file is the owner's,
# full of comments and sections this API does not own, so only the
# lines under ``call_rules`` and ``assistant`` may change and
# everything else is preserved byte for byte. WP45 adds a third:
# the ``pin_hash`` line under ``owner``, written by the PIN route
# alone. WP49 adds a fourth the settings route owns: the
# ``daily_jobs`` section. A section that does not exist yet is
# appended whole; the template's commented-out call_rules example
# is comments, not a section, and is left alone.

_TOP_LEVEL_KEY = re.compile(r"^([A-Za-z_][\w-]*):")
_SECTION_KEY = re.compile(r"^(\s+)([A-Za-z_][\w-]*)\s*:")


def _section_span(lines: list[str], name: str) -> tuple[int, int] | None:
    """(header, end) line indexes of a top-level section, or None.

    The body is ``lines[header + 1:end]``; end is the next top-level
    key line or the end of the file. Comment lines never open a
    section.
    """
    start: int | None = None
    for i, line in enumerate(lines):
        if line.startswith("#"):
            continue
        match = _TOP_LEVEL_KEY.match(line)
        if match is None:
            continue
        if start is not None:
            return start, i
        if match.group(1) == name:
            start = i
    return (start, len(lines)) if start is not None else None


def _yaml_scalar(value: Any) -> str:
    """A settings value as a YAML scalar (strings quoted, as the template's are)."""
    return json.dumps(value, ensure_ascii=False)


def _set_section_keys(
    lines: list[str], name: str, values: Mapping[str, Any]
) -> list[str]:
    """``lines`` with each of ``values`` set under the section ``name``.

    Existing key lines are rewritten in place with their indent
    kept; missing keys join the end of the section's own key lines;
    a missing section is appended at the end of the file.
    """
    span = _section_span(lines, name)
    if span is None:
        out = list(lines)
        if out and out[-1] != "":
            out.append("")
        out.append(f"{name}:")
        out.extend(f"  {key}: {_yaml_scalar(value)}" for key, value in values.items())
        return out
    start, end = span
    out = list(lines)
    remaining = dict(values)
    last_key_line = start
    for i in range(start + 1, end):
        match = _SECTION_KEY.match(out[i])
        if match is None:
            continue
        last_key_line = i
        key = match.group(2)
        if key in remaining:
            out[i] = f"{match.group(1)}{key}: {_yaml_scalar(remaining.pop(key))}"
    if remaining:
        additions = [
            f"  {key}: {_yaml_scalar(value)}" for key, value in remaining.items()
        ]
        out[last_key_line + 1 : last_key_line + 1] = additions
    return out


def apply_settings_to_company_yaml(
    text: str,
    *,
    call_rules: Mapping[str, Any] | None = None,
    assistant: Mapping[str, Any] | None = None,
    owner: Mapping[str, Any] | None = None,
    daily_jobs: Mapping[str, Any] | None = None,
) -> str:
    """The company.yaml text with the settings sections applied."""
    lines = text.split("\n")
    if call_rules:
        lines = _set_section_keys(lines, "call_rules", call_rules)
    if assistant:
        lines = _set_section_keys(lines, "assistant", assistant)
    if owner:
        lines = _set_section_keys(lines, "owner", owner)
    if daily_jobs:
        lines = _set_section_keys(lines, "daily_jobs", daily_jobs)
    result = "\n".join(lines)
    return result if result.endswith("\n") else result + "\n"


# -- the service ------------------------------------------------------------------


class WorkspaceApiService:
    """The API's logic, transport-free: (status, JSON payload) out.

    Stands over one bridge — in production the worker's one cached
    real-workspace bridge, shared with the calls, so the app and the
    phone always see the same ``state.db`` rows.
    """

    def __init__(
        self,
        bridge: VoiceBridge,
        *,
        pin_configured: bool | None = None,
        pin_hash: str | None = None,
        provisioner: WorkspaceProvisioner | None = None,
        approver: str = _APPROVER,
        env: Mapping[str, str] | None = None,
    ) -> None:
        self._bridge = bridge
        # WP44: the PIN this door judges against, resolved by the
        # builder (env hash first, then the workspace's provisioned
        # hash — voice_config.resolve_effective_pin_hash). Callers
        # that pass only the WP30-era flag keep its exact meaning: a
        # configured PIN they cannot hand us the hash for still
        # refuses with pin_required, it just cannot be satisfied
        # from the app.
        self._pin_hash = pin_hash
        self._pin_configured = (
            pin_configured
            if pin_configured is not None
            else pin_hash is not None
        )
        self._provisioner = provisioner
        self._approver = approver
        # The worker's environment, for the resolutions where the
        # deployment's variables outrank the workspace config (the
        # assistant's name and voice, WP31). None means os.environ.
        self._env = env
        self._mutation_lock = threading.Lock()
        # WP61: the one live app voice room this worker handed out;
        # a new session closes it, so one owner never runs two
        # agents at once.
        self._voice_lock = threading.Lock()
        self._voice_room: str | None = None
        self._mint = mint_app_session
        self._close_room = close_room
        # WP70a: built on the first Slack event (slack_events.py).
        self._slack: Any = None
        self._slack_lock = threading.Lock()

    @property
    def root(self) -> Path:
        """The workspace this service serves (WP82a-2)."""
        return Path(self._bridge.root)

    # -- in-app voice (WP61) -------------------------------------------

    def _voice_env(self) -> Mapping[str, str]:
        return os.environ if self._env is None else self._env

    def _own_root(self) -> Any:
        """This service's workspace: its bridge's, else (a bridge without a
        root) the env's. WP82a-2: a non-served business's service has no
        MWP_WORKSPACE_DIR, so its own bridge always decides."""
        return getattr(self._bridge, "root", None) or resolve_workspace_dir(self._voice_env())

    def _app_business_id(self, requested: Any) -> str | None:
        """The business id to stamp on the app dispatch, if any.

        Only a registry deployment routes calls by business id. There
        the id is accepted only when its registered workspace is the
        one this API serves; anything else is ignored, and the call
        is routed as this worker's own business.
        """
        env = self._voice_env()
        registry_path = resolve_business_registry(env)
        if not registry_path or not isinstance(requested, str) or not requested:
            return None
        try:
            from .business_registry import FileBusinessRegistry

            record = FileBusinessRegistry(registry_path).by_id(requested)
            # WP82a-2: this service's own workspace, never the env's
            # (a non-served business's service has no MWP_WORKSPACE_DIR).
            served = self._own_root()
            if record is None or not served:
                return None
            if Path(record.workspace_root).resolve() != Path(served).resolve():
                return None
            return record.business_id
        except Exception:  # noqa: BLE001 - an unreadable registry stamps nothing
            logger.warning("app session: registry check failed", exc_info=True)
            return None

    def voice_session(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """A fresh in-app call room for the owner, with the agent in it.

        The answer carries the room's join token: the web service
        hands it to the signed-in owner's browser and nobody logs it.
        A missing LiveKit setup is a 503 ``voice_not_configured``.
        """
        env = self._voice_env()
        business_id = self._app_business_id(body.get("business_id"))
        # The call is stamped with this workspace's own id; the worker
        # that answers accepts it only for the same workspace. WP82a-2:
        # this service's workspace, so business B's session is never
        # stamped with the pilot's.
        workspace = workspace_id(self._own_root())
        with self._voice_lock:
            try:
                session = self._mint(
                    env,
                    agent_name=AGENT_NAME,
                    workspace=workspace or "",
                    business_id=business_id,
                )
            except VoiceNotConfigured:
                return 503, {"error": "voice_not_configured"}
            previous, self._voice_room = self._voice_room, session["room"]
        if previous and previous != session["room"]:
            self._close_room(env, previous)
        logger.info("app session: room %s issued", session["room"])
        return 200, {
            "url": session["url"],
            "token": session["token"],
            "room": session["room"],
            "expires_in": session["expires_in"],
        }

    # -- reads ---------------------------------------------------------

    def meetings(self) -> tuple[int, dict[str, Any]]:
        """WP71: the app's meetings card. Off: {"enabled": false} and nothing else."""
        from providers.meeting_bot import (
            load_join_choices, load_meeting_scope, meeting_notes_enabled)

        from .meeting_followup import app_cards

        env = self._voice_env()
        if not meeting_notes_enabled(env):
            return 200, {"enabled": False, "meetings": [], "upcoming": []}
        root = self._bridge.root
        try:
            cards = app_cards(root)
        except Exception as exc:  # noqa: BLE001 - an empty card, never a crash
            logger.warning("meetings card failed (%s)", type(exc).__name__)
            cards = []
        upcoming: list[dict[str, Any]] = []
        try:
            choices = load_join_choices(root, env=env)
            for m in self._bridge.upcoming_meetings()[:8]:
                bot = m.get("bot") or {}
                upcoming.append({
                    "id": str(m.get("id") or ""),
                    "title": str(m.get("title") or "Meeting"),
                    "start": str(m.get("start") or ""),
                    "platform": str(m.get("platform") or ""),
                    "will_join": bool(bot.get("will_join")),
                    "reason": str(bot.get("reason") or ""),
                    "choice": choices.get(str(m.get("id") or ""), ""),
                })
        except Exception as exc:  # noqa: BLE001
            logger.warning("upcoming meetings failed (%s)", type(exc).__name__)
        return 200, {"enabled": True, "scope": load_meeting_scope(root, env=env),
                     "meetings": cards, "upcoming": upcoming}

    def meeting_choice(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP71: the owner's word from the app: one meeting, or the scope."""
        from providers.meeting_bot import SCOPES, meeting_notes_enabled, set_meeting_scope

        if not meeting_notes_enabled(self._voice_env()):
            return 409, {"error": "meeting_notes_off"}
        if "scope" in body:
            scope = body.get("scope")
            if scope not in SCOPES:
                return 400, {"error": "invalid_scope"}
            with self._mutation_lock:
                set_meeting_scope(self._bridge.root, str(scope))
            return self.meetings()
        choice = body.get("choice")
        meeting_id = str(body.get("meeting_id") or "")
        if choice not in ("join", "skip") or not meeting_id:
            return 400, {"error": "invalid_choice"}
        meeting = next((m for m in self._bridge.upcoming_meetings()
                        if str(m.get("id")) == meeting_id), None)
        if meeting is None:
            return 404, {"error": "meeting_not_found"}
        if choice == "skip" and self._bridge.bot_in_meeting(meeting_id):
            return 409, {"error": "bot_already_in",
                         "message": "WorkPal Notes is already in this meeting. To stop it "
                                    "now, remove WorkPal Notes from the call."}
        if choice == "join" and not str(meeting.get("join_url") or "").strip():
            return 400, {"error": "no_join_link"}
        self._bridge.choose_meeting_notes(meeting_id, str(choice),
                                          str(meeting.get("title") or ""))
        return self.meetings()

    def meeting_note(self, key: str) -> tuple[int, dict[str, Any]]:
        """WP71: one full note, by its recent.json key; never a path from outside."""
        import meeting_notes
        from providers.meeting_bot import meeting_notes_enabled

        if not meeting_notes_enabled(self._voice_env()):
            return 404, {"error": "not_found"}
        meetings_dir = Path(self._bridge.root) / "meetings"
        record = next((r for r in meeting_notes.read_recent(meetings_dir)
                       if str(r.get("key")) == key), None)
        name = Path(str((record or {}).get("note") or "")).name
        if not record or not name.endswith(".md"):
            return 404, {"error": "not_found"}
        notes_dir = (meetings_dir / "notes").resolve()
        path = (notes_dir / name).resolve()
        if path.parent != notes_dir:
            return 404, {"error": "not_found"}
        try:
            text = path.read_text(encoding="utf-8")
        except OSError:
            return 404, {"error": "not_found"}
        if text.startswith("---"):
            end = text.find("\n---", 3)
            text = text[end + 4:].lstrip() if end != -1 else text
        return 200, {"title": str(record.get("title") or "Meeting"), "text": text[:200_000]}

    def meeting_ask(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP71b: a question about past meetings, answered from the notes."""
        from providers.meeting_bot import meeting_notes_enabled

        from . import meeting_memory

        env = self._voice_env()
        if not meeting_notes_enabled(env):
            return 409, {"error": "meeting_notes_off"}
        question = body.get("question")
        if not isinstance(question, str) or not question.strip():
            return 400, {"error": "question_needed"}
        model = self._ask_model() if hasattr(self, "_ask_model") else None
        if model is None:
            from .slack_chat import LiveKitTextModel
            from .voice_config import resolve_llm_model

            model = LiveKitTextModel(resolve_llm_model(env))
        zone = getattr(self._bridge, "owner_timezone", None)
        tz = zone() if callable(zone) else None
        return 200, meeting_memory.answer(self._bridge.root, question, model, tz)

    def meeting_chat(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP71: a chat line from a notes bot; only the stop command acts."""
        from providers.meeting_bot import get_meeting_bot_provider, meeting_notes_enabled

        from .meeting_consent import handle_chat

        if not meeting_notes_enabled(self._voice_env()):
            return 200, {"stopped": False}

        return handle_chat(
            self._bridge.root, body,
            lambda: get_meeting_bot_provider(self._bridge.config, env=self._voice_env()))

    def queue(self) -> tuple[int, dict[str, Any]]:
        items = [
            {
                "id": item.action_id,
                "summary": item.summary,
                "what": item.what,
                "why": item.why,
                "risk_level": item.risk_level,
                "risk_text": item.risk_text,
                "reversal": item.reversal,
                "to": item.to,
                "subject": item.subject,
                "body": item.body,
                "state": "requested",
                # WP60: "email" or "calendar"; a calendar item also
                # carries when / guests / location / video / problem.
                "kind": getattr(item, "kind", "email") or "email",
                **(getattr(item, "calendar", None) or {}),
                # WP72: a sheet row or a new doc ("kind", the file's
                # title, and for a sheet the row's values).
                **(getattr(item, "card", None) or {}),
            }
            for item in self._bridge.queue_items()
        ]
        summary = self._bridge.queue_summary()
        by_state = summary.get("by_state") or {}
        # WP64: cards the call put in the app (contained: never blocks
        # the queue).
        try:
            from .connect_cards import recent_notices

            notices = recent_notices(self._bridge.root)
        except Exception:  # noqa: BLE001
            notices = []
        return 200, {
            "notices": notices,
            "items": items,
            "counts": {
                "waiting": by_state.get("requested", 0),
                "total": summary.get("total", len(items)),
                "by_state": by_state,
            },
        }

    def scan(self) -> tuple[int, dict[str, Any]]:
        return 200, {
            "scan": latest_daily_run(self._bridge.root),
            "brief": self._brief_lines(),
            "connections": self._connection_health(),
            "owner_brief": self._owner_brief_view(),
        }

    def support_reconnect(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP81: the owner asked support to reconnect Google.

        Recorded as a reconnect card in the workspace (connect_cards),
        where the operator works from, beside the WP53 health record
        that already names the break. Only a connection the health
        record currently says needs reconnecting can be recorded:
        this road writes nothing the record does not back, and it
        never touches the token itself — support re-imports it.
        """
        what = body.get("what")
        if what not in ("email", "calendar"):
            return 400, {"error": "what_needed"}
        from . import connect_cards, core_five

        health = core_five.read_connection_health(self._bridge.root)
        problems = health.get("problems") if isinstance(health, Mapping) else None
        # WP84e: a grant that never allowed the read is backed too: by
        # the health record, or (email) by the token's own scopes.
        backed = isinstance(problems, Mapping) and problems.get(what) in (
            core_five.RECONNECT, core_five.NO_ACCESS
        )
        if not backed and what == "email":
            config = self._bridge.config if hasattr(self._bridge, "config") else None
            backed = resolve_email_read_missing(
                config if isinstance(config, Mapping) else None,
                self._bridge.root, self._env,
            )
        if not backed:
            return 409, {"error": "not_recorded"}
        told = what in core_five.recorded_support_alerts(self._bridge.root)
        notice = connect_cards.add_notice(
            self._bridge.root, "reconnect", what=what, support_told=told
        )
        if notice is None:
            return 502, {"error": "not_recorded"}
        return 200, {"recorded": what, "support_told": told}

    def _owner_brief_view(self) -> dict[str, Any] | None:
        """WP57b: the last owner brief as the app card shows it, or None.

        Read from the file the call wrote; never a provider call on an
        API read. Contained like the brief lines.
        """
        try:
            from . import owner_brief

            if not owner_brief.enabled():
                # Switched off: no card, and no promise of a next brief.
                return None
            record = owner_brief.read_today(self._bridge.root)
            morning = self._resolved_settings().get("morning_time")
            view = owner_brief.app_view(record, morning_time=morning)
            offer = (view or {}).get("notes_offer")
            if offer:
                # WP71: once the owner has decided, the buttons go.
                from providers.meeting_bot import load_join_choices

                if offer["meeting_id"] in load_join_choices(self._bridge.root, env=self._voice_env()):
                    view["notes_offer"] = None
            return view
        except Exception as exc:
            logger.warning("workspace api: owner brief view failed (%s)", type(exc).__name__)
            return None

    def _connection_health(self) -> dict[str, Any] | None:
        """WP53: the last run's mail/calendar read statuses, or None.

        Statuses only ("reconnect" / "retry" per failed source), never
        the provider's error text. Contained like the brief lines.
        """
        try:
            from . import core_five

            return core_five.read_connection_health(self._bridge.root)
        except Exception:
            logger.exception("workspace api: connection health failed to read")
            return None

    def _brief_lines(self) -> dict[str, Any] | None:
        """The WP38 section lines for the app home, or None.

        Built from the workspace's local records only (state and
        store reads — never a provider call on an API read), and
        contained: any failure answers null rather than breaking the
        scan response the app already depends on.
        """
        try:
            from . import core_five

            return core_five.build_section_lines(
                self._bridge.config, self._bridge.root
            )
        except Exception:
            logger.exception("workspace api: brief lines failed to build")
            return None

    # -- settings (WP31) ------------------------------------------------

    def settings(self) -> tuple[int, dict[str, Any]]:
        """The worker's currently resolved settings, in the app's terms."""
        return 200, {"settings": self._resolved_settings()}

    def _resolved_settings(self) -> dict[str, Any]:
        config = self._bridge.config
        section = config.get("call_rules") if isinstance(config, Mapping) else None
        delivery = config.get("delivery") if isinstance(config, Mapping) else None
        briefing = (
            delivery.get("briefing_time") if isinstance(delivery, Mapping) else None
        )
        rules = resolve_call_rules(
            section if isinstance(section, Mapping) else None,
            briefing_time=briefing,
        )
        gap_hours = rules.followup_gap.total_seconds() / 3600
        gap_minutes = rules.min_call_gap.total_seconds() / 60
        pin_window_minutes = rules.pin_failure_window.total_seconds() / 60
        pin_lockout_minutes = rules.pin_lockout_cooldown.total_seconds() / 60
        return {
            "morning_time": rules.morning_call_time.strftime("%H:%M"),
            "quiet_start": rules.quiet_start.strftime("%H:%M"),
            "quiet_end": rules.quiet_end.strftime("%H:%M"),
            "urgent_limit": rules.urgent_daily_limit,
            "followup_gap_hours": (
                int(gap_hours) if float(gap_hours).is_integer() else gap_hours
            ),
            "followup_cap": rules.followup_daily_cap,
            "min_gap_minutes": (
                int(gap_minutes) if float(gap_minutes).is_integer() else gap_minutes
            ),
            "batch_threshold": rules.batch_threshold,
            "urgent_threshold": rules.urgent_threshold,
            "pin_failure_limit": rules.pin_failure_limit,
            "pin_failure_window_minutes": (
                int(pin_window_minutes)
                if float(pin_window_minutes).is_integer()
                else pin_window_minutes
            ),
            "pin_lockout_minutes": (
                int(pin_lockout_minutes)
                if float(pin_lockout_minutes).is_integer()
                else pin_lockout_minutes
            ),
            "assistant_name": resolve_assistant_name(self._env, config),
            "voice": resolve_voice_choice(self._env, config),
            # WP85: the voices this worker can speak (the app's menu), a
            # deployment setting that picks the voice over Settings, and a
            # note for a choice stored before WP85.
            "voices": voice_menu(resolve_voice_choice(self._env, config)),
            "voice_pinned": voice_pinned(self._env),
            "voice_note": resolve_voice_note(config),
            # The call-opening preference, resolved the same way the
            # calls resolve it (voice_config.resolve_opening_style):
            # the default when the owner never chose.
            "opening_style": resolve_opening_style(config),
            # WP45: resolved live, the same way the doors resolve
            # it, so a PIN write shows here at once — and an env
            # override still reads as configured.
            "pin_configured": (
                resolve_effective_pin_hash(self._env, config) is not None
            ),
            # WP47: the email-connection signal the WP46 checklist
            # reads. Resolved from the workspace's own records (the
            # token record's granted scopes, the m365 config and
            # the environment it names) — never from the wizard's
            # recorded preference.
            "email_connected": resolve_email_connected(
                config if isinstance(config, Mapping) else None,
                self._bridge.root,
                self._env,
            ),
            # WP84e: Google is connected but can't read mail (a
            # send-only grant): the app says so in one plain row.
            "email_read_missing": resolve_email_read_missing(
                config if isinstance(config, Mapping) else None,
                self._bridge.root,
                self._env,
            ),
            # WP49: the everyday-jobs switches, resolved from the
            # live config's daily_jobs section (every switch on
            # when the section or the key is absent). The daily
            # loop resolves the same values from the file on every
            # tick; this is the app's view of that same truth.
            "daily_jobs": resolve_daily_jobs(
                config.get("daily_jobs") if isinstance(config, Mapping) else None
            ).as_dict(),
        }

    # -- starter jobs (WP47) ---------------------------------------------

    def create_job(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """Record a starter job pending; the daily loop runs it.

        The body names one kind (jobs.JOB_KINDS). Anything else is
        a 400 and nothing is recorded. A kind already pending or
        running returns its existing job with ``created`` false.
        """
        kind = body.get("kind")
        if kind not in JOB_KINDS:
            return 400, {"error": "unknown_job_kind", "kind": kind}
        with self._mutation_lock:
            job, created = JobsStore(self._bridge.root).create(kind)
        logger.info(
            "workspace api: starter job %s (%s, %s)",
            job.get("id"),
            kind,
            "created" if created else "already active",
        )
        return 200, {"job": job, "created": created}

    def list_jobs(self) -> tuple[int, dict[str, Any]]:
        """The workspace's most recent starter jobs, newest first."""
        return 200, {"jobs": JobsStore(self._bridge.root).list()}

    # -- the owner's brief questions (WP79c) -------------------------------

    def _brief_setup(self) -> tuple[Any, Path, Any]:
        from . import hub_reads

        zone = getattr(self._bridge, "owner_timezone", None)
        try:
            tz = zone() if callable(zone) else None
        except Exception:  # noqa: BLE001 - an unreadable zone is UTC
            tz = None
        return hub_reads.workspace_config(self._bridge), Path(self._bridge.root), tz

    def brief_questions(self) -> tuple[int, dict[str, Any]]:
        from . import brief_questions as bq

        env = self._voice_env()
        if not bq.on(env):
            return 404, {"error": "not_found"}
        config, root, _tz = self._brief_setup()
        try:
            found = bq.sources(config, root, env)
        except Exception as exc:  # noqa: BLE001 - no reads is "connect an app"
            logger.warning("brief questions: sources failed (%s)", type(exc).__name__)
            found = []
        return 200, {
            "enabled": True,
            "max": bq.MAX_QUESTIONS,
            "questions": [{"id": q["id"], "question": q["question"], "name": q["name"],
                           "source": q["source"]} for q in bq.load(root)],
            "sources": [{"id": s.id, "name": s.name, "about": s.about,
                         "needs_query": s.needs_query, "hint": s.query_hint}
                        for s in found if s.id not in bq.FIXED],
        }

    def change_brief_questions(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        from datetime import datetime

        from . import brief_questions as bq

        env = self._voice_env()
        if not bq.on(env):
            return 404, {"error": "not_found"}
        config, root, tz = self._brief_setup()
        action = body.get("action")
        if action == "remove":
            gone = bq.remove(root, str(body.get("id") or ""))
            if gone is None:
                return 404, {"error": "not_found"}
            return 200, {"removed": gone["id"], "message": "Removed."}
        if action != "add":
            return 400, {"error": "bad_action"}
        from datetime import timezone

        tz = tz or timezone.utc
        today = datetime.now(tz).date()
        tz_name = getattr(tz, "key", None) or "UTC"
        note = getattr(self._bridge, "note_tool_request", None)

        def noted(app: str, question: str) -> None:
            if callable(note):
                note(app, question, brief=True)

        try:
            checked = bq.check(config, root, body.get("question"), body.get("source"),
                               body.get("query") or "", today=today, tz=tz_name, env=env,
                               note_request=noted)
            q = bq.add(root, checked, via="app", today=today)
        except bq.QuestionRefused as exc:
            return 409, {"error": "refused", "message": str(exc)}
        return 200, {"added": {"id": q["id"], "question": q["question"], "name": q["name"]},
                     "message": bq.added_line(checked)}

    # -- routines (WP79e-1) -------------------------------------------------

    def _routines_tz(self) -> Any:
        """The same zone the scheduler uses for this business."""
        from . import routines as rt

        try:
            return rt.business_tz(getattr(self._bridge, "config", None))
        except Exception:  # noqa: BLE001 - the house default zone
            return rt.business_tz({})

    def _run_waiting(self, routine: Mapping[str, Any]) -> list[dict[str, Any]]:
        """A run's drafts still waiting and runnable, each with its recipient
        and subject read fresh from the queue: what a batch yes must show."""
        from . import routines as rt

        waiting = rt.waiting_items(Path(self._bridge.root), None, routine,
                                   state_of=self._bridge.action_state)
        problem_of = getattr(self._bridge, "action_problem", None)
        read = getattr(self._bridge, "email_readback", None)
        out = []
        for item in waiting:
            try:
                if problem_of is not None and problem_of(item["id"]):
                    continue
                fresh = read(item["id"]) if read is not None else None
            except Exception:  # noqa: BLE001 - an unreadable draft is not offered
                continue
            if not fresh or not fresh.get("to"):
                continue          # nothing to show, so never offered for one yes
            out.append({"id": item["id"], "who": item.get("who") or "",
                        "amount": item.get("amount") or "",
                        "to": fresh["to"], "subject": fresh.get("subject") or ""})
        return out

    def routines(self) -> tuple[int, dict[str, Any]]:
        """The owner's routines as the Everyday jobs card shows them,
        each with the last run's drafts still waiting for a yes."""
        from datetime import datetime, timezone

        from . import routines as rt

        if not rt.on(self._voice_env()):
            return 404, {"error": "not_found"}
        now = datetime.now(timezone.utc)
        tz = self._routines_tz()
        rows = []
        for routine in rt.RoutinesStore(self._bridge.root).all():
            row = rt.card_row(routine, now, tz)
            waiting = self._run_waiting(routine)
            if waiting:
                last = routine.get("last_run") or {}
                when = rt._parse(last.get("at")) or now
                run_day = when.astimezone(tz).date()
                row["waiting"] = waiting
                row["notice"] = rt.ready_line(run_day, waiting)
                row["batch_ok"] = len(waiting) <= rt.BATCH_MAX
                row["ask"] = (rt.ask_line(len(waiting)) if row["batch_ok"] else
                              "That's more than one yes can send. Go one by one in your approvals.")
            rows.append(row)
        return 200, {"enabled": True, "max": rt.MAX_ROUTINES, "routines": rows,
                     "kinds": [{"kind": k, "name": v} for k, v in rt.KINDS.items()]}

    def change_routines(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """preview / create / pause / resume / remove one routine.

        ``preview`` returns the read-back (written here, not by the app).
        ``create`` needs ``readback_confirmed: true``: the owner saw the
        read-back and said yes to it. Nothing here sends anything.
        """
        from datetime import datetime, timezone

        from . import routines as rt

        if not rt.on(self._voice_env()):
            return 404, {"error": "not_found"}
        now = datetime.now(timezone.utc)
        tz = self._routines_tz()
        store = rt.RoutinesStore(self._bridge.root)
        action = body.get("action")
        try:
            if action in ("preview", "create"):
                kind = body.get("kind") or "chase_invoices"
                if kind not in rt.KINDS:
                    return 400, {"error": "unknown_kind"}
                schedule = rt.clean_schedule(body)
                draft = {"kind": kind, **schedule}
                if action == "preview":
                    first = rt.next_run({**draft, "created_at": now.isoformat()}, now, tz)
                    return 200, {"readback": rt.readback(draft), "schedule": schedule,
                                 "first": rt.day_words(first) if first else None}
                if body.get("readback_confirmed") is not True:
                    return 409, {"error": "readback_required"}
                with self._mutation_lock:
                    made = store.create(kind, schedule, now=now)
                return 200, {"routine": rt.card_row(made, now, tz),
                             "message": rt.created_line(made, now, tz)}
            if action in ("pause", "resume", "remove"):
                routine_id = str(body.get("id") or "")[:40]
                with self._mutation_lock:
                    if action == "remove":
                        gone = store.remove(routine_id)
                        return 200, {"removed": routine_id, "message": rt.removed_line(gone)}
                    changed = store.set_paused(routine_id, action == "pause")
                line = (rt.paused_line(changed) if action == "pause"
                        else rt.resumed_line(changed, now, tz))
                return 200, {"routine": rt.card_row(changed, now, tz), "message": line}
        except rt.ScheduleError as exc:
            return 400, {"error": "bad_schedule", "message": str(exc)}
        except rt.RoutineError as exc:
            status = 404 if exc.code == "not_found" else 409
            return status, {"error": exc.code, "message": exc.message}
        return 400, {"error": "bad_action"}

    def approve_run(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """The batch yes: one yes for the named drafts of one routine run.

        Not ``approve --all``: that refuses anything above low risk and
        filters by type. This approves exactly the items the owner saw by
        name and amount, all from one run, and nothing else:

        * The app shows each draft's recipient and subject, read fresh
          from the queue (what the phone's read-back says), with the name
          and amount. A draft with no recipient to show is never offered.
        * ``ids`` must equal the run's drafts still waiting, as the server
          reads them now. Anything else is 409 ``run_changed`` with the
          current list, and nothing is approved.
        * ``readback_confirmed: true``, as for one item.
        * The PIN is asked once and covers only these items. A held item
          or an account lock refuses the whole batch.
        * Each item then goes through the same door as a single approve
          (gateway clear yes, then the guarded execute). What was sent is
          reported from each execution's recorded outcome.
        """
        from . import routines as rt

        if not rt.on(self._voice_env()):
            return 404, {"error": "not_found"}
        run_id = str(body.get("run_id") or "")[:40]
        ids = body.get("ids")
        if not run_id or not isinstance(ids, list) or not all(isinstance(i, str) for i in ids):
            return 400, {"error": "bad_request"}
        with self._mutation_lock:
            routine = next((r for r in rt.RoutinesStore(self._bridge.root).all()
                            if (r.get("last_run") or {}).get("run_id") == run_id), None)
            if routine is None:
                return 404, {"error": "not_found"}
            runnable = self._run_waiting(routine)
            current = runnable
            if not ids or sorted(ids) != sorted(i["id"] for i in runnable):
                return 409, {"error": "run_changed", "waiting": current}
            if len(ids) > rt.BATCH_MAX:
                return 409, {"error": "too_many", "max": rt.BATCH_MAX, "waiting": current}
            if body.get("readback_confirmed") is not True:
                return 409, {"error": "readback_required", "waiting": current}
            critical = [i for i in ids if is_critical_risk(self._bridge.risk_level(i))]
            if critical:
                refusal = self._batch_pin_refusal(critical, body)
                if refusal is not None:
                    return 409, refusal
            results = []
            for action_id in ids:
                try:
                    self._bridge.gateway.confirm(action_id, "clear_yes", self._approver)
                except ApprovalRefused as exc:
                    results.append({"id": action_id, "ok": False, "stage": "approval",
                                    "message": str(exc)})
                    continue
                outcome = self._bridge.execute(action_id)
                results.append({"id": action_id, "ok": bool(outcome.ok), "stage": outcome.stage,
                                "message": outcome.message})
        sent = sum(1 for r in results if r["ok"])
        return 200, {"run_id": run_id, "sent": sent, "total": len(ids), "results": results}

    # -- usage (WP48) ------------------------------------------------------

    def usage(self) -> tuple[int, dict[str, Any]]:
        """The workspace's usage summary, from its own records.

        Built by mwp_voice.usage over the same stores the bridge
        reads: the workspace root's run records, call log and job
        store, and the config's state.db (pending actions and the
        spend ledger). The builder contains each source's failure;
        anything beyond that is the handler's JSON 500, which the
        web tier reports as could-not-load rather than inventing
        numbers.
        """
        from . import usage as usage_mod

        summary = usage_mod.build_usage(self._bridge.config, self._bridge.root)
        return 200, {"usage": summary}

    def _current_voice_raw(self) -> str:
        config = self._bridge.config if isinstance(self._bridge.config, dict) else {}
        voice = (config.get("assistant") or {}).get("voice") if isinstance(
            config.get("assistant"), dict) else ""
        return voice.strip() if isinstance(voice, str) else ""

    def update_settings(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """Validate and apply one settings update; see the module docstring.

        All-or-nothing: any unusable field is a 400 naming it and
        nothing is written — not to the file, not to the live config.
        A usable update is written to company.yaml atomically and
        mirrored into the bridge's live config under the mutation
        lock, so the driver's next planning cycle resolves the new
        rules and the next call resolves the new name and voice.
        """
        with self._mutation_lock:
            return self._update_settings(body)

    def _update_settings(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        rule_updates: dict[str, Any] = {}
        for key in _RULE_KEYS:
            if key in body and body[key] is not None:
                rule_updates[key] = body[key]
        errors = call_rules_errors(rule_updates)
        assistant_updates: dict[str, str] = {}
        for key, cap in (("assistant_name", 80), ("voice", 200)):
            if key not in body or body[key] is None:
                continue
            value = body[key]
            if not isinstance(value, str) or not value.strip():
                errors[key] = f"{key} must be text"
            elif len(value.strip()) > cap:
                errors[key] = f"{key} is too long"
            elif key == "voice" and value.strip() in (
                    self._current_voice_raw(), resolve_voice_choice(self._env, self._bridge.config)):
                # An older app re-sends the voice it was shown with every
                # save: the same choice again changes nothing.
                continue
            elif key == "voice" and (voice_to_store(value) is None or (
                    value.strip() not in {v["key"] for v in voice_menu(
                        resolve_voice_choice(self._env, self._bridge.config))})):
                # WP85: only a voice this worker offers; stored as its
                # bare id, which an older worker also speaks.
                errors[key] = "voice must be one of the offered voices"
            elif key == "voice":
                assistant_updates["voice"] = voice_to_store(value)
            else:
                assistant_updates[
                    "name" if key == "assistant_name" else "voice"
                ] = value.strip()
        # The call-opening preference rides the same assistant
        # section, as its own key: one of the two styles (in any
        # case), anything else a 400 naming it, like every field here.
        if "opening_style" in body and body["opening_style"] is not None:
            value = body["opening_style"]
            if (
                not isinstance(value, str)
                or value.strip().lower() not in OPENING_STYLES
            ):
                errors["opening_style"] = (
                    "opening_style must be check_in or business"
                )
            else:
                assistant_updates["opening_style"] = value.strip().lower()
        # WP49: the everyday-jobs switches ride the same update, in
        # the same all-or-nothing way: an unknown key or a
        # non-boolean value anywhere refuses the whole write.
        daily_jobs_updates: dict[str, bool] = {}
        if "daily_jobs" in body and body["daily_jobs"] is not None:
            errors.update(daily_jobs_errors(body["daily_jobs"]))
            if isinstance(body["daily_jobs"], Mapping):
                for key, value in body["daily_jobs"].items():
                    if value is not None:
                        daily_jobs_updates[key] = value
        if errors:
            return 400, {"error": "invalid_settings", "fields": errors}
        changed = sorted(
            list(rule_updates)
            + (["assistant_name"] if "name" in assistant_updates else [])
            + (["voice"] if "voice" in assistant_updates else [])
            + (["opening_style"] if "opening_style" in assistant_updates else [])
            + (["daily_jobs"] if daily_jobs_updates else [])
        )
        if not changed:
            return 200, {"settings": self._resolved_settings(), "changed": []}
        normalized = _normalized_rule_values(rule_updates)
        path = self._bridge.root / "company.yaml"
        try:
            text = path.read_text(encoding="utf-8")
            new_text = apply_settings_to_company_yaml(
                text,
                call_rules=normalized or None,
                assistant=assistant_updates or None,
                daily_jobs=daily_jobs_updates or None,
            )
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(new_text, encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            logger.exception("workspace api: settings write to %s failed", path)
            return 500, {"error": "config_write_failed"}
        self._mirror_settings(normalized, assistant_updates, daily_jobs_updates)
        logger.info("workspace api: settings updated (%s)", ", ".join(changed))
        out = {"settings": self._resolved_settings(), "changed": changed}
        if "voice" in assistant_updates:
            out["voice_stored"] = assistant_updates["voice"]  # the id the web mirrors
        return 200, out

    def _mirror_settings(
        self,
        rule_values: Mapping[str, Any],
        assistant_updates: Mapping[str, str],
        daily_jobs_values: Mapping[str, bool] | None = None,
    ) -> None:
        """Apply a written update to the bridge's live config mapping.

        The bridge, its gateway and the scheduler driver all read
        this one mapping; updating the sections the settings own
        in place is what lets a write take effect without a restart,
        with no other key touched. A config that is not a plain
        mutable mapping (never in production) simply skips the
        mirror — the file is still the record, and a restart reads
        it.
        """
        config = self._bridge.config
        if not isinstance(config, dict):
            return
        if rule_values:
            section = config.get("call_rules")
            merged = dict(section) if isinstance(section, Mapping) else {}
            merged.update(rule_values)
            config["call_rules"] = merged
        if assistant_updates:
            section = config.get("assistant")
            merged = dict(section) if isinstance(section, Mapping) else {}
            merged.update(assistant_updates)
            config["assistant"] = merged
        if daily_jobs_values:
            section = config.get("daily_jobs")
            merged = dict(section) if isinstance(section, Mapping) else {}
            merged.update(daily_jobs_values)
            config["daily_jobs"] = merged

    # -- the call PIN (WP45) ---------------------------------------------

    def update_pin(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Store a new call-PIN hash for this workspace.

        The body carries a hash, never a PIN — the web tier hashes
        and this API never sees plaintext. A value that is not a
        pin_gate-format hash is a 400 and nothing is written. A good
        hash is written to company.yaml's ``owner.pin_hash``
        atomically, mirrored into the bridge's live config, and the
        service's judged hash is re-resolved, so this door and the
        phone gate (which resolves from the same live config on its
        next call) judge against the new PIN at once. The answer
        names no hash.
        """
        with self._mutation_lock:
            return self._update_pin(body)

    def _update_pin(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        pin_hash = body.get("pin_hash")
        if not is_pin_hash(pin_hash):
            return 400, {"error": "invalid_pin_hash"}
        if self._pin_configured and self._pin_hash is not None:
            # WP51: changing a set PIN needs the current one, judged
            # by the workspace's PinGate so failures count against
            # the account-wide lock (otherwise this would be a free
            # PIN oracle for anyone holding a session). A first-time
            # set needs nothing: there is no PIN to prove.
            current = body.get("current_pin")
            if not isinstance(current, str) or not current:
                return 409, {"error": "current_pin_required"}
            check = self._bridge.make_pin_gate(self._pin_hash).check_for_change(current)
            if check.held:
                return 409, {"error": "pin_locked",
                             "scope": "store" if check.store_unreadable else "account"}
            if not check.verified:
                return 409, {"error": "current_pin_incorrect"}
        return self._write_pin_hash(pin_hash)

    def verify_pin(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Check this workspace's PIN for another business's setup (WP82a-3b).

        POST /internal/pin/verify {"pin": "..."}: the owner chose "use the
        same PIN as <this business>" while setting up another business.
        The PIN rides this one request, is judged by this workspace's
        PinGate (failures count against its account-wide lock, exactly as
        a PIN change does) and is never stored or logged. Nothing is
        written: no hash, no company.yaml. Refused when this workspace has
        no PIN (there is nothing to copy) or its PIN is support-managed.
        """
        pin = body.get("pin")
        if (not isinstance(pin, str) or not pin.isascii() or not pin.isdigit()
                or not 6 <= len(pin) <= 12):
            return 400, {"error": "invalid_pin"}
        if not self._pin_configured or self._pin_hash is None:
            return 409, {"error": "no_pin"}
        if resolve_effective_pin_hash(self._env, {}) is not None:
            return 409, {"error": "support_managed"}
        check = self._bridge.make_pin_gate(self._pin_hash).check_for_copy(pin)
        if check.held:
            return 409, {"error": "pin_locked",
                         "scope": "store" if check.store_unreadable else "account"}
        if not check.verified:
            return 409, {"error": "pin_incorrect"}
        return 200, {"verified": True}

    def reset_pin(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Set a new PIN hash after a re-sign-in reset (WP56).

        The web tier only calls this after the owner signed in again
        with their own Google or Microsoft account and spent a
        single-use reset grant; this API trusts that, as it trusts the
        web tier's session for every other route (shared bearer
        token). No current PIN is asked — the owner forgot it — and
        the PIN lockouts are cleared, since the fresh sign-in is the
        proof they guard. The reset is on the audit record.
        """
        with self._mutation_lock:
            pin_hash = body.get("pin_hash")
            if not is_pin_hash(pin_hash):
                return 400, {"error": "invalid_pin_hash"}
            if resolve_effective_pin_hash(self._env, {}) is not None:
                # An operator override (MWP_OWNER_PIN_HASH) outranks
                # the workspace hash: a reset here would never be the
                # PIN judged. Refuse before writing anything, so a PIN
                # the owner was told failed can't quietly go live when
                # the override is later removed.
                logger.warning("workspace api: PIN reset refused: environment override set")
                return 409, {"error": "pin_overridden"}
            status, payload = self._write_pin_hash(pin_hash)
            if status != 200:
                return status, payload
            # WP82b-2b: the fresh sign-in also turns calling in back on
            # for this business's shared phone.
            calling_in_ok = call_unlock.reset_for_workspace(
                resolve_business_registry(self._env), self._bridge.root)
            if not calling_in_ok:
                payload = {**payload, "calling_in_paused": True}
            if self._bridge.make_pin_gate(self._pin_hash).reset_after_reauth() is False:
                # WP79e-1b-2b: the new PIN is saved, but the PIN record
                # couldn't be rewritten, so approvals stay paused. Said,
                # never a crash; RoseDen fixes the volume.
                logger.warning("workspace api: PIN reset could not rewrite the PIN record")
                return 200, {**payload, "approvals_paused": True}
            return status, payload

    def _write_pin_hash(self, pin_hash: str) -> tuple[int, dict[str, Any]]:
        path = self._bridge.root / "company.yaml"
        try:
            text = path.read_text(encoding="utf-8")
            new_text = apply_settings_to_company_yaml(
                text, owner={"pin_hash": pin_hash}
            )
            tmp = path.with_name(path.name + ".tmp")
            tmp.write_text(new_text, encoding="utf-8")
            os.replace(tmp, path)
        except OSError:
            logger.exception("workspace api: PIN write to %s failed", path)
            return 500, {"error": "config_write_failed"}
        config = self._bridge.config
        if isinstance(config, dict):
            section = config.get("owner")
            merged = dict(section) if isinstance(section, Mapping) else {}
            merged["pin_hash"] = pin_hash
            config["owner"] = merged
        # The doors judge the effective hash: re-resolving keeps an
        # env override winning and lets the workspace hash otherwise
        # take effect immediately, here and in the settings report.
        self._pin_hash = resolve_effective_pin_hash(self._env, self._bridge.config)
        self._pin_configured = self._pin_hash is not None
        logger.info("workspace api: call PIN updated")
        return 200, {"pin_configured": True}

    # -- mutations -------------------------------------------------------

    def approve(
        self, action_id: str, body: Mapping[str, Any] | None
    ) -> tuple[int, dict[str, Any]]:
        with self._mutation_lock:
            return self._approve(action_id, body or {})

    def _approve(
        self, action_id: str, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        state = self._bridge.action_state(action_id)
        if state is None:
            return 404, {"error": "not_found", "id": action_id}
        if state != "requested":
            return 409, {
                "error": "not_requested",
                "id": action_id,
                "state": state,
            }
        # The read-back gate, in the phone's order: a yes counts only
        # once the item has been presented in full. The app attests
        # the presentation; without the attestation nothing moves.
        if body.get("readback_confirmed") is not True:
            return 409, {
                "error": "readback_required",
                "id": action_id,
                "state": state,
            }
        problem_of = getattr(self._bridge, "action_problem", None)
        problem = problem_of(action_id) if problem_of is not None else None
        if problem:
            # WP60: never approve what can never run (nothing claimed).
            return 409, {
                "error": "not_runnable",
                "id": action_id,
                "state": state,
                "detail": problem,
            }
        critical = is_critical_risk(self._bridge.risk_level(action_id))
        if critical:
            refusal = self._critical_pin_refusal(action_id, body)
            if refusal is not None:
                return 409, {**refusal, "id": action_id, "state": state}
        try:
            self._bridge.gateway.confirm(action_id, "clear_yes", self._approver)
        except ApprovalRefused as exc:
            return 409, {
                "error": "approval_refused",
                "id": action_id,
                "state": self._bridge.action_state(action_id),
                "detail": str(exc),
            }
        outcome = self._bridge.execute(action_id)
        out: dict[str, Any] = {
            "id": action_id,
            "state": self._bridge.action_state(action_id),
            "execution": {
                "ok": outcome.ok,
                "stage": outcome.stage,
                "message": outcome.message,
                "message_id": outcome.message_id,
                "support_told": outcome.support_told,
            },
        }
        offer = getattr(self._bridge, "billing_offer", None)
        try:
            if outcome.ok and offer is not None and offer(action_id):
                # WP79d-1d: the app shows a "Save as billing email" button.
                out["offer"] = "billing_email"
        except Exception:   # noqa: BLE001 - the approved item already ran; no offer then
            pass
        return 200, out

    def _critical_pin_refusal(
        self, action_id: str, body: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """The PIN step for a critical item in the app; None lets it go.

        WP51: the app door judges exactly as the phone does. No PIN
        set is a refusal (``pin_not_set``), not a pass: a signed-in
        session is one factor, and a send that leaves the business
        needs the second. A PIN is judged by the workspace's own
        PinGate (``bridge.make_pin_gate``), so app failures count
        against the same per-item limit and the same account-wide
        lock as keypad failures, persisted in the same files. A held
        item or a running account lock is ``pin_locked`` — with the
        scope, so the app can say which — and nothing is judged.
        """
        if not self._pin_configured:
            self._bridge.make_pin_gate(None).record_unconfigured_app_refusal(action_id)
            return {"error": "pin_not_set"}
        if self._pin_hash is None:
            # Configured, but no hash reached this service: the WP30
            # answer stands — a PIN is required and cannot be met here.
            return {"error": "pin_required"}
        gate = self._bridge.make_pin_gate(self._pin_hash)
        if gate.account_locked():
            return {"error": "pin_locked",
                    "scope": "store" if gate.store_unreadable else "account"}
        if gate.is_locked(action_id):
            gate.record_hold(action_id)
            return {"error": "pin_locked", "scope": "item"}
        pin = body.get("pin")
        if pin is None:
            # The WP30 contract: the app asks for the PIN and resubmits.
            gate.begin(action_id)
            return {"error": "pin_required"}
        check = gate.check_digits(action_id, str(pin))
        if check.verified:
            return None
        if check.held:
            return {
                "error": "pin_locked",
                "scope": ("store" if check.store_unreadable
                          else "account" if check.account_locked else "item"),
            }
        return {"error": "pin_incorrect", "attempts_left": check.attempts_left}

    def _batch_pin_refusal(
        self, action_ids: list[str], body: Mapping[str, Any]
    ) -> dict[str, Any] | None:
        """The PIN step for Send all's critical drafts; None lets them go.

        WP79e-1b-2c: judged exactly as the call's batch is. One entry is
        checked once for every draft and a failure is charged to EACH
        draft's own counter (and once to the account), so Send all never
        buys extra guesses and three wrong tries hold every draft. The
        refusals keep the one-item shapes (``_critical_pin_refusal``):
        no PIN set, no hash here, account or store lock, any draft held,
        no PIN yet.
        """
        if not self._pin_configured:
            unset = self._bridge.make_pin_gate(None)
            for action_id in action_ids:
                unset.record_unconfigured_app_refusal(action_id)
            return {"error": "pin_not_set"}
        if self._pin_hash is None:
            return {"error": "pin_required"}
        gate = self._bridge.make_pin_gate(self._pin_hash)
        if gate.account_locked():
            return {"error": "pin_locked",
                    "scope": "store" if gate.store_unreadable else "account"}
        held = [a for a in action_ids if gate.is_locked(a)]
        if held:
            for action_id in held:
                gate.record_hold(action_id)
            return {"error": "pin_locked", "scope": "item", "count": len(action_ids)}
        pin = body.get("pin")
        if pin is None:
            for action_id in action_ids:
                gate.begin(action_id)
            return {"error": "pin_required"}
        pin = str(pin)
        check = gate.check_batch(action_ids, pin if pin.isdigit() else None, door="app")
        if check.verified:
            return None
        if check.held:
            return {
                "error": "pin_locked",
                "scope": ("store" if check.store_unreadable
                          else "account" if check.account_locked else "item"),
                "count": len(action_ids),
            }
        # ``count``: the drafts the PIN guards, so the box never says "all
        # five" when only two of the five need the PIN.
        return {"error": "pin_incorrect", "attempts_left": check.attempts_left,
                "count": len(action_ids)}

    def revise(
        self, action_id: str, body: Mapping[str, Any] | None
    ) -> tuple[int, dict[str, Any]]:
        """WP79b-3b: change a waiting app item before the yes.

        The bridge plans the new item, cancels the old one only while it is
        still waiting, and queues the new one for its own read-back and yes.
        Nothing runs here."""
        from . import app_writes

        fields = (body or {}).get("fields") if isinstance(body, Mapping) else None
        with self._mutation_lock:
            try:
                out = self._bridge.revise_app_write(action_id, fields)
            except app_writes.WriteRefused as exc:
                reason = str(exc).strip().rstrip(".")
                return 409, {
                    "error": "not_changed",
                    "id": action_id,
                    "message": f"Couldn't make that change: {reason}. Your original is "
                               "still here, unchanged.",
                }
        status = out.get("status")
        if status == "not_found":
            return 404, {"error": "not_found", "id": action_id}
        if status == "not_waiting":
            return 409, {"error": "not_waiting", "id": action_id,
                         "state": out.get("state")}
        if status == "lost":
            return 409, {"error": "not_requeued", "id": action_id}
        return 200, {"id": action_id, "state": "cancelled", "new_id": out["id"]}

    def edit_options(self, action_id: str) -> tuple[int, dict[str, Any]]:
        """WP79d-1b-2: the pick lists for a waiting item's Edit form, read
        fresh from the app (this customer's unpaid invoices, the addresses on
        their record). Read only; nothing is changed or stored."""
        from . import app_writes

        try:
            out = self._bridge.app_edit_options(action_id)
        except app_writes.WriteRefused as exc:
            return 409, {"error": "no_options", "id": action_id,
                         "message": f"Couldn't read the choices: "
                                    f"{str(exc).strip().rstrip('.')}."}
        if out["status"] == "not_found":
            return 404, {"error": "not_found", "id": action_id}
        if out["status"] == "not_waiting":
            return 409, {"error": "not_waiting", "id": action_id, "state": out.get("state")}
        return 200, {"id": action_id, "options": out["options"]}

    def save_email(self, action_id: str) -> tuple[int, dict[str, Any]]:
        """WP79d-1d: queue saving the address this sent invoice email went to
        as the customer's billing email in QuickBooks. Queues only; the new
        item needs its own approval with the PIN."""
        from . import app_writes

        with self._mutation_lock:
            try:
                action = self._bridge.propose_billing_email(action_id)
            except app_writes.WriteRefused as exc:
                return 409, {"error": "not_queued", "id": action_id,
                             "message": f"Nothing was queued: {str(exc).strip().rstrip('.')}."}
        return 200, {"id": action_id, "new_id": action["id"]}

    def reject(self, action_id: str) -> tuple[int, dict[str, Any]]:
        with self._mutation_lock:
            state = self._bridge.action_state(action_id)
            if state is None:
                return 404, {"error": "not_found", "id": action_id}
            if state not in ("requested", "approved"):
                return 409, {
                    "error": "not_actionable",
                    "id": action_id,
                    "state": state,
                }
            if not self._bridge.cancel(action_id, reason=_REJECT_REASON):
                return 409, {
                    "error": "not_actionable",
                    "id": action_id,
                    "state": self._bridge.action_state(action_id),
                }
            return 200, {
                "id": action_id,
                "state": self._bridge.action_state(action_id),
            }

    # -- provisioning + token import (WP44) ------------------------------

    def provision(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """Register + create a business from its wizard record."""
        if self._provisioner is None:
            return 503, {"error": "provisioning_not_configured"}
        with self._mutation_lock:
            return self._provisioner.provision(body)

    def own_number(self, action: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP82c-8: the owner's own number as the number WorkPal calls from."""
        if self._provisioner is None:
            return 503, {"error": "provisioning_not_configured"}
        own = own_caller_id_service(self._provisioner)
        return {"status": own.status, "start": own.start, "verify": own.verify,
                "remove": own.remove}[action](body)

    def calls_gate(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """WP82c-4c: a business's plan went live or ended; calls follow."""
        if self._provisioner is None:
            return 503, {"error": "provisioning_not_configured"}
        return self._provisioner.set_calls_gate(body)

    def release_phone_line(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """WP82c-2: a business's plan ended; give its number back."""
        if self._provisioner is None:
            return 503, {"error": "provisioning_not_configured"}
        return self._provisioner.release_phone_line(body)

    def import_google_token(
        self, body: Mapping[str, Any]
    ) -> tuple[int, dict[str, Any]]:
        """Write a consented Google token record into its workspace."""
        if self._provisioner is None:
            return 503, {"error": "provisioning_not_configured"}
        with self._mutation_lock:
            status, payload = self._provisioner.import_google_token(body)
        if status == 200:
            # WP53: a fresh Google token is the reconnect; drop the
            # recorded read failures so the app's row clears now, not
            # after tomorrow's run. The next run re-checks either way.
            try:
                from . import core_five

                # WP82a-2: the workspace the token was written to, not
                # this worker's own.
                lookup = getattr(self._provisioner, "workspace_root_for", None)
                named = body.get("business_id")
                # No business named (the pilot's token relay): the token
                # went to this worker's own workspace, as before WP82.
                root = (lookup(named) if (named and lookup is not None)
                        else self._bridge.root)
                if root is not None:
                    core_five.clear_connection_health(root)
            except Exception:
                logger.exception("workspace api: connection health clear failed")
        return status, payload


    # -- WP70a: Slack (POST /internal/slack/event) ---------------------------

    def slack_event(self, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """One Slack event the web service checked and forwarded.

        Off (404) unless MWP_SLACK_EVENTS=1. Serves this worker's own
        workspace (the pilot) only; see slack_events.py for the checks.
        """
        from .slack_events import SlackEventService

        with self._slack_lock:
            if self._slack is None:
                self._slack = self._build_slack(SlackEventService)
        return self._slack.accept(body)

    def _build_slack(self, SlackEventService: Any) -> Any:
        env = self._voice_env()
        return SlackEventService(
            self._bridge,
            env=env,
            names={
                "assistant_name": resolve_assistant_name(self._env, self._bridge.config),
                "business_name": env.get("MWP_BUSINESS_NAME", "your business"),
                "owner_name": env.get("MWP_OWNER_NAME", "the owner"),
            },
        )

    # -- WP78: the Composio bridge (POST /internal/composio/<step>) ----------

    def composio(self, step: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Link, confirm or disconnect one business's Composio Google connection.

        Off unless MWP_COMPOSIO_GOOGLE=1: the routes do not exist then
        (404), except disconnect, which must always be possible.
        """
        import composio_bridge

        # Status and disconnect always answer: the app must be able to
        # show a paused connection and remove it with the bridge off.
        if step not in ("disconnect", "status") and not composio_bridge.enabled():
            return 404, {"error": "not_found"}
        if self._provisioner is None:
            return 503, {"error": "provisioning_not_configured"}
        call = {
            "link": self._provisioner.composio_link,
            "confirm": self._provisioner.composio_confirm,
            "disconnect": self._provisioner.composio_disconnect,
            "status": self._provisioner.composio_status,
        }.get(step)
        if call is None:
            return 404, {"error": "not_found"}
        # Not under the mutation lock: these wait on Composio (up to
        # 45 s), and approvals must never stall behind them. The only
        # write is the business's own record, replaced atomically.
        if step == "confirm":
            status, payload = call(body, lock=self._mutation_lock)
        else:
            status, payload = call(body)
        if step == "confirm" and status == 200:
            try:
                from . import core_five

                # The business that connected, never the default (pilot).
                core_five.clear_connection_health(Path(payload["workspace_root"]))
            except Exception:
                logger.exception("workspace api: connection health clear failed")
            payload = {k: v for k, v in payload.items() if k != "workspace_root"}
        return status, payload

    # -- WP79a: the owner's own apps (POST /internal/composio-apps/<step>) ---

    def connected_app(self, step: str, body: Mapping[str, Any]) -> tuple[int, dict[str, Any]]:
        """Link, confirm, status or disconnect one of a business's apps.

        Off unless MWP_COMPOSIO_APPS=1, except status, disconnect and
        switch (WP79g), which always answer: a paused connection must
        still be shown and removable, and a kind of change can always be
        switched off. Not under the mutation lock: these wait on
        Composio, and approvals never stall behind them."""
        import composio_apps

        if step not in ("link", "confirm", "status", "disconnect", "switch"):
            return 404, {"error": "not_found"}
        if step in ("link", "confirm") and not composio_apps.enabled():
            return 404, {"error": "not_found"}
        if self._provisioner is None:
            return 503, {"error": "provisioning_not_configured"}
        return self._provisioner.connected_app(step, body)


# -- the HTTP adapter -------------------------------------------------------------


# WP82a-2: routes that name their business in the body (provisioning,
# connections, token import) or serve the worker's own business only
# until WP82d (Slack, meeting chat). Every other route is business-scoped.
_BODY_NAMED = ("/internal/provision", "/internal/google-token",
               "/internal/phone-line/release", "/internal/calls-gate",
               "/internal/own-number/status", "/internal/own-number/start",
               "/internal/own-number/verify", "/internal/own-number/remove")
_BODY_NAMED_PREFIXES = ("/internal/composio/", "/internal/composio-apps/")
_SERVED_ONLY = ("/internal/slack/event", "/internal/meetings/chat")


def make_handler(
    service: WorkspaceApiService, token: str, businesses: Any = None
) -> type[BaseHTTPRequestHandler]:
    """A request handler class serving ``service`` behind the token.

    ``businesses`` (WP82a-2, a ``BusinessServices``) picks the service for
    each business-scoped request from its ``X-MWP-Business-Id``; without
    it every request is ``service``'s, as before.
    """
    from .business_services import HEADER, BusinessServices

    resolver = businesses if businesses is not None else BusinessServices(service, env={})
    served_service = service

    class WorkspaceApiHandler(BaseHTTPRequestHandler):
        server_version = "mwp-workspace-api"
        # HTTP/1.0 (the BaseHTTPRequestHandler default): one request
        # per connection, Content-Length always set — the simplest
        # contract for a server-to-server internal API.

        def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
            logger.debug("workspace api: " + format, *args)

        # -- plumbing ---------------------------------------------------

        def _authorized(self) -> bool:
            header = self.headers.get("Authorization") or ""
            return hmac.compare_digest(header, f"Bearer {token}")

        def _send_json(self, status: int, payload: Mapping[str, Any]) -> None:
            body = json.dumps(payload).encode("utf-8")
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def _read_body(self) -> Mapping[str, Any] | None:
            """The request's JSON object body; None when it is unusable."""
            try:
                length = int(self.headers.get("Content-Length") or 0)
            except ValueError:
                return None
            if length <= 0:
                return {}
            if length > _MAX_BODY_BYTES:
                return None
            raw = self.rfile.read(length)
            try:
                parsed = json.loads(raw.decode("utf-8"))
            except Exception:
                return None
            return parsed if isinstance(parsed, Mapping) else None

        def _dispatch(
            self, method: str, body: Mapping[str, Any] | None = None
        ) -> None:
            if not self._authorized():
                self._send_json(401, {"error": "unauthorized"})
                return
            path = urlparse(self.path).path
            named = (self.headers.get(HEADER) or "").strip()
            if path in _BODY_NAMED or path.startswith(_BODY_NAMED_PREFIXES):
                service = served_service
                in_body = body.get("business_id") if isinstance(body, Mapping) else None
                in_body = in_body.strip() if isinstance(in_body, str) else ""
                # A header that disagrees with the body, or names another
                # business while the body names none (which would land in
                # this worker's own workspace), is refused.
                if named and named != (in_body or resolver.served_id):
                    self._send_json(400, {"error": "business_mismatch"})
                    return
            elif path in _SERVED_ONLY:
                service = served_service
                if named and named != resolver.served_id:
                    self._send_json(404, {"error": "unknown_business"})
                    return
            else:
                service, refused, error = resolver.for_request(named)
                if service is None:
                    self._send_json(refused, error)
                    return
            try:
                if method == "GET" and path == "/internal/queue":
                    status, payload = service.queue()
                elif method == "GET" and path == "/internal/meetings":
                    status, payload = service.meetings()
                elif method == "GET" and path == "/internal/meetings/note":
                    from urllib.parse import parse_qs

                    key = (parse_qs(urlparse(self.path).query).get("key") or [""])[0]
                    status, payload = service.meeting_note(key)
                elif method == "POST" and path in ("/internal/meetings/choice",
                                                   "/internal/meetings/chat",
                                                   "/internal/meetings/ask"):
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    elif path.endswith("/choice"):
                        status, payload = service.meeting_choice(body)
                    elif path.endswith("/ask"):
                        status, payload = service.meeting_ask(body)
                    else:
                        status, payload = service.meeting_chat(body)
                elif method == "GET" and path == "/internal/scan":
                    status, payload = service.scan()
                elif method == "POST" and path == "/internal/support/reconnect":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.support_reconnect(body)
                elif method == "GET" and path == "/internal/jobs":
                    status, payload = service.list_jobs()
                elif method == "GET" and path == "/internal/usage":
                    status, payload = service.usage()
                elif method == "GET" and path == "/internal/brief-questions":
                    status, payload = service.brief_questions()
                elif method == "POST" and path == "/internal/brief-questions":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.change_brief_questions(body)
                elif method == "POST" and path == "/internal/jobs":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.create_job(body)
                elif method == "GET" and path == "/internal/routines":
                    status, payload = service.routines()
                elif method == "POST" and path in ("/internal/routines",
                                                   "/internal/routines/approve-run"):
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    elif path == "/internal/routines":
                        status, payload = service.change_routines(body)
                    else:
                        status, payload = service.approve_run(body)
                elif method == "GET" and path == "/internal/settings":
                    status, payload = service.settings()
                elif method == "POST" and path == "/internal/settings":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.update_settings(body)
                elif method == "POST" and path == "/internal/pin/verify":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.verify_pin(body)
                elif method == "POST" and path == "/internal/pin/reset":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.reset_pin(body)
                elif method == "POST" and path == "/internal/pin":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.update_pin(body)
                elif method == "POST" and path == "/internal/provision":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.provision(body)
                elif method == "POST" and path == "/internal/phone-line/release":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    elif not str(body.get("business_id") or "").strip():
                        # Never falls through to this worker's own business.
                        status, payload = 400, {"error": "business_id_required"}
                    else:
                        status, payload = service.release_phone_line(body)
                elif method == "POST" and path in (
                        "/internal/own-number/status", "/internal/own-number/start",
                        "/internal/own-number/verify", "/internal/own-number/remove"):
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.own_number(path.rsplit("/", 1)[1], body)
                elif method == "POST" and path == "/internal/calls-gate":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.calls_gate(body)
                elif method == "POST" and path == "/internal/voice-session":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.voice_session(body)
                elif method == "POST" and path == "/internal/slack/event":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.slack_event(body)
                elif method == "POST" and path.startswith("/internal/composio-apps/"):
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.connected_app(
                            path[len("/internal/composio-apps/"):], body
                        )
                elif method == "POST" and path.startswith("/internal/composio/"):
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.composio(
                            path[len("/internal/composio/"):], body
                        )
                elif method == "POST" and path == "/internal/google-token":
                    if body is None:
                        status, payload = 400, {"error": "bad_json"}
                    else:
                        status, payload = service.import_google_token(body)
                elif method == "POST":
                    match = _ACTION_ROUTE.match(path)
                    if match is None:
                        status, payload = 404, {"error": "not_found"}
                    elif body is None:
                        status, payload = 400, {"error": "bad_json"}
                    elif match.group(2) == "approve":
                        status, payload = service.approve(
                            unquote(match.group(1)), body
                        )
                    elif match.group(2) == "revise":
                        status, payload = service.revise(
                            unquote(match.group(1)), body
                        )
                    elif match.group(2) == "options":
                        status, payload = service.edit_options(unquote(match.group(1)))
                    elif match.group(2) == "save_email":
                        status, payload = service.save_email(unquote(match.group(1)))
                    else:
                        status, payload = service.reject(
                            unquote(match.group(1))
                        )
                else:
                    status, payload = 404, {"error": "not_found"}
            except Exception:
                # A handler error is a JSON 500, never a dropped
                # connection or a raised thread: the worker is host
                # to this API, not its victim.
                logger.exception("workspace api: %s %s failed", method, path)
                status, payload = 500, {"error": "internal"}
            self._send_json(status, payload)

        # -- verbs --------------------------------------------------------

        def do_GET(self) -> None:
            self._dispatch("GET")

        def do_POST(self) -> None:
            self._dispatch("POST", self._read_body())

    return WorkspaceApiHandler


class _DualStackServer(ThreadingHTTPServer):
    """ThreadingHTTPServer on the IPv6 wildcard, dual-stack where allowed.

    Railway's private networking is IPv6, so the API must listen on
    ``::``; clearing IPV6_V6ONLY where the platform supports it keeps
    IPv4 clients working too. Where IPv6 itself is unavailable the
    builder falls back to the IPv4 wildcard.
    """

    address_family = socket.AF_INET6
    daemon_threads = True

    def server_bind(self) -> None:
        try:
            self.socket.setsockopt(socket.IPPROTO_IPV6, socket.IPV6_V6ONLY, 0)
        except (AttributeError, OSError):
            pass  # dual-stack not offered here; IPv6-only still serves Railway
        super().server_bind()


class _V4Server(ThreadingHTTPServer):
    daemon_threads = True


WAITING_FILL_SECONDS = 5 * 60


def start_waiting_fill(provisioner: Any, *, env: Any,
                       interval: float = WAITING_FILL_SECONDS) -> threading.Event:
    """WP82c-2: every few minutes, give newly added pool numbers to the
    businesses waiting for one (the operator's ``add`` only lists them)."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval):
            # WP82c-4a: buy a number first when a business is waiting and
            # none is free (off unless MWP_NUMBER_AUTOBUY=1), so the fill
            # below hands it over in the same pass.
            pool = getattr(provisioner, "_number_pool", None)
            if pool is not None:
                try:
                    from . import number_autobuy
                    from .support_alert import send_autobuy_alert

                    number_autobuy.tick(pool, env, alert=lambda kind, counts:
                                        send_autobuy_alert(kind, counts, env=env))
                except Exception:  # noqa: BLE001
                    logger.warning("number autobuy: tick failed", exc_info=True)
            try:
                provisioner.fill_waiting(env=env)
            except Exception:  # noqa: BLE001
                logger.warning("number pool: waiting fill failed", exc_info=True)

    threading.Thread(target=loop, name="number-pool-fill", daemon=True).start()
    return stop


_OWN_SERVICES: dict[int, Any] = {}


def own_caller_id_service(provisioner: Any) -> Any:
    """One OwnCallerId per provisioner (WP82c-8)."""
    own = _OWN_SERVICES.get(id(provisioner))
    if own is None:
        from .own_caller_id import OwnCallerId
        from .support_alert import send_autobuy_alert, send_owner_number_email

        own = OwnCallerId(provisioner.registry,
                          served_business_id=getattr(provisioner, "_served_business_id", ""),
                          alert=lambda kind: send_autobuy_alert(kind, {}),
                          notify=send_owner_number_email)
        _OWN_SERVICES[id(provisioner)] = own
    return own


def start_own_number_recheck(provisioner: Any, *,
                             interval: float = 1800.0) -> threading.Event:
    """WP82c-8: every half hour, re-read at Telnyx the verified numbers due
    a check (each is checked twice a day)."""
    stop = threading.Event()

    def loop() -> None:
        while not stop.wait(interval):
            try:
                own_caller_id_service(provisioner).recheck()
            except Exception:  # noqa: BLE001
                logger.warning("own caller id: recheck failed", exc_info=True)

    threading.Thread(target=loop, name="own-number-recheck", daemon=True).start()
    return stop


def _build_provisioner(
    env: Mapping[str, str] | None, bridge: VoiceBridge
) -> WorkspaceProvisioner:
    """The WP44 provisioner over this deployment's own stores.

    The registry is the file ``MWP_BUSINESS_REGISTRY`` names; unset,
    it defaults to ``business-registry.json`` beside the workspace's
    parent directory, and provisioned workspaces live under a
    ``workspaces/`` sibling (``MWP_WORKSPACES_ROOT`` overrides). The
    defaults keep the pilot deployment's shape: everything under the
    one storage root the workspace itself sits in. A deployment that
    wants call routing to see provisioned businesses points
    ``MWP_BUSINESS_REGISTRY`` at the same file.
    """
    environ = os.environ if env is None else env
    workspace_dir = resolve_workspace_dir(env)
    parent = (
        Path(workspace_dir).parent if workspace_dir else Path(bridge.root).parent
    )
    registry_path = resolve_business_registry(env) or str(
        parent / "business-registry.json"
    )
    workspaces_root = (environ.get("MWP_WORKSPACES_ROOT") or "").strip() or str(
        parent / "workspaces"
    )
    pool_kwargs: dict[str, Any] = {}
    # WP82c-carrier: numbers from the pool only with multi-business on and
    # a registry the worker routes by; otherwise no pool, nothing claimed.
    from . import business_services, number_pool

    pool = number_pool.pool_from_env(environ)
    if (pool is not None and business_services.flag_on(environ)
            and resolve_business_registry(env)):
        from .provisioning import LiveKitNumberCarrier
        from .support_alert import send_low_pool_alert

        pool_kwargs = {
            "number_pool": pool,
            "carrier_factory": LiveKitNumberCarrier,
            "low_pool_alert": lambda left: send_low_pool_alert(free_left=left,
                                                               env=environ),
            "served_business_id": str(
                environ.get(business_services.SERVED_ID_VAR, "") or "").strip(),
        }
    elif pool is not None:
        logger.warning("number pool: %s is set but multi-business or the "
                       "registry is off; no numbers will be claimed",
                       number_pool.ENV)
    return WorkspaceProvisioner(
        registry_path=registry_path,
        workspaces_root=workspaces_root,
        default_root=bridge.root,
        **pool_kwargs,
    )


def build_workspace_api_server(
    env: Mapping[str, str] | None = None,
    *,
    bridge_factory: Callable[[], VoiceBridge] | None = None,
) -> ThreadingHTTPServer | None:
    """The API server for this environment, or None when it stays off.

    Off means: no token configured, or no real workspace (sample
    mode) — the API serves a real workspace only, and there is no
    unauthenticated mode. A bind failure logs and returns None: the
    worker carries on without the API rather than not starting.
    """
    settings = resolve_workspace_api_settings(env)
    if not settings.enabled:
        return None
    if not resolve_workspace_dir(env):
        return None
    if bridge_factory is None:
        # Deferred: livekit_worker imports this module, so the
        # default factory is resolved lazily to avoid a cycle. The
        # factory returns the worker's one cached real-workspace
        # bridge — the same bridge the calls use.
        from .livekit_worker import _build_bridge

        bridge_factory = _build_bridge
    try:
        bridge = bridge_factory()
        # WP44: the PIN doors judge against the effective hash — the
        # deployment's env override first, then the workspace's own
        # provisioned hash (the pilot, hand-placed, has none and
        # behaves exactly as before).
        pin_hash = resolve_effective_pin_hash(env, bridge.config)
        provisioner = _build_provisioner(env, bridge)
        service = WorkspaceApiService(
            bridge,
            pin_configured=pin_hash is not None,
            pin_hash=pin_hash,
            provisioner=provisioner,
            env=env,
        )
        # WP82a-2: each business from its own workspace, when switched on.
        from .business_services import BusinessServices, production_factory

        businesses = BusinessServices(
            service,
            env=os.environ if env is None else env,
            registry=(provisioner.registry
                      if provisioner is not None and resolve_business_registry(env)
                      else None),
            factory=production_factory(provisioner),
        )
        handler = make_handler(service, settings.token or "", businesses)
        if provisioner is not None and getattr(provisioner, "_number_pool", None) is not None:
            start_waiting_fill(provisioner, env=os.environ if env is None else env)
        from .own_caller_id import enabled as own_caller_id_on

        if provisioner is not None and own_caller_id_on(os.environ if env is None else env):
            start_own_number_recheck(provisioner)
        try:
            return _DualStackServer(("::", settings.port), handler)
        except OSError:
            logger.warning(
                "workspace api: IPv6 bind failed; falling back to IPv4",
                exc_info=True,
            )
            return _V4Server(("0.0.0.0", settings.port), handler)
    except Exception:
        logger.exception(
            "workspace api failed to build; worker continues without it"
        )
        return None


def start_workspace_api_in_background(
    env: Mapping[str, str] | None = None,
    *,
    bridge_factory: Callable[[], VoiceBridge] | None = None,
) -> threading.Thread | None:
    """Start the workspace API on its own daemon thread; None when off.

    The worker's live calls own the main loop; the API gets a thread
    of its own so nothing it does — a slow state.db read, a foundation
    hiccup, an outright bug — can reach a call in progress. Any
    failure here is logged and swallowed for the same reason.
    """
    try:
        server = build_workspace_api_server(env, bridge_factory=bridge_factory)
        if server is None:
            return None
        thread = threading.Thread(
            target=server.serve_forever,
            name="mwp-workspace-api",
            daemon=True,
        )
        thread.start()
        logger.info(
            "workspace api: listening on port %s",
            server.server_address[1],
        )
        return thread
    except Exception:
        logger.exception(
            "workspace api failed to start; worker continues without it"
        )
        return None
