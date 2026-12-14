import json
import os
import secrets
from concurrent.futures import ThreadPoolExecutor
from uuid import uuid4

import pytest
from fastapi import FastAPI, HTTPException
from fastapi.testclient import TestClient

from xgpu_infra import tfhttp, tfstate
from xgpu_infra.postgres import PostgresInventoryStore


def test_transport_scopes(monkeypatch, tmp_path):
    key = secrets.token_bytes(32)
    cfg = tmp_path / "config"
    cfg.write_text(
        json.dumps(
            {
                "signing": key.hex(),
                "key": secrets.token_hex(32),
                "bucket": "test",
                "access": "test",
                "secret": "test",
                "endpoint": "http://localhost:9000",
            }
        )
    )
    monkeypatch.setenv("XGPU_TF_CONFIG_FILE", str(cfg))
    app = FastAPI()
    tfhttp.install(app, PostgresInventoryStore)
    client = TestClient(app)
    path = "/terraform/1/dev/main"
    auth = tfhttp.issue(key, (1, "dev", "main"))
    assert client.get(path).status_code == 401
    for other in (
        "/terraform/2/dev/main",
        "/terraform/1/dev/network",
        "/terraform/1/prod/main",
    ):
        assert client.get(other, auth=auth).status_code == 403
    assert (
        client.get(path, auth=tfhttp.issue(key, (1, "dev", "main"), -1)).status_code
        == 403
    )
    assert client.request("LOCK", path, json={}, auth=auth).status_code == 400
    assert client.delete(path, auth=auth).status_code == 405


@pytest.mark.skipif(
    not os.getenv("TEST_TF_CONFIG"), reason="requires isolated PostgreSQL and S3"
)
def test_concurrency_and_recovery(monkeypatch):
    cfg = os.environ["TEST_TF_CONFIG"]
    monkeypatch.setenv("XGPU_TF_CONFIG_FILE", cfg)
    store = PostgresInventoryStore(os.environ["TEST_INFRA_DSN"])
    backend = tfstate.Backend(store.state_connection, cfg)
    pid = secrets.randbelow(100000000) + 10000
    target = (pid, "dev", "main")
    with store.state_connection() as db:
        db.execute("INSERT INTO environments VALUES (%s,'dev',1,'{}')", (pid,))
    app = FastAPI()
    tfhttp.install(app, store)
    path = f"/terraform/{pid}/dev/main"
    clients = [TestClient(app) for _ in range(2)]
    ids = [str(uuid4()), str(uuid4())]
    for client in clients:
        client.auth = tfhttp.issue(backend.signing, target)

    def acquire(i):
        return clients[i].request("LOCK", path, json={"ID": ids[i]}).status_code

    with ThreadPoolExecutor(2) as pool:
        results = list(pool.map(acquire, range(2)))
    assert sorted(results) == [200, 423]
    i = results.index(200)
    owner, other = clients[i], clients[1 - i]
    lock = {"ID": ids[i]}
    url = path + "?ID=" + ids[i]
    payload = {
        "version": 4,
        "lineage": str(uuid4()),
        "serial": 1,
        "resources": [],
        "outputs": {},
    }
    assert owner.get(path).status_code == 404
    assert other.request("UNLOCK", path, json=lock).status_code == 409
    assert other.post(url, json=payload).status_code == 409
    assert owner.post(path, json=payload).status_code == 409
    for serial in [1, 1, 2]:
        assert owner.post(url, json=dict(payload, serial=serial)).status_code == 200
    assert owner.post(url, json=payload).status_code == 409
    assert (
        owner.post(url, json=dict(payload, serial=3, lineage=str(uuid4()))).status_code
        == 409
    )
    with pytest.raises(HTTPException):
        backend.transact(target, "restore", expected=2, source=1)
    assert owner.request("UNLOCK", path, json=lock).status_code == 200
    assert acquire(i) == 412
    assert owner.post(url, json=dict(payload, serial=3)).status_code == 409
    backend.transact(target, "restore", expected=2, source=1)
    assert owner.get(path).json() == dict(payload, serial=3)
    assert (
        tfstate.metadata(store.state_connection, pid, True)["items"][0]["restored_from"]
        == 1
    )
    assert acquire(1 - i) == 200
    with store.state_connection() as db:
        fence = db.execute(
            "UPDATE tf_locks SET expires=0 WHERE lock_id=%s RETURNING fence",
            (ids[1 - i],),
        ).fetchone()[0]
    assert (
        tfstate.metadata(store.state_connection, pid, False)["items"][0]["status"]
        == "NEEDS_RECONCILIATION"
    )
    assert acquire(i) == 423
    backend.transact(target, "release", expected=3, source=fence)
    assert (
        tfstate.metadata(store.state_connection, pid, False)["items"][0]["status"]
        == "READY"
    )


def test_restore_preserves_nested_numbers():
    raw = b'{"version":4,"outputs":{"serial":1.1234567890123456789},"serial":2,"resources":[],"lineage":"11111111-2222-3333-4444-555555555555"}'
    assert tfstate.restored_bytes(raw, 9) == raw.replace(b'"serial":2', b'"serial":9')
