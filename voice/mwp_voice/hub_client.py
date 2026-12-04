"""WP66b: WorkPal's client for the Activepieces hub's MCP server.

The hub (Activepieces, Community Edition) serves each project as an MCP
server (docs/WP66A-HUB-CHECK-2026-12-03.md). This module speaks just
enough of MCP over Streamable HTTP to discover that project's tools:

* ``initialize``, then the ``notifications/initialized`` notice;
* ``tools/list``, following ``nextCursor`` pages;
* ``tools/call``, for WP67 to use behind its own read-only allowlist.
  Nothing in WP66b calls a tool.

Answers may come back as plain JSON or as a server-sent-event stream;
both are read. Every failure is a ``HubError`` with a ``kind`` and a
plain sentence an operator can act on.

What it never does:

* log, return or put the token in an error message;
* follow a redirect (the token would go with it);
* send the token over plain http, except to Railway's private network
  or this machine;
* read more than ``MAX_BYTES`` of any answer, or more than ``MAX_PAGES``
  pages of tools.

Tool names and descriptions are written by the hub's pieces: they are
data, never instructions.

Settings (worker only):

* ``MWP_HUB_READS=1``: the switch. Off by default.
* ``MWP_ACTIVEPIECES_MCP_URL``: the project's MCP address, for example
  ``https://<hub host>/mcp``.
* ``MWP_ACTIVEPIECES_MCP_TOKEN``: the project's MCP token.

The proof, on the worker::

    python -m mwp_voice.hub_client tools

prints the project's tool names, or one plain line saying what is wrong.
"""
from __future__ import annotations

import itertools
import json
import logging
import os
import sys
import time
from dataclasses import dataclass, field
from typing import Any, Mapping
from urllib.parse import urlsplit

logger = logging.getLogger("mwp_voice.hub_client")

FLAG = "MWP_HUB_READS"
URL_ENV = "MWP_ACTIVEPIECES_MCP_URL"
TOKEN_ENV = "MWP_ACTIVEPIECES_MCP_TOKEN"

PROTOCOL_VERSION = "2025-06-18"
# Versions whose Streamable HTTP rules this client follows.
SUPPORTED_VERSIONS = frozenset({"2025-06-18", "2025-03-26"})
CLIENT_INFO = {"name": "my-work-pal", "version": "1"}
TIMEOUT = 15            # seconds for one request
CONNECT_TIMEOUT = 5
MAX_BYTES = 4_000_000   # one answer
MAX_PAGES = 20          # tools/list pages
MAX_TOOLS = 2000

# Plain http is allowed only inside Railway's private network or on this
# machine; anywhere else the token would cross the internet in clear.
_PRIVATE_SUFFIXES = (".railway.internal",)
_LOCAL_HOSTS = {"localhost", "127.0.0.1", "::1"}


class HubError(Exception):
    """A hub failure. ``str()`` is a plain sentence, safe to log or show
    an operator: it never holds the token."""

    def __init__(self, kind: str, message: str) -> None:
        super().__init__(message)
        self.kind = kind


@dataclass(frozen=True)
class HubTool:
    name: str
    description: str = ""
    input_schema: Mapping[str, Any] = field(default_factory=dict)
    # MCP tool annotations (readOnlyHint, destructiveHint, ...), as the
    # hub sent them. Hints only: WP67 decides reads by its own allowlist.
    annotations: Mapping[str, Any] = field(default_factory=dict)


@dataclass(frozen=True)
class HubSettings:
    enabled: bool
    url: str
    token: str

    @property
    def configured(self) -> bool:
        return bool(self.url and self.token)


def settings(env: Mapping[str, str] | None = None) -> HubSettings:
    env = os.environ if env is None else env
    return HubSettings(
        enabled=str(env.get(FLAG, "")).strip() == "1",
        url=str(env.get(URL_ENV, "") or "").strip(),
        token=str(env.get(TOKEN_ENV, "") or "").strip(),
    )


def check_url(url: str) -> str:
    """The URL if it is safe to send the token to, else a HubError."""
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if not host or parts.scheme not in ("https", "http"):
        raise HubError("not_configured",
                       f"{URL_ENV} must be the hub's MCP address, like https://<hub host>/mcp.")
    if parts.username or parts.password:
        raise HubError("not_configured", f"{URL_ENV} must not carry a user name or password.")
    if parts.scheme == "http" and not (host in _LOCAL_HOSTS or host.endswith(_PRIVATE_SUFFIXES)):
        raise HubError("not_configured",
                       f"{URL_ENV} must use https (plain http only on Railway's private network).")
    return url


def _scrub(text: Any, token: str) -> str:
    clean = str(text or "")
    if token:
        clean = clean.replace(token, "[token]")
    return " ".join(clean.split())[:200]


class HubClient:
    """One MCP session with one hub project."""

    def __init__(self, url: str, token: str, *, http: Any = None,
                 timeout: float = TIMEOUT) -> None:
        if not str(token or "").strip():
            raise HubError("not_configured", f"{TOKEN_ENV} is not set on this service.")
        if not str(url or "").strip():
            raise HubError("not_configured", f"{URL_ENV} is not set on this service.")
        self._url = check_url(str(url).strip())
        self._token = str(token).strip()
        self._timeout = timeout
        if http is None:
            import requests

            http = requests.Session()
            # No ~/.netrc (it would replace the bearer header) and no
            # proxy from the environment (it would carry the token).
            http.trust_env = False
        self._http = http
        self._ids = itertools.count(1)
        self._session_id: str | None = None
        self._protocol: str | None = None
        self._ready = False
        self.server_info: Mapping[str, Any] = {}

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None, **kwargs: Any) -> "HubClient":
        s = settings(env)
        if not s.enabled:
            raise HubError("off", f"Hub reads are off ({FLAG} is not 1).")
        return cls(s.url, s.token, **kwargs)

    # -- transport ------------------------------------------------------------------------

    def _headers(self) -> dict[str, str]:
        headers = {
            "Authorization": f"Bearer {self._token}",
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        }
        if self._session_id:
            headers["Mcp-Session-Id"] = self._session_id
        if self._protocol:
            headers["MCP-Protocol-Version"] = self._protocol
        return headers

    def _post(self, message: Mapping[str, Any]) -> Any:
        import requests

        try:
            resp = self._http.post(
                self._url, data=json.dumps(message), headers=self._headers(),
                timeout=(CONNECT_TIMEOUT, self._timeout), allow_redirects=False, stream=True)
        except requests.Timeout:
            raise HubError("timeout", f"The hub did not answer within {self._timeout:g} seconds.") from None
        except requests.RequestException as exc:
            raise HubError("unreachable",
                           f"The hub could not be reached ({type(exc).__name__}). "
                           f"Check {URL_ENV} and that the hub is up.") from None
        try:
            return self._read(resp, message.get("id"))
        except (requests.RequestException, _Urllib3Error) as exc:
            if _stalled(exc):  # the body stopped part-way
                raise HubError("timeout",
                               f"The hub stopped answering within {self._timeout:g} seconds.") from None
            raise HubError("unreachable",
                           f"The hub dropped the connection ({type(exc).__name__}).") from None
        finally:
            resp.close()

    def _read(self, resp: Any, request_id: Any) -> Any:
        status = resp.status_code
        if 300 <= status < 400:
            raise HubError("protocol",
                           f"The hub answered with a redirect ({status}). Set {URL_ENV} to the "
                           "final address; WorkPal never follows a redirect with the token.")
        if status in (401, 403):
            raise HubError("unauthorized",
                           f"The hub refused the token ({status}). The project's MCP token may "
                           f"be wrong, expired or rotated; put the current one in {TOKEN_ENV}.")
        if status == 404 and self._session_id:
            # The spec's answer to a session the server has dropped.
            raise HubError("session_expired", "The hub ended the session.")
        if status == 404:
            raise HubError("protocol",
                           f"The hub has no MCP server at {URL_ENV} (404). Check the address "
                           "and that the project's MCP server is turned on.")
        if request_id is None:  # a notification: 202 Accepted, no body
            if status >= 400:
                raise HubError("server", f"The hub answered {status}.")
            return None
        kind = str(resp.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        if status >= 400 or kind != "text/event-stream":
            body = self._body(resp)
            if status >= 400:
                raise HubError("server", f"The hub answered {status}"
                               + (f": {_scrub(body[:300].decode('utf-8', 'replace'), self._token)}"
                                  if body else "."))
            message = self._json(body)
        else:
            message = self._from_stream(self._chunks(resp), request_id)
        session = resp.headers.get("Mcp-Session-Id")
        if session:
            self._session_id = session
        if not isinstance(message, Mapping) or message.get("id") != request_id:
            raise HubError("protocol", "The hub's answer did not match the request.")
        error = message.get("error")
        if error is not None:
            detail = error.get("message") if isinstance(error, Mapping) else error
            raise HubError("server", f"The hub reported an error: {_scrub(detail, self._token)}")
        result = message.get("result")
        if not isinstance(result, Mapping):
            raise HubError("protocol", "The hub's answer had no result.")
        return result

    def _chunks(self, resp: Any) -> Any:
        """The answer's bytes, within one total deadline and size cap.
        The read timeout alone only bounds the gap between bytes: a hub
        sending keep-alives could otherwise hold a live call open."""
        deadline = time.monotonic() + self._timeout
        size = 0
        for chunk in _arriving(resp):
            if time.monotonic() > deadline:
                raise HubError("timeout",
                               f"The hub did not finish answering within {self._timeout:g} seconds.")
            size += len(chunk)
            if size > MAX_BYTES:
                raise HubError("protocol", "The hub's answer was too large.")
            yield chunk

    def _body(self, resp: Any) -> bytes:
        return b"".join(self._chunks(resp))

    @staticmethod
    def _json(body: bytes) -> Any:
        try:
            return json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError):
            raise HubError("protocol", "The hub's answer was not JSON.") from None

    @staticmethod
    def _event(event: str, request_id: Any) -> Any:
        data = "\n".join(line[5:].lstrip(" ") for line in event.split("\n")
                         if line.startswith("data:"))
        if not data:
            return None
        try:
            message = json.loads(data)
        except ValueError:
            return None
        if isinstance(message, Mapping) and message.get("id") == request_id and (
                "result" in message or "error" in message):
            return message
        return None

    def _from_stream(self, chunks: Any, request_id: Any) -> Any:
        """The answer to ``request_id`` from a server-sent-event stream,
        read only until it arrives. Other messages on the stream
        (progress, logs) are skipped."""
        if isinstance(chunks, (bytes, bytearray)):
            chunks = [bytes(chunks)]
        buffer = ""
        for chunk in chunks:
            buffer += chunk.decode("utf-8", "replace").replace("\r\n", "\n")
            while "\n\n" in buffer:
                event, buffer = buffer.split("\n\n", 1)
                message = self._event(event, request_id)
                if message is not None:
                    return message
        message = self._event(buffer, request_id)
        if message is not None:
            return message
        raise HubError("protocol", "The hub's stream ended without an answer.")

    def _request(self, method: str, params: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        def send() -> Mapping[str, Any]:
            message: dict[str, Any] = {"jsonrpc": "2.0", "id": next(self._ids), "method": method}
            if params is not None:
                message["params"] = dict(params)
            return self._post(message)

        try:
            return send()
        except HubError as exc:
            if exc.kind != "session_expired" or method == "initialize":
                raise
        # The hub dropped the session: start a new one, once.
        logger.info("hub: session expired, starting a new one")
        self._ready = False
        self.connect()
        try:
            return send()
        except HubError as exc:
            if exc.kind == "session_expired":
                raise HubError("protocol", "The hub keeps ending the session.") from None
            raise

    def _notify(self, method: str) -> None:
        self._post({"jsonrpc": "2.0", "method": method})

    # -- MCP --------------------------------------------------------------------------------

    def connect(self) -> Mapping[str, Any]:
        """``initialize`` and the ``initialized`` notice; the server's info."""
        if self._ready:
            return self.server_info
        self._session_id, self._protocol = None, None
        result = self._request("initialize", {
            "protocolVersion": PROTOCOL_VERSION,
            "capabilities": {},
            "clientInfo": CLIENT_INFO,
        })
        version = str(result.get("protocolVersion") or "")
        if version not in SUPPORTED_VERSIONS:
            raise HubError("protocol",
                           f"The hub speaks MCP version '{_scrub(version, self._token)[:20]}', "
                           "which this client does not support.")
        capabilities = result.get("capabilities")
        if not isinstance(capabilities, Mapping) or "tools" not in capabilities:
            raise HubError("protocol", "The hub's MCP server offers no tools.")
        info = result.get("serverInfo")
        self._protocol = version  # sent on every later request
        self._notify("notifications/initialized")
        # Connected only once every step has passed: a failure part-way
        # means the next call starts over.
        self.server_info = dict(info) if isinstance(info, Mapping) else {}
        self._ready = True
        return self.server_info

    def list_tools(self) -> list[HubTool]:
        """Every tool the project offers, in the hub's order."""
        self.connect()
        tools: list[HubTool] = []
        cursor: str | None = None
        for _ in range(MAX_PAGES):
            result = self._request("tools/list", {"cursor": cursor} if cursor else {})
            page = result.get("tools")
            if page is None:
                page = []
            if not isinstance(page, list):
                raise HubError("protocol", "The hub's tool list was not a list.")
            for raw in page:
                tool = _tool(raw)
                if tool is not None:
                    tools.append(tool)
            if len(tools) > MAX_TOOLS:
                raise HubError("protocol", f"The hub offers more than {MAX_TOOLS} tools; "
                               "trim the project's MCP server.")
            cursor = result.get("nextCursor")
            if not cursor or not isinstance(cursor, str):
                return tools
        # A partial list is never returned: WP67 builds an allowlist on it.
        raise HubError("protocol", f"The hub's tool list ran past {MAX_PAGES} pages.")

    def call_tool(self, name: str, arguments: Mapping[str, Any] | None = None) -> Mapping[str, Any]:
        """One ``tools/call``. WP66b never calls this: WP67 does, behind
        its own read-only allowlist, and WP68 behind the approval gate."""
        self.connect()
        result = self._request("tools/call", {"name": str(name), "arguments": dict(arguments or {})})
        if result.get("isError"):
            raise HubError("tool", f"The hub's tool '{_scrub(name, self._token)}' reported an error.")
        return result

    def close(self) -> None:
        """End the session (best effort)."""
        if not self._session_id:
            return
        try:
            self._http.delete(self._url, headers=self._headers(),
                              timeout=(CONNECT_TIMEOUT, 5), allow_redirects=False)
        except Exception:  # noqa: BLE001 - ending a session is a courtesy
            pass
        self._session_id = None

    def __enter__(self) -> "HubClient":
        return self

    def __exit__(self, *_exc: Any) -> None:
        self.close()


try:
    from urllib3.exceptions import HTTPError as _Urllib3Error
except ImportError:  # pragma: no cover - urllib3 ships with requests
    class _Urllib3Error(Exception):
        pass


def _arriving(resp: Any) -> Any:
    """The body as it arrives: whatever bytes are there, not a full
    block, so a short stream event is seen at once."""
    read1 = getattr(getattr(resp, "raw", None), "read1", None)
    if not callable(read1):  # urllib3 1.x, or a test double
        yield from resp.iter_content(chunk_size=None)
        return
    while True:
        chunk = read1(65536, decode_content=True)
        if not chunk:
            return
        yield chunk


def _stalled(exc: BaseException) -> bool:
    """A read that timed out after the headers. ``requests`` reports it
    as a ConnectionError wrapping urllib3's ReadTimeoutError."""
    import requests

    if isinstance(exc, requests.Timeout):
        return True
    try:
        from urllib3.exceptions import ReadTimeoutError
    except ImportError:  # pragma: no cover - urllib3 ships with requests
        return False
    seen: set[int] = set()
    current: Any = exc
    while current is not None and id(current) not in seen:
        seen.add(id(current))
        if isinstance(current, ReadTimeoutError):
            return True
        if any(isinstance(a, ReadTimeoutError) for a in getattr(current, "args", ())):
            return True
        current = current.__cause__ or current.__context__
    return False


def _tool(raw: Any) -> HubTool | None:
    if not isinstance(raw, Mapping):
        return None
    name = raw.get("name")
    if not isinstance(name, str) or not name.strip() or len(name) > 200:
        return None
    schema = raw.get("inputSchema")
    notes = raw.get("annotations")
    return HubTool(
        name=name.strip(),
        description=str(raw.get("description") or "")[:2000],
        input_schema=dict(schema) if isinstance(schema, Mapping) else {},
        annotations=dict(notes) if isinstance(notes, Mapping) else {},
    )


_LAST: dict[str, Any] = {}


def discover(env: Mapping[str, str] | None = None, **kwargs: Any) -> list[HubTool]:
    """The project's tools, from the worker's settings. Logs counts only.

    Blocking (``requests``): from the LiveKit event loop, call it through
    ``asyncio.to_thread``."""
    try:
        with HubClient.from_env(env, **kwargs) as client:
            tools = client.list_tools()
    except HubError as exc:
        _LAST.update(at=time.time(), tools=None, error=exc.kind)
        raise
    _LAST.update(at=time.time(), tools=len(tools), error=None)
    logger.info("hub: %s tool(s) discovered", len(tools))
    return tools


def status(env: Mapping[str, str] | None = None) -> dict[str, Any]:
    """For readiness and doctor, without a network call: whether the
    hub is switched on and set up, and how the last discovery went in
    this process (tool count, or the kind of error). Never the token."""
    s = settings(env)
    url_ok = True
    if s.url:
        try:
            check_url(s.url)
        except HubError:
            url_ok = False
    return {
        "enabled": s.enabled,
        "configured": s.configured and url_ok,
        "last_checked": _LAST.get("at"),
        "tools": _LAST.get("tools"),
        "error": _LAST.get("error"),
    }


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if args != ["tools"]:
        print("usage: python -m mwp_voice.hub_client tools")
        return 2
    try:
        tools = discover()
    except HubError as exc:
        print(f"Hub: {exc}")
        return 1
    if not tools:
        print("Hub: 0 tools. The project's MCP server answered but offers nothing: "
              "add the connected pieces' actions to it in the hub.")
        return 1
    print(f"Hub: {len(tools)} tool(s).")
    for tool in tools:
        print(f"- {tool.name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
