"""service_health retention: old probe rows go, recent and latest rows stay."""

from __future__ import annotations

import pytest
from sqlalchemy import text

from app.db.session import create_engine_from_settings
from app.services.service_health_retention import purge_service_health
from app.workers import position_worker_watchdog


@pytest.fixture
def engine(migrated_postgres):
    engine = create_engine_from_settings(migrated_postgres)
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM service_health"))
    yield engine
    with engine.begin() as connection:
        connection.execute(text("DELETE FROM service_health"))
    engine.dispose()


def _insert(engine, service: str, hours_ago: float, count: int = 1) -> None:
    with engine.begin() as connection:
        for _ in range(count):
            connection.execute(
                text("""
                    INSERT INTO service_health (service, state, checked_at)
                    VALUES (:service, 'CONNECTED',
                            now() - make_interval(secs => :secs))
                """),
                {"service": service, "secs": hours_ago * 3600},
            )


def _rows(engine) -> dict[str, int]:
    with engine.connect() as connection:
        return dict(
            connection.execute(
                text("SELECT service, count(*) FROM service_health GROUP BY service")
            ).all()
        )


def test_old_rows_are_deleted_and_recent_rows_kept(engine):
    _insert(engine, "backend", hours_ago=72, count=5)
    _insert(engine, "backend", hours_ago=1, count=3)

    deleted = purge_service_health(engine, retention_hours=48)

    assert deleted == 5
    assert _rows(engine) == {"backend": 3}


def test_latest_row_of_each_service_is_kept_whatever_its_age(engine):
    # A rarely probed service (Nansen: once per 24 h) keeps its evidence.
    _insert(engine, "nansen", hours_ago=100, count=2)
    _insert(engine, "nansen", hours_ago=90)
    _insert(engine, "backend", hours_ago=72, count=2)

    deleted = purge_service_health(engine, retention_hours=48)

    assert deleted == 3
    assert _rows(engine) == {"nansen": 1, "backend": 1}
    with engine.connect() as connection:
        age_hours = connection.execute(
            text("""
                SELECT extract(epoch FROM now() - checked_at) / 3600
                FROM service_health WHERE service = 'nansen'
            """)
        ).scalar_one()
    assert 89 < float(age_hours) < 91


def test_purge_runs_in_batches_until_done(engine):
    _insert(engine, "backend", hours_ago=72, count=12)
    _insert(engine, "backend", hours_ago=1)

    deleted = purge_service_health(engine, retention_hours=48, batch_size=5)

    assert deleted == 12
    assert _rows(engine) == {"backend": 1}


def test_max_batches_bounds_one_call(engine):
    _insert(engine, "backend", hours_ago=72, count=12)
    _insert(engine, "backend", hours_ago=1)

    assert (
        purge_service_health(engine, retention_hours=48, batch_size=5, max_batches=2)
        == 10
    )
    assert purge_service_health(engine, retention_hours=48, batch_size=5) == 2


@pytest.mark.parametrize(
    "kwargs",
    [{"retention_hours": 0}, {"batch_size": 0}, {"max_batches": 0}],
)
def test_invalid_arguments_are_rejected(kwargs):
    with pytest.raises(ValueError):
        purge_service_health(object(), **kwargs)


def test_watchdog_purge_failure_never_stops_the_watchdog(monkeypatch):
    def boom(*_args, **_kwargs):
        raise RuntimeError("database gone")

    logged: list[str] = []
    monkeypatch.setattr(position_worker_watchdog, "purge_service_health", boom)
    monkeypatch.setattr(
        position_worker_watchdog.LOG,
        "exception",
        lambda message, *args: logged.append(message % args if args else message),
    )
    position_worker_watchdog.purge_old_health_rows(object(), 48)
    assert logged == ["service_health retention purge failed"]
