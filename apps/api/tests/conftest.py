"""pytest fixtures shared across all test modules.

**What this suite actually needs to run** — verified 2026-08-13 by reading the
config rather than inheriting the claim:

* **Redis: required.** `app/extensions.py`'s `redis_client` wrapper is *not*
  faked globally, and `refresh_token_service.issue_new_family` writes to it on
  every successful login. Individual modules fake it; the shared fixtures do
  not. Without Redis, 61 tests fail as
  `TypeError: 'NoneType' object is not subscriptable` — a connection timeout
  surfacing several frames away as an application-shaped error.
* **Postgres: optional.** `TestingConfig` uses SQLite in-memory unless
  `TEST_DATABASE_URL` is set (CI sets it, so CI needs Postgres).
* **flask-limiter storage: neither.** `RATELIMIT_STORAGE_URI` is `memory://`
  in tests, independent of the `redis_client` wrapper above.

This module's docstring previously said "no external database is required to
run tests locally". That is true of the *database* and false overall, which is
why the Redis dependency kept being rediscovered the hard way. `pytest_configure`
below now states it in one line instead.
"""

import os
import socket
from urllib.parse import urlparse

import pytest
from sqlalchemy import event
from sqlalchemy.orm import scoped_session, sessionmaker

from app import create_app
from app.extensions import db as _db
from app.extensions import limiter as _limiter


def _tcp_reachable(url: str, default_port: int, timeout: float = 2.0) -> bool:
    """Can we open a TCP connection to this URL's host:port?

    Deliberately a socket check, not a protocol handshake: this answers "is the
    service listening" and nothing else. Anything richer risks the preflight
    failing for an application reason and masking the real error — the failure
    mode this exists to remove.
    """
    parsed = urlparse(url)
    host = parsed.hostname or "localhost"
    port = parsed.port or default_port
    try:
        with socket.create_connection((host, port), timeout=timeout):
            return True
    except OSError:
        return False


def pytest_configure(config):
    """Fail fast, once, when the infrastructure the suite needs is not running.

    Without this, a stopped Redis produces 61 failures whose tracebacks point at
    application code, and the suite takes minutes to tell you something a socket
    check answers in milliseconds. That has already cost a debugging detour and
    corrupted one coverage measurement (docs/TECHNICAL_DEBT.md B4).

    Scope is deliberately narrow — connectivity only, checked before any test
    runs. It cannot hide a genuine application failure because it never touches
    application code, and it never starts or restarts anything: reporting the
    problem is this hook's whole job.
    """
    missing: list[str] = []

    redis_url = os.environ.get("REDIS_URL", "redis://localhost:6379/0")
    if not _tcp_reachable(redis_url, 6379):
        missing.append(f"Redis at {redis_url}")

    # Only when tests are pointed at a real database. The default is SQLite
    # in-memory, which needs nothing listening.
    test_db_url = os.environ.get("TEST_DATABASE_URL")
    if test_db_url and not _tcp_reachable(test_db_url, 5432):
        missing.append(f"Postgres at {test_db_url}")

    if missing:
        raise pytest.UsageError(
            "Test infrastructure is not reachable:\n"
            + "".join(f"  - {m}\n" for m in missing)
            + "\nStart it with:  docker compose up -d\n"
            "(from the repository root, then re-run pytest)\n\n"
            "Redis is required because refresh-token issuance writes to it on "
            "every login. Postgres is only required when TEST_DATABASE_URL is "
            "set; the default is SQLite in-memory."
        )


@pytest.fixture(scope="session")
def app():
    """Create a test Flask app with the testing config (SQLite in-memory)."""
    application = create_app("testing")
    return application


@pytest.fixture(scope="session")
def _db_setup(app):
    """Create all tables once per test session; drop them at teardown."""
    with app.app_context():
        engine = _db.engine

        if engine.dialect.name == "sqlite":
            # pysqlite's DBAPI manages its own transaction state under the hood and
            # will silently end the connection-level transaction the `db` fixture
            # relies on for rollback the moment it sees a SAVEPOINT/RELEASE emitted
            # for a nested (app-level commit) transaction, unless its own implicit
            # begin/commit handling is disabled like this. Recommended by the
            # SQLAlchemy docs for exactly this "join a session into an external
            # transaction with SAVEPOINTs" scenario. Postgres's driver doesn't have
            # this quirk, so this only applies when TEST_DATABASE_URL isn't set.
            @event.listens_for(engine, "connect")
            def _sqlite_disable_pysqlite_txn_control(dbapi_connection, connection_record):
                dbapi_connection.isolation_level = None

            @event.listens_for(engine, "begin")
            def _sqlite_emit_explicit_begin(conn):
                conn.exec_driver_sql("BEGIN")

        _db.create_all()
        yield _db
        _db.drop_all()


@pytest.fixture(autouse=True)
def db(app, _db_setup):
    """Wrap each test in a transaction that is rolled back afterward.

    This keeps tests isolated without recreating the schema for every test.
    Each test sees a clean slate because the transaction is never committed.

    Reconfiguring the *existing* ``db.session`` with ``bind=connection`` (the
    standard SQLAlchemy recipe) doesn't work here: Flask-SQLAlchemy 3.x's
    ``Session.get_bind()`` (flask_sqlalchemy/session.py) resolves binds through
    its own ``db.engines`` registry and returns ``engines[None]`` (the real app
    engine) before ever consulting the session's own ``bind`` attribute, so the
    override is silently ignored and application code keeps committing through
    the real engine. Instead, swap out ``db.session`` itself for a plain
    (non-Flask-SQLAlchemy) scoped session bound directly to this connection —
    that class's default ``get_bind()`` isn't overridden, so it honors ``bind``.
    ``join_transaction_mode="create_savepoint"`` means nested
    ``db.session.commit()`` calls from application code only release a
    SAVEPOINT rather than ending the outer transaction we roll back below.
    Model.query also picks this up because it resolves ``cls.__fsa__.session``
    fresh on every access (flask_sqlalchemy/model.py), not a cached reference.
    """
    with app.app_context():
        connection = _db_setup.engine.connect()
        transaction = connection.begin()

        original_session = _db_setup.session
        testing_session_factory = sessionmaker(
            bind=connection, join_transaction_mode="create_savepoint"
        )
        _db_setup.session = scoped_session(testing_session_factory)

        yield _db_setup

        _db_setup.session.remove()
        _db_setup.session = original_session
        transaction.rollback()
        connection.close()


@pytest.fixture(autouse=True)
def _reset_rate_limits(app):
    """Clear flask-limiter's storage before every test.

    Route-decorated limits (@limiter.limit(...) on login/register) enforce
    unconditionally once Limiter.init_app() has registered its hooks —
    Limiter.enabled only gates the extension's own setup at init time and
    header injection afterward, not per-request enforcement of an explicit
    decorator. Since the app (and therefore the limiter's storage) is a
    single session-scoped instance, without a reset every test's
    register/login calls would keep hitting the SAME bucket — e.g.
    test_broker_connections.py alone calls register/login over a dozen
    times, well past the 10-per-hour/5-per-minute limits, and would 429 on
    ordinary test setup instead of exercising the code path under test.
    """
    with app.app_context():
        _limiter.reset()


@pytest.fixture()
def client(app):
    """Flask test client."""
    return app.test_client()
