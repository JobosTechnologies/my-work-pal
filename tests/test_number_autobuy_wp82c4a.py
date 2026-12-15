"""WP82c-4a: buying pool numbers automatically, failing closed.

Fakes stand in for LiveKit; no live call is made. Fictional 555-01xx numbers.
"""
from __future__ import annotations

import base64
import io
import json
import sys
import time
import urllib.error
from pathlib import Path

import pytest

for _p in (Path(__file__).resolve().parents[1] / "voice",):
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from mwp_voice import number_autobuy as ab  # noqa: E402
from mwp_voice.number_pool import NumberPool  # noqa: E402

N1, N2, N3 = "+16095550111", "+16095550112", "+16095550113"
PILOT = "+16095550100"
DAY = 86400.0


class Clock:
    def __init__(self, t: float = 1_800_000_000.0) -> None:
        self.t = t

    def __call__(self) -> float:
        return self.t


class FakeNumbers:
    def __init__(self, *, held=None, found=None, fail=None, buy_fail=None):
        self.held_list = list(held or [])
        self.found = list(found if found is not None else [N1, N2, N3])
        self.fail = fail          # LiveKitError raised by held()/search()
        self.buy_fail = buy_fail  # LiveKitError raised by purchase()
        self.bought: list[str] = []
        self.calls: list[str] = []

    def held(self):
        self.calls.append("held")
        if self.fail:
            raise self.fail
        return list(self.held_list)

    def search(self, *, limit: int = 5):
        self.calls.append("search")
        if self.fail:
            raise self.fail
        return list(self.found)

    def purchase(self, number):
        self.calls.append("purchase")
        if self.buy_fail:
            raise self.buy_fail
        self.bought.append(number)
        self.held_list.append(number)
        return number


def _env(tmp_path, **extra):
    env = {"MWP_NUMBER_AUTOBUY": "1", "MWP_MULTI_BUSINESS": "1",
           "MWP_NUMBER_POOL": str(tmp_path / "pool.json"),
           "MWP_NUMBER_AUTOBUY_TOTAL": "10"}
    env.update(extra)
    return env


def _pool(tmp_path, clock, *, waiting=1, free=()):
    pool = NumberPool(tmp_path / "pool.json", clock=clock)
    pool.add(list(free))
    for i in range(waiting):
        pool.add_waiting(f"biz-{i}", f"acct-{i}", f"owner{i}@example.com")
    return pool


class Alerts(list):
    def __call__(self, kind, counts):
        self.append((kind, dict(counts)))


def test_it_is_off_unless_all_three_switches_are_on(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums = FakeNumbers()
    for missing in ("MWP_NUMBER_AUTOBUY", "MWP_MULTI_BUSINESS", "MWP_NUMBER_POOL"):
        env = _env(tmp_path)
        env.pop(missing)
        assert ab.tick(pool, env, numbers=nums, clock=clock)["action"] == "off"
    assert nums.calls == []


def test_the_total_cap_defaults_to_zero_and_support_hears_once_a_day(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    env = _env(tmp_path)
    env.pop("MWP_NUMBER_AUTOBUY_TOTAL")
    nums, alerts = FakeNumbers(), Alerts()
    for _ in range(3):
        assert ab.tick(pool, env, numbers=nums, alert=alerts, clock=clock)["action"] == "total_cap"
    assert nums.calls == [] and [a[0] for a in alerts] == ["total_cap"]
    assert "phone" not in json.dumps(alerts) and "+1" not in json.dumps(alerts)


@pytest.mark.parametrize("bad", ["-3", "lots", "2.5"])
def test_a_bad_cap_value_means_zero(tmp_path, bad):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums = FakeNumbers()
    r = ab.tick(pool, _env(tmp_path, MWP_NUMBER_AUTOBUY_TOTAL=bad), numbers=nums, clock=clock)
    assert r["action"] == "total_cap" and "purchase" not in nums.calls


def test_one_number_is_bought_for_a_waiting_business_and_lands_in_the_pool(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock, waiting=2)
    nums = FakeNumbers()
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "bought"
    assert nums.bought == [N1]  # one per tick, even with two waiting
    assert pool.entries()[N1] == {"state": "free", "source": "autobuy"}
    state = json.loads((tmp_path / "pool.json.autobuy").read_text())
    assert state["bought_total"] == 1 and "ordering" not in state
    # The pool file never carries the auto-buy state, and pool writes keep it.
    assert "bought_total" not in (tmp_path / "pool.json").read_text()
    pool.add_waiting("biz-9", "acct-9", "o9@example.com")
    assert json.loads((tmp_path / "pool.json.autobuy").read_text())["bought_total"] == 1


def test_nothing_is_bought_when_nobody_waits_or_a_number_is_free(tmp_path):
    clock = Clock()
    nums = FakeNumbers()
    pool = _pool(tmp_path, clock, waiting=0)
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "none_needed"
    sub = tmp_path / "b"
    sub.mkdir()
    pool = _pool(sub, clock, waiting=1, free=[N3])
    assert ab.tick(pool, _env(sub), numbers=nums, clock=clock)["action"] == "none_needed"
    assert nums.calls == []


def test_the_daily_cap_holds_and_resets_on_the_next_utc_day(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock, waiting=5)
    env = _env(tmp_path, MWP_NUMBER_AUTOBUY_PER_DAY="2")
    nums = FakeNumbers(found=[N1, N2, N3])
    assert ab.tick(pool, env, numbers=nums, clock=clock)["action"] == "bought"
    assert ab.tick(pool, env, numbers=nums, clock=clock)["action"] == "bought"
    assert ab.tick(pool, env, numbers=nums, clock=clock)["action"] == "day_cap"
    clock.t += DAY
    assert ab.tick(pool, env, numbers=nums, clock=clock)["action"] == "bought"
    assert nums.bought == [N1, N2, N3]


def test_the_project_cap_is_counted_at_livekit(tmp_path):
    """A lost state file or a second replica can't overspend."""
    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums, alerts = FakeNumbers(held=[PILOT, N2]), Alerts()
    env = _env(tmp_path, MWP_NUMBER_AUTOBUY_PROJECT_MAX="2")
    assert ab.tick(pool, env, numbers=nums, alert=alerts, clock=clock)["action"] == "project_cap"
    assert "purchase" not in nums.calls and alerts[0][0] == "project_cap"


def test_a_number_the_project_already_holds_is_never_bought_or_taken(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums = FakeNumbers(held=[PILOT], found=[PILOT, N1])
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "bought"
    assert nums.bought == [N1] and PILOT not in pool.entries()


def test_a_missing_pool_file_buys_nothing(tmp_path):
    clock = Clock()
    pool = NumberPool(tmp_path / "pool.json", clock=clock)
    nums = FakeNumbers()
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "no_pool_file"
    assert nums.calls == []


def test_an_unreadable_state_file_buys_nothing(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    (tmp_path / "pool.json.autobuy").write_text("{broken", encoding="utf-8")
    nums, alerts = FakeNumbers(), Alerts()
    assert ab.tick(pool, _env(tmp_path), numbers=nums, alert=alerts,
                   clock=clock)["action"] == "state_unreadable"
    assert nums.calls == [] and alerts[0][0] == "state_unreadable"


def test_a_crash_after_the_purchase_is_settled_by_adopting_that_exact_number(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums = FakeNumbers()

    real_add = pool.add

    def crash(*a, **k):
        raise RuntimeError("worker died")

    pool.add = crash
    with pytest.raises(RuntimeError):
        ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)
    state = json.loads((tmp_path / "pool.json.autobuy").read_text())
    assert state["ordering"]["number"] == N1 and nums.bought == [N1]
    pool.add = real_add
    clock.t += 300
    nums.held_list.append(PILOT)  # the pilot's hand-made line is listed too
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "bought"
    assert set(pool.entries()) == {N1}  # never the pilot's line
    assert nums.bought == [N1]          # no second purchase
    assert "ordering" not in json.loads((tmp_path / "pool.json.autobuy").read_text())


def test_an_order_livekit_never_lists_is_dropped_after_the_grace_period(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    state = ab.AutobuyState(pool.path, clock=clock)
    state.write({"ordering": {"number": N2, "attempt": "a1", "at": clock.t},
                 "bought_total": 1})
    nums = FakeNumbers(held=[PILOT, N3])  # unknown project numbers: never adopted
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "order_pending"
    clock.t += ab.ORDER_GRACE_SECONDS + 1
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "order_dropped"
    assert pool.entries() == {} and "purchase" not in nums.calls


def test_an_order_in_flight_blocks_a_second_buyer(tmp_path):
    """Another process's order: this tick settles, never buys."""
    clock = Clock()
    pool = _pool(tmp_path, clock, waiting=3)
    ab.AutobuyState(pool.path, clock=clock).write(
        {"ordering": {"number": N2, "attempt": "other", "at": clock.t}})
    nums = FakeNumbers(held=[])
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "order_pending"
    assert "purchase" not in nums.calls and "search" not in nums.calls


def test_listing_failure_with_an_order_adopts_and_buys_nothing(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    ab.AutobuyState(pool.path, clock=clock).write(
        {"ordering": {"number": N1, "attempt": "a1", "at": clock.t - 9999}})
    nums = FakeNumbers(fail=ab.LiveKitError("http", 503))
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "paused"
    assert pool.entries() == {}
    assert json.loads((tmp_path / "pool.json.autobuy").read_text())["ordering"]["number"] == N1


def test_a_livekit_error_pauses_for_an_hour_and_emails_once_a_day(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums, alerts = FakeNumbers(fail=ab.LiveKitError("http", 403)), Alerts()
    env = _env(tmp_path)
    assert ab.tick(pool, env, numbers=nums, alert=alerts, clock=clock)["action"] == "paused"
    calls = len(nums.calls)
    clock.t += 600
    assert ab.tick(pool, env, numbers=nums, alert=alerts, clock=clock)["action"] == "paused"
    assert len(nums.calls) == calls  # no LiveKit call while paused
    clock.t += ab.PAUSE_SECONDS
    ab.tick(pool, env, numbers=nums, alert=alerts, clock=clock)
    assert [a[0] for a in alerts] == ["sign_in"]


def test_a_failed_purchase_uses_its_slot_and_is_never_retried_in_the_tick(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums = FakeNumbers(buy_fail=ab.LiveKitError("TimeoutError"))
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "paused"
    assert nums.calls.count("purchase") == 1
    state = json.loads((tmp_path / "pool.json.autobuy").read_text())
    assert state["bought_total"] == 1 and state["ordering"]["number"] == N1


def test_support_hears_at_80_percent_of_the_total_cap(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock, waiting=5)
    nums, alerts = FakeNumbers(), Alerts()
    env = _env(tmp_path, MWP_NUMBER_AUTOBUY_TOTAL="2")
    ab.tick(pool, env, numbers=nums, alert=alerts, clock=clock)
    assert alerts == []
    ab.tick(pool, env, numbers=nums, alert=alerts, clock=clock)
    assert [a[0] for a in alerts] == ["near_total_cap"]


def test_the_dry_run_signs_nothing_and_calls_nothing(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock, waiting=2)

    class Explodes:
        def __getattr__(self, name):
            raise AssertionError("dry run touched LiveKit")

    r = ab.tick(pool, _env(tmp_path), numbers=Explodes(), clock=clock, dry_run=True)
    assert r["would_buy"] == 1 and r["waiting"] == 2 and r["free"] == 0
    assert not (tmp_path / "pool.json.autobuy").exists()


def _jwt_claims(token: str) -> dict:
    body = token.split(".")[1]
    return json.loads(base64.urlsafe_b64decode(body + "=" * (-len(body) % 4)))


class _Reply:
    def __init__(self, data):
        self._data = json.dumps(data).encode()

    def read(self):
        return self._data

    def __enter__(self):
        return self

    def __exit__(self, *a):
        return False


def test_the_livekit_client_signs_a_short_sip_admin_token_only():
    seen = []

    def opener(request, timeout):
        seen.append(request)
        return _Reply({"items": [{"e164_format": N1, "status": "PHONE_NUMBER_STATUS_ACTIVE"},
                                 {"e164_format": N2, "status": "PHONE_NUMBER_STATUS_RELEASED"}]})

    client = ab.LiveKitNumbers({"LIVEKIT_URL": "wss://example.livekit.cloud",
                                "LIVEKIT_API_KEY": "key", "LIVEKIT_API_SECRET": "s" * 32},
                               opener=opener)
    assert client.held() == [N1]  # a released number isn't held
    req = seen[0]
    assert req.full_url == ("https://example.livekit.cloud/twirp/"
                            "livekit.PhoneNumberService/ListPhoneNumbers")
    claims = _jwt_claims(req.get_header("Authorization").split(" ", 1)[1])
    assert claims["sip"] == {"admin": True} or claims["sip"].get("admin") is True
    assert "video" not in claims
    assert claims["exp"] - claims["nbf"] <= 60


def test_an_http_error_carries_the_status_never_the_body():
    def opener(request, timeout):
        raise urllib.error.HTTPError(request.full_url, 403, "no",
                                     {}, io.BytesIO(b'{"msg": "+16095550111 denied"}'))

    client = ab.LiveKitNumbers({"LIVEKIT_URL": "wss://example.livekit.cloud",
                                "LIVEKIT_API_KEY": "key", "LIVEKIT_API_SECRET": "s" * 32},
                               opener=opener)
    with pytest.raises(ab.LiveKitError) as err:
        client.search()
    assert err.value.status == 403 and "555" not in str(err.value)


def test_the_five_minute_fill_buys_then_hands_the_number_over(tmp_path, monkeypatch):
    """The real wiring: start_waiting_fill runs the tick before the fill."""
    from mwp_voice import workspace_api

    clock = Clock()
    pool = _pool(tmp_path, clock)
    nums = FakeNumbers()
    monkeypatch.setattr(ab, "LiveKitNumbers", lambda env=None: nums)
    order = []

    class Prov:
        _number_pool = pool

        def fill_waiting(self, env=None):
            order.append(("fill", N1 in pool.entries()))

    stop = workspace_api.start_waiting_fill(Prov(), env=_env(tmp_path), interval=0.01)
    try:
        deadline = time.time() + 5
        while not order and time.time() < deadline:
            time.sleep(0.01)
    finally:
        stop.set()
    assert order and order[0] == ("fill", True)
    assert nums.bought == [N1]


def test_every_support_email_formats_with_counts_only():
    from mwp_voice import support_alert

    sent = []

    def opener(request, timeout):
        sent.append(json.loads(request.data))
        return _Reply({})

    class _Ok(_Reply):
        status = 200

    def ok_opener(request, timeout):
        sent.append(json.loads(request.data))
        return _Ok({})

    for kind in ("total_cap", "near_total_cap", "project_cap", "sign_in",
                 "livekit_error", "state_unreadable", "order_dropped"):
        assert support_alert.send_autobuy_alert(
            kind, {"bought": 2, "cap": 3}, env={"RESEND_API_KEY": "k"}, opener=ok_opener)
    assert len(sent) == 7
    assert all("+1" not in m["text"] and "{" not in m["text"] for m in sent)


def _claim_fails(pool, business_id):
    """The fill's carrier claim failed: the number stays claiming for the
    business, and the business stays on the waiting list."""
    raw = json.loads(pool.path.read_text())
    for _n, entry in raw["numbers"].items():
        if entry.get("state") == "free":
            entry.update(state="claiming", business_id=business_id)
            break
    pool.path.write_text(json.dumps(raw))


def test_a_failing_hand_over_never_buys_a_number_every_pass(tmp_path):
    """Security blocker: one waiting business whose claim keeps failing."""
    clock = Clock()
    pool = _pool(tmp_path, clock, waiting=1)
    nums = FakeNumbers()
    for _ in range(4):
        ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)
        _claim_fails(pool, "biz-0")
        clock.t += 300
    assert nums.bought == [N1]
    assert ab.need(pool) == (0, 0)


def test_the_need_is_rechecked_just_before_ordering(tmp_path):
    """A second process handed a number over while this one searched."""
    clock = Clock()
    pool = _pool(tmp_path, clock, waiting=1)

    class SlowSearch(FakeNumbers):
        def search(self, *, limit: int = 5):
            found = super().search(limit=limit)
            pool.add([N3])  # the other process's number lands meanwhile
            return found

    nums = SlowSearch(found=[N1])
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "none_needed"
    assert nums.bought == []
    state = ab.AutobuyState(pool.path, clock=clock).read()
    assert not state.get("bought_total") and "ordering" not in state


def test_an_unreadable_state_file_alerts_once_a_day_not_every_pass(tmp_path, monkeypatch):
    monkeypatch.setattr(ab, "_ALERTED_IN_MEMORY", {})
    clock = Clock()
    pool = _pool(tmp_path, clock)
    (tmp_path / "pool.json.autobuy").write_text("{broken", encoding="utf-8")
    alerts = Alerts()
    for _ in range(5):
        ab.tick(pool, _env(tmp_path), numbers=FakeNumbers(), alert=alerts, clock=clock)
        clock.t += 300
    assert [a[0] for a in alerts] == ["state_unreadable"]


def test_a_dropped_order_tells_support(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)
    ab.AutobuyState(pool.path, clock=clock).write(
        {"ordering": {"number": N2, "attempt": "a1", "at": clock.t - 9999}})
    alerts = Alerts()
    ab.tick(pool, _env(tmp_path), numbers=FakeNumbers(), alert=alerts, clock=clock)
    assert [a[0] for a in alerts] == ["order_dropped"]


def test_the_project_count_uses_livekits_total_when_the_list_is_short(tmp_path):
    clock = Clock()
    pool = _pool(tmp_path, clock)

    class Capped(FakeNumbers):
        total_count = 10

    nums = Capped(held=[PILOT])
    assert ab.tick(pool, _env(tmp_path), numbers=nums, clock=clock)["action"] == "project_cap"
