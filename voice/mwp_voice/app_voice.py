"""In-app calls (WP61): call WorkPal from the app, over LiveKit.

Telnyx outbound is blocked, and an in-app call needs no phone number,
so the owner can call WorkPal from the app like any internet call: tap,
and it is an open line until either side hangs up.

1. The web service (signed-in owner) asks the worker's internal API
   for a call (``POST /internal/voice-session``).
2. The worker mints a LiveKit participant token here:
   - one fresh room;
   - joinable only by the identity ``owner``;
   - microphone only;
   - this worker's agent dispatched into the room by the token's own
     room configuration.

   The LiveKit secret never leaves the worker.
3. The browser joins the room. The agent's job carries the dispatch
   metadata ``{"channel": "app", "participant": "owner", "workspace":
   <id>}``. Only a holder of the LiveKit secret can write that metadata.
   The job is accepted only when:
   - the ``workspace`` id is the answering worker's own workspace's id;
   - the room's ``owner`` participant is not a phone (SIP) leg.

   The workspace check matters when several workers share one LiveKit
   project and the same agent name. Without it, one business's owner
   could be answered, verified, by another business's worker.

An app call is a verified owner, because the web session proved who it
is. It has no keypad, and a spoken PIN never counts (WP40). So a
critical approval is refused by voice and sent to the card on the same
screen, where the PIN is typed.

The pure parts here import nothing from livekit, so the plain suite
tests them. Minting and closing rooms import ``livekit.api`` lazily.
"""
from __future__ import annotations

import json
import logging
import os
import secrets
import threading
from datetime import timedelta
from pathlib import Path
from typing import Any, Mapping

logger = logging.getLogger("mwp_voice.app_voice")

# The worker's registered agent name; the token dispatches it.
AGENT_NAME = "my-work-pal"
APP_CHANNEL = "app"
APP_IDENTITY = "owner"
ROOM_PREFIX = "mwp-app-"
# How long the minted token may be used to join. The app joins at once,
# so it is short: a token replayed later cannot open a fresh room.
TOKEN_TTL_SECONDS = 2 * 60
# The safety cap on one app call. The quiet-call wrap-up ends a
# silent call long before this; the cap only stops a call that runs
# on and on (a tab left playing to a TV, say).
SESSION_CAP_SECONDS = 30 * 60
SESSION_WARNING_SECONDS = 29 * 60
# How long the agent waits for the owner to join the room before the
# job ends. The room is created by the owner's own join, so the owner
# is normally there already.
OWNER_JOIN_TIMEOUT_SECONDS = 30.0
# Room housekeeping: the room closes shortly after the owner leaves.
ROOM_EMPTY_TIMEOUT_SECONDS = 60
ROOM_DEPARTURE_TIMEOUT_SECONDS = 20

# The workspace's own id, kept in the workspace root. It names the
# workspace, not the machine: two workers that both mount /data/jobos
# still hold different ids.
WORKSPACE_ID_FILE = ".mwp-workspace-id"

# What the agent says (WP61).
CAP_WARNING_LINE = "About a minute left on this call."
CAP_END_LINE = "That's the thirty-minute limit for one call. Tap to call me again any time."
# A critical item said yes to on an in-app call: the card with the PIN
# is on the same screen (replacing the phone-only no-keypad line).
IN_APP_CRITICAL_LINE = (
    "This one goes out from your business, so it needs your PIN. "
    "It's on your screen now. Tap Approve and enter your PIN. "
    "It won't send until you do."
)

_REQUIRED_ENV = ("LIVEKIT_URL", "LIVEKIT_API_KEY", "LIVEKIT_API_SECRET")
# livekit rtc's ParticipantKind.PARTICIPANT_KIND_SIP.
_SIP_KIND = 3


def app_greeting(assistant_name: str | None = None, business_name: str | None = None) -> str:
    """The first line of an app call. ``business_name`` only when the
    owner runs two or more businesses (WP82b)."""
    name = (assistant_name or "").strip() or "WorkPal"
    if business_name:
        return f"Hello, this is {name}, your assistant from {business_name}. Want your brief?"
    return f"Hi, it's {name}. Want your brief?"


class VoiceNotConfigured(Exception):
    """The worker cannot mint an app call (missing LiveKit setup)."""


def client_url(url: str) -> str:
    """The LiveKit URL as the browser should dial it (``wss://``)."""
    url = (url or "").strip()
    if url.startswith("https://"):
        return "wss://" + url[len("https://"):]
    if url.startswith("http://"):
        return "ws://" + url[len("http://"):]
    return url


def workspace_id(root: str | os.PathLike[str] | None) -> str | None:
    """The workspace's own id, created on first use; None without a root."""
    if not root:
        return None
    path = Path(root) / WORKSPACE_ID_FILE
    try:
        existing = path.read_text(encoding="utf-8").strip()
        if existing:
            return existing
    except FileNotFoundError:
        pass
    except OSError:
        logger.warning("app call: workspace id unreadable", exc_info=True)
        return None
    new_id = "ws-" + secrets.token_hex(12)
    try:
        # Exclusive create: if two writers race, the first id wins and
        # both read it back.
        with open(path, "x", encoding="utf-8") as handle:
            handle.write(new_id + "\n")
    except FileExistsError:
        pass
    except OSError:
        logger.warning("app call: workspace id not writable", exc_info=True)
        return None
    try:
        return path.read_text(encoding="utf-8").strip() or None
    except OSError:
        return None


def app_dispatch_metadata(
    workspace: str, business_id: str | None = None
) -> dict[str, str]:
    """The dispatch metadata an app call's agent job carries."""
    meta = {
        "channel": APP_CHANNEL,
        "participant": APP_IDENTITY,
        "workspace": str(workspace),
    }
    if business_id:
        meta["business_id"] = str(business_id)
    return meta


def mint_app_session(
    env: Mapping[str, str],
    *,
    agent_name: str,
    workspace: str,
    business_id: str | None = None,
    room: str | None = None,
) -> dict[str, Any]:
    """A fresh room and an owner token for it, with the agent dispatched.

    Returns ``{"url", "token", "room", "expires_in"}``. The token is a
    credential for that one room; callers must never log it. Raises
    VoiceNotConfigured when the LiveKit settings, the SDK or the
    workspace id are missing.
    """
    missing = [name for name in _REQUIRED_ENV if not (env.get(name) or "").strip()]
    if missing:
        raise VoiceNotConfigured("missing " + ", ".join(missing))
    if not workspace:
        raise VoiceNotConfigured("no workspace id")
    try:
        from livekit import api
    except Exception as exc:  # noqa: BLE001 - reported as not configured
        raise VoiceNotConfigured("livekit-api is not installed") from exc
    room_name = room or ROOM_PREFIX + secrets.token_hex(6)
    grants = api.VideoGrants(
        room_join=True,
        room=room_name,
        can_publish=True,
        can_subscribe=True,
        can_publish_data=False,
        can_publish_sources=["microphone"],
        can_update_own_metadata=False,
    )
    room_config = api.RoomConfiguration(
        empty_timeout=ROOM_EMPTY_TIMEOUT_SECONDS,
        departure_timeout=ROOM_DEPARTURE_TIMEOUT_SECONDS,
        max_participants=2,
        agents=[
            api.RoomAgentDispatch(
                agent_name=agent_name,
                metadata=json.dumps(app_dispatch_metadata(workspace, business_id)),
            )
        ],
    )
    token = (
        api.AccessToken(
            env["LIVEKIT_API_KEY"].strip(), env["LIVEKIT_API_SECRET"].strip()
        )
        .with_identity(APP_IDENTITY)
        .with_name("Owner")
        .with_ttl(timedelta(seconds=TOKEN_TTL_SECONDS))
        .with_grants(grants)
        .with_room_config(room_config)
        .to_jwt()
    )
    return {
        "url": client_url(env["LIVEKIT_URL"]),
        "token": token,
        "room": room_name,
        "expires_in": TOKEN_TTL_SECONDS,
    }


def close_room(env: Mapping[str, str], room: str) -> bool:
    """Delete one LiveKit room, best effort; True when the call went through.

    Used to end the owner's previous app call when a new one starts
    (one active app call per worker). Runs its own event loop, so it is
    for the workspace API's threads, never a live call's loop.
    """
    if not room:
        return False
    try:
        import asyncio

        from livekit import api
    except Exception:  # noqa: BLE001 - nothing to close with
        return False

    async def _close() -> None:
        lk = api.LiveKitAPI(
            client_url(env["LIVEKIT_URL"]).replace("wss://", "https://").replace(
                "ws://", "http://"
            ),
            env["LIVEKIT_API_KEY"].strip(),
            env["LIVEKIT_API_SECRET"].strip(),
        )
        try:
            await lk.room.delete_room(api.DeleteRoomRequest(room=room))
        finally:
            await lk.aclose()

    try:
        asyncio.run(_close())
        return True
    except Exception:  # noqa: BLE001 - the room may already be gone
        logger.info("app call: previous room %s was not closed", room)
        return False


# Rooms this worker process has already answered an app call in. A
# join token is valid for two minutes; replayed after the call ended,
# it would recreate the room and dispatch a fresh agent. The worker's
# job filter answers each app room once. Bounded: old entries drop off.
_CLAIMED_ROOMS: dict[str, None] = {}
_CLAIMED_LIMIT = 512
_CLAIM_LOCK = threading.Lock()


def claim_app_room(room: str) -> bool:
    """True the first time an app room is answered; False on any repeat."""
    if not room:
        # An app call always names its room; one without is refused.
        return False
    with _CLAIM_LOCK:
        if room in _CLAIMED_ROOMS:
            return False
        _CLAIMED_ROOMS[room] = None
        while len(_CLAIMED_ROOMS) > _CLAIMED_LIMIT:
            _CLAIMED_ROOMS.pop(next(iter(_CLAIMED_ROOMS)))
        return True


def app_session_metadata(metadata: str | None) -> dict[str, str] | None:
    """The app-call dispatch metadata, or None for any other job."""
    if not metadata:
        return None
    try:
        meta = json.loads(metadata)
    except (TypeError, ValueError):
        return None
    if not isinstance(meta, dict) or meta.get("channel") != APP_CHANNEL:
        return None
    if meta.get("direction") == "outbound":
        return None
    if meta.get("participant") != APP_IDENTITY:
        return None
    return {str(k): str(v) for k, v in meta.items()}


def _is_sip(participant: Any) -> bool:
    attributes = getattr(participant, "attributes", None) or {}
    if isinstance(attributes, dict) and any(
        str(key).startswith("sip.") for key in attributes
    ):
        return True
    kind = getattr(participant, "kind", None)
    if kind == _SIP_KIND:
        return True
    name = str(getattr(kind, "name", "") or "").upper()
    return "SIP" in name


def app_session_refusal(
    metadata: str | None, participants: Any, *, own_workspace: str | None
) -> str | None:
    """Why this app job must be refused, or None when it is the owner's call.

    Every check fails closed: a missing workspace id on either side, a
    different workspace, no ``owner`` in the room, two of them, or a
    phone leg named ``owner``.
    """
    meta = app_session_metadata(metadata)
    if meta is None:
        return "not_app"
    if not own_workspace or meta.get("workspace") != own_workspace:
        return "wrong_workspace"
    owners = [
        p
        for p in list(participants or [])
        if str(getattr(p, "identity", "") or "") == APP_IDENTITY
    ]
    if len(owners) != 1:
        return "no_owner"
    if _is_sip(owners[0]):
        return "sip_owner"
    return None


def is_app_session(
    metadata: str | None, participants: Any, *, own_workspace: str | None
) -> bool:
    """Whether this job is the owner's in-app call (see app_session_refusal)."""
    return (
        app_session_refusal(metadata, participants, own_workspace=own_workspace)
        is None
    )
