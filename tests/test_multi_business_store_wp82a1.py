"""WP82a-1: one account can hold several businesses (the store only).

The account's first business stays in ``businesses`` exactly as before;
further ones live in ``extra_businesses``. Nothing here is reachable from
a route yet: ``get_business`` still returns the first business.
"""
from __future__ import annotations

import json
import sqlite3
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import web_auth  # noqa: E402
from web_auth import AccountStore, new_business_record  # noqa: E402

WHEN = "2026-12-13T12:00:00+00:00"
SECOND = "biz_" + "0" * 31 + "2"


def _owner(store, owner_id="own_a", subject="sub-a", business_id="biz_first"):
    store.create_owner_with_business(
        {"id": owner_id, "provider": "google", "provider_subject": subject,
         "email": f"{owner_id}@example.test", "name": "Test Owner", "created_at": WHEN},
        new_business_record(business_id=business_id, business_name="First Co",
                            workspace_root="/tmp/ws-first", owner_name="Test Owner"),
    )


def _extra(business_id, name="Second Co"):
    return new_business_record(business_id=business_id, business_name=name,
                               workspace_root=f"/tmp/{business_id}", owner_name="Test Owner")


@pytest.fixture()
def store(tmp_path):
    s = AccountStore(tmp_path / "accounts.db")
    _owner(s)
    return s


def test_one_business_reads_exactly_as_before(store):
    assert store.get_business("own_a")["business_id"] == "biz_first"
    assert [b["business_id"] for b in store.businesses_for("own_a")] == ["biz_first"]
    assert store.active_business_id("own_a") == "biz_first"
    assert store.count_businesses() == 1


def test_a_second_business_is_added_without_touching_the_first(store):
    first_before = store.get_business("own_a")
    assert store.add_business("own_a", _extra(SECOND), created_at=WHEN) is True
    assert store.get_business("own_a") == first_before          # still the first
    assert [b["business_id"] for b in store.businesses_for("own_a")] == [
        "biz_first", SECOND]
    assert store.count_businesses() == 2


def test_another_account_never_sees_or_saves_this_accounts_business(store):
    _owner(store, owner_id="own_b", subject="sub-b", business_id="biz_b_first")
    store.add_business("own_a", _extra(SECOND), created_at=WHEN)
    assert store.business_by_id("own_b", SECOND) is None
    assert store.set_active_business("own_b", SECOND) is False
    assert [b["business_id"] for b in store.businesses_for("own_b")] == ["biz_b_first"]
    hijack = dict(store.business_by_id("own_a", SECOND), business_name="Hijacked")
    with pytest.raises(ValueError):
        store.save_business("own_b", hijack)
    assert store.business_by_id("own_a", SECOND)["business_name"] == "Second Co"
    assert store.get_business("own_b")["business_name"] == "First Co"


def test_save_writes_where_the_business_lives(store):
    store.add_business("own_a", _extra(SECOND), created_at=WHEN)
    second = dict(store.business_by_id("own_a", SECOND), business_name="Renamed")
    store.save_business("own_a", second)
    first = dict(store.get_business("own_a"), business_name="First Renamed")
    store.save_business("own_a", first)
    names = {b["business_id"]: b["business_name"] for b in store.businesses_for("own_a")}
    assert names == {"biz_first": "First Renamed", SECOND: "Renamed"}


def test_a_record_for_a_business_the_account_does_not_hold_is_refused(store):
    stray = _extra("biz_nobody")
    with pytest.raises(ValueError):
        store.save_business("own_a", stray)
    assert store.get_business("own_a")["business_id"] == "biz_first"


def test_ids_are_unique_across_both_tables_and_accounts(store):
    _owner(store, owner_id="own_b", subject="sub-b", business_id="biz_b_first")
    assert store.add_business("own_a", _extra("biz_first"), created_at=WHEN) is False
    assert store.add_business("own_a", _extra("biz_b_first"), created_at=WHEN) is False
    assert store.add_business("own_a", _extra(SECOND), created_at=WHEN) is True
    assert store.add_business("own_b", _extra(SECOND), created_at=WHEN) is False
    assert store.add_business("own_a", {"business_name": "no id"}, created_at=WHEN) is False
    assert store.add_business("own_nobody", _extra("biz_x"), created_at=WHEN) is False


def test_an_account_holds_at_most_five_businesses(store):
    added = [store.add_business("own_a", _extra("biz_" + format(i + 10, "032x")), created_at=WHEN) for i in range(6)]
    assert added == [True, True, True, True, False, False]
    assert len(store.businesses_for("own_a")) == web_auth.MAX_BUSINESSES_PER_ACCOUNT == 5


def test_switching_and_a_stale_active_business_falls_back_to_the_first(store):
    store.add_business("own_a", _extra(SECOND), created_at=WHEN)
    assert store.set_active_business("own_a", SECOND) is True
    assert store.active_business_id("own_a") == SECOND
    assert store.set_active_business("own_a", "biz_nobody") is False
    assert store.active_business_id("own_a") == SECOND
    with sqlite3.connect(store.path) as conn:                 # the row goes away
        conn.execute("DELETE FROM extra_businesses")
    assert store.active_business_id("own_a") == "biz_first"
    with sqlite3.connect(store.path) as conn:
        stored = conn.execute("SELECT active_business_id FROM owners WHERE id='own_a'").fetchone()
    assert stored[0] is None                                  # cleared, not kept


def test_the_stripe_lookup_finds_a_further_business(store):
    second = _extra(SECOND)
    second["billing"] = {"stripe_customer_id": "cus_test_second"}
    store.add_business("own_a", second, created_at=WHEN)
    owner_id, record = store.find_business_by_stripe_customer("cus_test_second")
    assert (owner_id, record["business_id"]) == ("own_a", SECOND)
    record["billing"]["plan"] = "starter"
    store.save_business(owner_id, record)                     # the webhook's write-back
    assert store.business_by_id("own_a", SECOND)["billing"]["plan"] == "starter"
    assert "plan" not in (store.get_business("own_a").get("billing") or {})


def test_an_old_database_upgrades_in_place_and_keeps_its_rows(tmp_path):
    path = tmp_path / "old.db"
    with sqlite3.connect(path) as conn:                       # a pre-WP82 database
        conn.executescript(
            """
            CREATE TABLE owners (id TEXT PRIMARY KEY, provider TEXT NOT NULL,
              provider_subject TEXT NOT NULL, email TEXT NOT NULL,
              name TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL,
              session_version INTEGER NOT NULL DEFAULT 0,
              UNIQUE (provider, provider_subject));
            CREATE TABLE businesses (owner_id TEXT PRIMARY KEY REFERENCES owners (id),
              record TEXT NOT NULL);
            """)
        conn.execute("INSERT INTO owners VALUES ('own_old','google','s','o@example.test',"
                     "'Old',?,3)", (WHEN,))
        conn.execute("INSERT INTO businesses VALUES ('own_old', ?)",
                     (json.dumps({"business_id": "biz_old", "business_name": "Old Co"}),))
    store = AccountStore(path)
    assert store.get_business("own_old")["business_name"] == "Old Co"
    assert store.session_version("own_old") == 3
    assert store.active_business_id("own_old") == "biz_old"
    AccountStore(path)                                        # opening twice is fine


def test_old_code_still_reads_and_writes_the_first_business(store):
    """A revert: code from before WP82 only knows ``businesses``."""
    store.add_business("own_a", _extra(SECOND), created_at=WHEN)
    with sqlite3.connect(store.path) as conn:
        rows = conn.execute("SELECT owner_id, record FROM businesses").fetchall()
        assert [json.loads(r[1])["business_id"] for r in rows] == ["biz_first"]
        conn.execute("UPDATE businesses SET record = ? WHERE owner_id = 'own_a'",
                     (json.dumps(dict(json.loads(rows[0][1]), business_name="Old Code Wrote")),))
    # Redeployed: the old code's write stands; the further business is still there.
    assert store.get_business("own_a")["business_name"] == "Old Code Wrote"
    assert [b["business_id"] for b in store.businesses_for("own_a")] == [
        "biz_first", SECOND]


@pytest.mark.parametrize("bad", ["../biz_" + "0" * 32, "biz_short", "BIZ_" + "a" * 32,
                                 "biz_" + "g" * 32, "", None, 7])
def test_a_further_business_needs_a_well_formed_id(store, bad):
    record = _extra(SECOND)
    record["business_id"] = bad
    assert store.add_business("own_a", record, created_at=WHEN) is False
    assert len(store.businesses_for("own_a")) == 1


def test_sign_up_refuses_an_id_already_held(store):
    store.add_business("own_a", _extra(SECOND), created_at=WHEN)
    with pytest.raises(ValueError):
        _owner(store, owner_id="own_c", subject="sub-c", business_id=SECOND)
    assert store.get_owner_by_id("own_c") is None


def test_a_damaged_first_record_is_never_overwritten(store):
    with sqlite3.connect(store.path) as conn:
        conn.execute("UPDATE businesses SET record = '{broken' WHERE owner_id = 'own_a'")
    with pytest.raises(ValueError):
        store.save_business("own_a", _extra(SECOND))
    with sqlite3.connect(store.path) as conn:
        assert conn.execute("SELECT record FROM businesses").fetchone()[0] == "{broken"
