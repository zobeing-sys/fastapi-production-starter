"""Discovery against the REAL Day-1 DurableRateLimiter on PostgreSQL (unmodified).

Runs only when TEST_DATABASE_URL points at a migrated Day-1 test database; skipped otherwise.
No network: the Hyperliquid transport is a fake.
"""

import os

import pytest

pytest.importorskip("sqlalchemy")
from sqlalchemy import create_engine, text  # noqa: E402

from discovery.budget import DISCOVERY_WORK_CLASS, BudgetDenied, HyperliquidDiscoveryBudget  # noqa: E402,E501
from discovery.clients.hyperliquid import HyperliquidDiscoveryReader  # noqa: E402

from .helpers import Clock, store_at  # noqa: E402

URL = os.environ.get("TEST_DATABASE_URL")
BODY = {"type": "userFillsByTime", "user": "0x" + "cd" * 20, "startTime": 0}


@pytest.fixture
def engine():
    if not URL:
        pytest.skip("TEST_DATABASE_URL not set")
    from app.db.url import normalize_database_url
    from app.services.rate_limit_priority import HYPERLIQUID_INFO

    eng = create_engine(normalize_database_url(URL))
    try:
        with eng.connect() as c:
            c.execute(text("SELECT 1 FROM provider_rate_limit_ledger LIMIT 1"))
    except Exception:
        pytest.skip("Day-1 schema not migrated")

    def clean():
        with eng.begin() as c:
            for t in ("provider_rate_limit_ledger", "provider_rate_limit_status"):
                c.execute(text(f"DELETE FROM {t} WHERE provider = :p"), {"p": HYPERLIQUID_INFO})

    clean()
    yield eng
    clean()
    eng.dispose()


def reader(tmp_path, limiter, transport=lambda b: []):
    budget = HyperliquidDiscoveryBudget(store_at(tmp_path), environ={}, clock=Clock())
    return HyperliquidDiscoveryReader(budget, transport=transport, shared_limiter=lambda: limiter)


def test_discovery_is_p3_and_settles_in_shared_ledger(engine, tmp_path):
    from app.services.rate_limit_priority import HYPERLIQUID_INFO, DurableRateLimiter

    lim = DurableRateLimiter(engine, HYPERLIQUID_INFO, 600, producer="discovery_test")
    reader(tmp_path, lim, transport=lambda b: [{"tid": 1, "time": 1}]).info(BODY)
    with engine.connect() as c:
        row = c.execute(text("SELECT priority, work_class, weight, settled, items "
                             "FROM provider_rate_limit_ledger WHERE provider = :p"),
                        {"p": HYPERLIQUID_INFO}).mappings().one()
    assert row["work_class"] == DISCOVERY_WORK_CLASS
    assert row["priority"] == 3 and row["weight"] == 21 and row["settled"] and row["items"] == 1


def test_p3_ceiling_of_shared_limiter_denies_discovery(engine, tmp_path):
    from app.services.rate_limit_priority import HYPERLIQUID_INFO, DurableRateLimiter

    lim = DurableRateLimiter(engine, HYPERLIQUID_INFO, 600, producer="discovery_test")
    assert lim.try_acquire("SOME_OTHER_P3_JOB", 100).allowed  # 25 % ceiling = 150
    calls = []
    with pytest.raises(BudgetDenied, match="priority_ceiling_reached"):
        reader(tmp_path, lim, transport=lambda b: calls.append(b) or []).info(BODY)
    assert calls == []


def test_recovery_pauses_discovery(engine, tmp_path):
    from app.services.rate_limit_priority import HYPERLIQUID_INFO, DurableRateLimiter

    lim = DurableRateLimiter(engine, HYPERLIQUID_INFO, 600, producer="discovery_test")
    lim.try_acquire("SOME_OTHER_P3_JOB", 1)
    lim.set_recovery_active(True)
    with pytest.raises(BudgetDenied, match="paused_for_recovery"):
        reader(tmp_path, lim).info(BODY)


def test_missing_budget_or_store_fails_closed(engine, tmp_path):
    from app.services.rate_limit_priority import HYPERLIQUID_INFO, DurableRateLimiter

    with pytest.raises(BudgetDenied, match="limit_unknown_fail_closed"):
        reader(tmp_path, DurableRateLimiter(engine, HYPERLIQUID_INFO, None)).info(BODY)
    with pytest.raises(BudgetDenied, match="budget_store_unavailable"):
        reader(tmp_path, DurableRateLimiter(None, HYPERLIQUID_INFO, 600)).info(BODY)
