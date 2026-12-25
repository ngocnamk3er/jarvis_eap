"""Every test gets an empty platform database in Postgres (infra/postgres).

The tests use their own database, <name of DATABASE_URL's database>_test (or TEST_DATABASE_URL), made again at the
start of each run and emptied before each test. It must end in "_test": the tests never touch another database.
"""
from __future__ import annotations

import os
from urllib.parse import urlsplit, urlunsplit

import psycopg
import pytest
from psycopg import sql

from app import db
from app.config import settings


def _test_url() -> str:
    url = os.environ.get("TEST_DATABASE_URL", "")
    if not url:
        if not settings.database_url:
            pytest.exit("The tests need Postgres: set DATABASE_URL in backend/.env (infra/postgres) or TEST_DATABASE_URL")
        parts = urlsplit(settings.database_url)
        url = urlunsplit(parts._replace(path=parts.path.rstrip("/") + "_test"))
    if not urlsplit(url).path.lstrip("/").endswith("_test"):
        pytest.exit(f"Refusing to run the tests on database {urlsplit(url).path!r}: its name must end in _test")
    return url


@pytest.fixture(scope="session")
def test_database_url() -> str:
    url = _test_url()
    parts = urlsplit(url)
    name = parts.path.lstrip("/")
    with psycopg.connect(urlunsplit(parts._replace(path="/postgres")), autocommit=True) as conn:
        conn.execute(sql.SQL("DROP DATABASE IF EXISTS {} WITH (FORCE)").format(sql.Identifier(name)))
        conn.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
    return url


@pytest.fixture(autouse=True)
def fresh_database(test_database_url: str, tmp_path):
    db.close_pool()
    settings.database_url = test_database_url
    settings.data_dir = str(tmp_path / "data")
    with psycopg.connect(test_database_url, autocommit=True) as conn:
        conn.execute("DROP SCHEMA public CASCADE")
        conn.execute("CREATE SCHEMA public")
    db.init_db()
    yield
    db.close_pool()
