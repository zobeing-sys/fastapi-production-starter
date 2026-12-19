"""Integer advisory lock keys in app/ must be unique.

A worker that holds a session lock on a key another code path takes with
pg_advisory_xact_lock blocks that path for as long as the worker runs.
"""

from __future__ import annotations

import re
from collections import defaultdict
from pathlib import Path

APP = Path(__file__).resolve().parents[1] / "app"
LOCK_CONSTANT = re.compile(r"^(\w*LOCK\w*)\s*=\s*([0-9]+)\b", re.MULTILINE)


def test_advisory_lock_keys_are_unique():
    owners = defaultdict(list)
    for path in APP.rglob("*.py"):
        for name, key in LOCK_CONSTANT.findall(path.read_text()):
            owners[int(key)].append(f"{path.relative_to(APP)}:{name}")
    assert len(owners) >= 5  # the scan itself still finds the known keys
    duplicates = {key: names for key, names in owners.items() if len(names) > 1}
    assert duplicates == {}


def test_shadow_worker_does_not_share_the_follow_lock():
    from app.services.trader_follow import OWNER_LOCK_KEY
    from app.workers.shadow_decision_worker import LOCK_KEY

    assert LOCK_KEY != OWNER_LOCK_KEY
