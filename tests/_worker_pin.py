"""WP50 test helper: pin a test web server to its pilot business by id.

Production maps an owner to the worker only by MWP_PILOT_BUSINESS_ID
(RoseDen sets it on Railway to the pilot record's id). Business ids are
minted at sign-in, so a test server cannot know the id in advance. The
web test servers call ``pin_pilot`` after each sign-in: the first
business ever signed in plays the pilot, exactly as if the operator had
set the variable to its id. A test that configures its own id, or no
worker road at all, is left alone; so is one that sets
``service.no_autopin = True`` to test an unpinned deployment.
"""

from __future__ import annotations

import dataclasses
import json


def pin_pilot(service) -> None:
    if getattr(service, "no_autopin", False):
        return
    config = service.config
    if config.pilot_business_id or not config.worker_api_base:
        return
    with service.store._connect() as conn:
        row = conn.execute(
            "SELECT record FROM businesses ORDER BY rowid LIMIT 1"
        ).fetchone()
    if row is None:
        return
    business_id = json.loads(row["record"]).get("business_id")
    if business_id:
        service.config = dataclasses.replace(config, pilot_business_id=business_id)
