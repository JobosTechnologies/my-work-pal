"""WP66b — the hub client, against a fake MCP server over real HTTP.

* discovery: initialize, the initialized notice, tools/list across pages,
  the session id and protocol version sent back on every later request;
* answers as plain JSON or as a server-sent-event stream (with other
  messages on the stream skipped);
* errors in plain words: wrong token, no MCP server, hub down, a slow
  hub, a redirect (never followed), a JSON-RPC error, a huge answer;
* the token never appears in an error, and never goes over plain http
  outside Railway's private network;
* the switch: off unless MWP_HUB_READS=1; the proof command.
"""
from __future__ import annotations

import json
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
for sub in ("voice", "shared/scripts"):
    if str(ROOT / sub) not in sys.path:
        sys.path.insert(0, str(ROOT / sub))

from mwp_voice import hub_client as hc  # noqa: E402

TOKEN = "tok-" + "s3cr3t-value"

TOOLS = [
    {"name": "gmail_search_mail", "description": "Search mail.",
     "inputSchema": {"type": "object", "properties": {"q": {"type": "string"}}},
     "annotations": {"readOnlyHint": True}},
    {"name": "quickbooks_create_invoice", "description": "Create an invoice.",
     "inputSchema": {"type": "object"}},
    {"name": "hubspot_find_contact", "description": "Find a contact."},
]


class FakeHub:
    """A minimal MCP Streamable-HTTP server."""

    def __init__(self, *, mode="json", page_size=2, status=None, delay=0.0,
                 redirect=False, rpc_error=False, huge=False, no_tools=False,
                 hold=0.0, drip=0.0, stall=0.0, expire_once=False, version="2025-06-18",
                 tools_value=None, tools=None, call_text=None):
        self.mode, self.page_size, self.status, self.delay = mode, page_size, status, delay
        self.redirect, self.rpc_error, self.huge, self.no_tools = redirect, rpc_error, huge, no_tools
        self.hold, self.drip, self.stall = hold, drip, stall
        self.expire_once, self.version, self.tools_value = expire_once, version, tools_value
        self.tools = TOOLS if tools is None else tools
        self.sessions = 0
        self.call_text = call_text
        self.requests: list[dict] = []
        hub = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_a):
                pass

            def do_DELETE(self):
                hub.requests.append({"method": "DELETE", "headers": dict(self.headers)})
                self.send_response(204)
                self.end_headers()

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) or b"{}")
                hub.requests.append({"body": body, "headers": dict(self.headers)})
                if hub.delay:
                    time.sleep(hub.delay)
                if hub.redirect:
                    self.send_response(307)
                    self.send_header("Location", "https://elsewhere.example/mcp")
                    self.end_headers()
                    return
                if self.headers.get("Authorization") != f"Bearer {TOKEN}":
                    self._send(401, {"error": f"Invalid or expired access token {TOKEN}"})
                    return
                if hub.status:
                    self._send(hub.status, {"error": "nope"})
                    return
                if (hub.expire_once and body.get("method") == "tools/list"
                        and self.headers.get("Mcp-Session-Id") == "sess-1"):
                    hub.expire_once = False
                    self._send(404, {"error": "session not found"})
                    return
                if "id" not in body:
                    self.send_response(202)
                    self.end_headers()
                    return
                self._answer(body)

            def _answer(self, body):
                method, rid = body.get("method"), body.get("id")
                if hub.rpc_error and method == "tools/list":
                    self._rpc({"jsonrpc": "2.0", "id": rid,
                               "error": {"code": -32603, "message": f"boom {TOKEN}"}})
                    return
                if method == "initialize":
                    caps = {} if hub.no_tools else {"tools": {"listChanged": False}}
                    hub.sessions += 1
                    self._rpc({"jsonrpc": "2.0", "id": rid, "result": {
                        "protocolVersion": hub.version, "capabilities": caps,
                        "serverInfo": {"name": "Activepieces", "version": "0.82.0"}}},
                        session=f"sess-{hub.sessions}")
                    return
                if method == "tools/list":
                    start = int((body.get("params") or {}).get("cursor") or 0)
                    page = hub.tools[start:start + hub.page_size]
                    result = {"tools": page if hub.tools_value is None else hub.tools_value}
                    if start + hub.page_size < len(hub.tools):
                        result["nextCursor"] = str(start + hub.page_size)
                    if hub.huge:
                        result["padding"] = "x" * (hc.MAX_BYTES + 10)
                    self._rpc({"jsonrpc": "2.0", "id": rid, "result": result})
                    return
                if method == "tools/call":
                    self._rpc({"jsonrpc": "2.0", "id": rid, "result": {
                        "content": [{"type": "text", "text": hub.call_text or "ok"}],
                        "isError": False}})
                    return
                self._rpc({"jsonrpc": "2.0", "id": rid,
                           "error": {"code": -32601, "message": "unknown"}})

            def _rpc(self, message, session=None):
                if hub.mode == "sse" and (hub.hold or hub.drip or hub.stall) and "tools" in str(message):
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.end_headers()
                    if hub.stall:  # headers, then silence
                        self.wfile.write(b": hello\n\n")
                        self.wfile.flush()
                        time.sleep(hub.stall)
                        return
                    end = time.monotonic() + hub.drip
                    while time.monotonic() < end:  # keep-alives, never the answer
                        self.wfile.write(b": ping\n\n")
                        self.wfile.flush()
                        time.sleep(0.05)
                    self.wfile.write(f"data: {json.dumps(message)}\n\n".encode())
                    self.wfile.flush()
                    time.sleep(hub.hold)  # the stream stays open after the answer
                    return
                if hub.mode == "sse":
                    noise = {"jsonrpc": "2.0", "method": "notifications/progress",
                             "params": {"progress": 1}}
                    raw = (f"event: message\ndata: {json.dumps(noise)}\n\n"
                           f"event: message\ndata: {json.dumps(message)}\n\n").encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                else:
                    raw = json.dumps(message).encode()
                    self.send_response(200)
                    self.send_header("Content-Type", "application/json")
                if session:
                    self.send_header("Mcp-Session-Id", session)
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _send(self, status, payload):
                raw = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}/mcp"

    def stop(self):
        self.server.shutdown()
        self.server.server_close()

    def bodies(self):
        return [r["body"] for r in self.requests if "body" in r]


@pytest.fixture()
def hub(request):
    made = []

    def make(**kwargs):
        fake = FakeHub(**kwargs)
        made.append(fake)
        return fake

    yield make
    for fake in made:
        fake.stop()


def _env(url, token=TOKEN):
    return {hc.FLAG: "1", hc.URL_ENV: url, hc.TOKEN_ENV: token}


# -- discovery ---------------------------------------------------------------------------------


@pytest.mark.parametrize("mode", ["json", "sse"])
def test_discovers_every_tool_across_pages(hub, mode):
    fake = hub(mode=mode)
    tools = hc.discover(_env(fake.url))
    assert [t.name for t in tools] == [t["name"] for t in TOOLS]
    assert tools[0].annotations == {"readOnlyHint": True}
    assert tools[0].input_schema["properties"]["q"]["type"] == "string"
    methods = [b.get("method") for b in fake.bodies()]
    assert methods == ["initialize", "notifications/initialized", "tools/list", "tools/list"]
    assert fake.bodies()[3]["params"] == {"cursor": "2"}


def test_session_and_protocol_ride_every_later_request(hub):
    fake = hub()
    hc.discover(_env(fake.url))
    posts = [r for r in fake.requests if "body" in r]
    assert "Mcp-Session-Id" not in posts[0]["headers"]
    for later in posts[1:]:
        assert later["headers"]["Mcp-Session-Id"] == "sess-1"
        assert later["headers"]["MCP-Protocol-Version"] == "2025-06-18"
        assert "text/event-stream" in later["headers"]["Accept"]
    # The session is ended when discovery is done.
    assert fake.requests[-1].get("method") == "DELETE"


def test_call_tool_is_there_for_wp67(hub):
    fake = hub()
    with hc.HubClient(fake.url, TOKEN) as client:
        out = client.call_tool("gmail_search_mail", {"q": "invoice"})
    assert out["content"][0]["text"] == "ok"
    call = [b for b in fake.bodies() if b.get("method") == "tools/call"][0]
    assert call["params"] == {"name": "gmail_search_mail", "arguments": {"q": "invoice"}}


def test_bad_tool_entries_are_dropped(hub):
    assert hc._tool({"name": ""}) is None
    assert hc._tool({"description": "no name"}) is None
    assert hc._tool("nope") is None
    assert hc._tool({"name": "x" * 201}) is None
    assert hc._tool({"name": " ok ", "inputSchema": "bad"}).input_schema == {}


# -- errors in plain words -----------------------------------------------------------------


def _error(env, **kwargs):
    with pytest.raises(hc.HubError) as caught:
        hc.discover(env, **kwargs)
    return caught.value


def test_a_wrong_token_says_so_and_never_shows_a_token(hub):
    fake = hub()
    err = _error(_env(fake.url, token="wrong-token-value"))
    assert err.kind == "unauthorized" and hc.TOKEN_ENV in str(err)
    assert "wrong-token-value" not in str(err) and TOKEN not in str(err)


def test_a_server_error_never_echoes_the_token(hub):
    fake = hub(rpc_error=True)
    err = _error(_env(fake.url))
    assert err.kind == "server" and TOKEN not in str(err) and "[token]" in str(err)


def test_no_mcp_server_and_no_tools(hub):
    err = _error(_env(hub(status=404).url))
    assert err.kind == "protocol" and "turned on" in str(err)
    err = _error(_env(hub(no_tools=True).url))
    assert "no tools" in str(err)


def test_a_redirect_is_never_followed(hub):
    fake = hub(redirect=True)
    err = _error(_env(fake.url))
    assert err.kind == "protocol" and "redirect" in str(err)
    assert len(fake.requests) == 1


def test_a_slow_hub_times_out(hub):
    fake = hub(delay=1.5)
    with pytest.raises(hc.HubError) as caught:
        with hc.HubClient(fake.url, TOKEN, timeout=0.3) as client:
            client.list_tools()
    assert caught.value.kind == "timeout"


def test_a_hub_that_is_down(hub):
    fake = hub()
    url = fake.url
    fake.stop()
    err = _error(_env(url))
    assert err.kind == "unreachable" and hc.URL_ENV in str(err)


def test_a_huge_answer_is_refused(hub):
    err = _error(_env(hub(huge=True).url))
    assert "too large" in str(err)


def test_a_stream_without_the_answer():
    client = hc.HubClient("https://hub.example/mcp", TOKEN, http=object())
    with pytest.raises(hc.HubError):
        client._from_stream(b"data: {\"jsonrpc\":\"2.0\",\"id\":9,\"result\":{}}\n\n", 1)


# -- settings ---------------------------------------------------------------------------------


def test_off_unless_switched_on():
    err = _error({hc.URL_ENV: "https://hub.example/mcp", hc.TOKEN_ENV: TOKEN})
    assert err.kind == "off"
    assert not hc.settings({}).enabled and not hc.settings({}).configured


def test_missing_settings_say_which_variable():
    assert hc.URL_ENV in str(_error({hc.FLAG: "1", hc.TOKEN_ENV: TOKEN}))
    assert hc.TOKEN_ENV in str(_error({hc.FLAG: "1", hc.URL_ENV: "https://hub.example/mcp"}))


@pytest.mark.parametrize("url", [
    "http://connector-hub-production.up.railway.app/mcp",   # clear text on the internet
    "ftp://hub.example/mcp",
    "https://user:pw@hub.example/mcp",
    "not a url",
])
def test_the_token_never_goes_somewhere_unsafe(url):
    with pytest.raises(hc.HubError) as caught:
        hc.HubClient(url, TOKEN, http=object())
    assert caught.value.kind == "not_configured" and TOKEN not in str(caught.value)


@pytest.mark.parametrize("url", [
    "https://connector-hub-production.up.railway.app/mcp",
    "http://connector-hub.railway.internal:8080/mcp",
    "http://127.0.0.1:9/mcp",
])
def test_safe_addresses_are_accepted(url):
    assert hc.check_url(url) == url


# -- the proof command --------------------------------------------------------------------


def test_the_proof_command_lists_names_only(hub, monkeypatch, capsys):
    fake = hub()
    for key, value in _env(fake.url).items():
        monkeypatch.setenv(key, value)
    assert hc.main(["tools"]) == 0
    out = capsys.readouterr().out
    assert "Hub: 3 tool(s)." in out and "- quickbooks_create_invoice" in out
    assert TOKEN not in out and "Create an invoice" not in out
    # Nothing was run on the hub: discovery only.
    assert not any(b.get("method") == "tools/call" for b in fake.bodies())


def test_the_proof_command_explains_a_failure(monkeypatch, capsys):
    monkeypatch.delenv(hc.FLAG, raising=False)
    assert hc.main(["tools"]) == 1
    assert "MWP_HUB_READS" in capsys.readouterr().out
    assert hc.main([]) == 2


def test_logs_carry_no_token(hub, caplog):
    fake = hub()
    caplog.set_level("DEBUG")
    hc.discover(_env(fake.url))
    assert TOKEN not in caplog.text and "3 tool(s)" in caplog.text


# -- review fixes: deadlines, open streams, expired sessions, versions ------------------


def test_an_answer_on_a_stream_that_stays_open_returns_at_once(hub):
    fake = hub(mode="sse", hold=3.0)
    began = time.monotonic()
    with hc.HubClient(fake.url, TOKEN, timeout=1.0) as client:
        tools = client.list_tools()
    assert len(tools) == 3 and time.monotonic() - began < 2.5


def test_keep_alives_cannot_hold_a_call_past_the_deadline(hub):
    fake = hub(mode="sse", drip=3.0)
    began = time.monotonic()
    with pytest.raises(hc.HubError) as caught:
        with hc.HubClient(fake.url, TOKEN, timeout=0.6) as client:
            client.list_tools()
    assert caught.value.kind == "timeout" and time.monotonic() - began < 2.0


def test_a_body_that_stalls_is_a_timeout_not_a_dropped_line(hub):
    fake = hub(mode="sse", stall=2.0)
    with pytest.raises(hc.HubError) as caught:
        with hc.HubClient(fake.url, TOKEN, timeout=0.4) as client:
            client.list_tools()
    assert caught.value.kind == "timeout"


def test_an_expired_session_starts_a_new_one_once(hub):
    fake = hub(expire_once=True)
    tools = hc.discover(_env(fake.url))
    assert len(tools) == 3 and fake.sessions == 2
    methods = [b.get("method") for b in fake.bodies()]
    assert methods.count("initialize") == 2


def test_an_unknown_protocol_version_is_refused(hub):
    err = _error(_env(hub(version="1999-01-01").url))
    assert err.kind == "protocol" and "version" in str(err)


def test_a_failed_handshake_is_retried_next_time(hub):
    fake = hub(no_tools=True)
    client = hc.HubClient(fake.url, TOKEN)
    for _ in range(2):
        with pytest.raises(hc.HubError):
            client.list_tools()
    assert [b.get("method") for b in fake.bodies()].count("initialize") == 2


def test_a_malformed_or_endless_tool_list_is_refused_not_cut(hub, monkeypatch):
    assert "not a list" in str(_error(_env(hub(tools_value=7).url)))
    monkeypatch.setattr(hc, "MAX_PAGES", 1)
    assert "pages" in str(_error(_env(hub().url)))
    monkeypatch.setattr(hc, "MAX_PAGES", 20)
    monkeypatch.setattr(hc, "MAX_TOOLS", 2)
    assert "more than 2" in str(_error(_env(hub(page_size=5).url)))


def test_zero_tools_is_a_failed_proof(hub, monkeypatch, capsys):
    fake = hub(tools=[])
    for key, value in _env(fake.url).items():
        monkeypatch.setenv(key, value)
    assert hc.main(["tools"]) == 1
    assert "0 tools" in capsys.readouterr().out


def test_status_reports_without_a_network_call(hub):
    fake = hub()
    env = _env(fake.url)
    hc.discover(env)
    s = hc.status(env)
    assert s["enabled"] and s["configured"] and s["tools"] == 3 and s["error"] is None
    assert TOKEN not in str(s)
    fake.stop()
    with pytest.raises(hc.HubError):
        hc.discover(env)
    assert hc.status(env)["error"] == "unreachable" and hc.status(env)["tools"] is None
    assert not hc.status({hc.FLAG: "1", hc.TOKEN_ENV: TOKEN,
                          hc.URL_ENV: "http://hub.example/mcp"})["configured"]


def test_the_environment_cannot_reroute_the_token():
    client = hc.HubClient("https://hub.example/mcp", TOKEN)
    assert client._http.trust_env is False


def test_a_compressed_answer_is_read():
    import gzip

    class Handler(BaseHTTPRequestHandler):
        def log_message(self, *_a):
            pass

        def do_POST(self):
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            if "id" not in body:
                self.send_response(202)
                self.end_headers()
                return
            result = ({"protocolVersion": "2025-06-18", "capabilities": {"tools": {}}}
                      if body["method"] == "initialize" else {"tools": [{"name": "sheets_read"}]})
            raw = gzip.compress(json.dumps({"jsonrpc": "2.0", "id": body["id"],
                                            "result": result}).encode())
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Encoding", "gzip")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            self.wfile.write(raw)

    server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        client = hc.HubClient(f"http://127.0.0.1:{server.server_address[1]}/mcp", TOKEN)
        assert [t.name for t in client.list_tools()] == ["sheets_read"]
    finally:
        server.shutdown()
        server.server_close()
