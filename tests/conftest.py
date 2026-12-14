"""Tests run the plugin without Core: opt into the insecure dev mode explicitly.

Tests that check delegation set XGPU_DELEGATION_SECRET / XGPU_ENV=production themselves, which
turns the dev mode off.
"""

import os

import pytest

from xgpu_infra.ports import SqliteInventoryStore


@pytest.fixture(autouse=True)
def _insecure_dev_mode(monkeypatch):
    monkeypatch.setenv("XGPU_PLUGIN_INSECURE_DEV_MODE", "true")


@pytest.fixture(params=["sqlite", "postgres"])
def store_factory(tmp_path, request):
    if request.param == "postgres":
        dsn = os.getenv("TEST_INFRA_DSN")
        if not dsn:
            pytest.skip("Set TEST_INFRA_DSN to an isolated PostgreSQL test database")
        from xgpu_infra.postgres import PostgresInventoryStore

        def store():
            return PostgresInventoryStore(dsn)
    else:
        def store():
            return SqliteInventoryStore(tmp_path / "test.db")

    return store
