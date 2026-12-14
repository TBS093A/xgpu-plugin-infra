import json
import os
from base64 import b64decode, b64encode
from uuid import uuid4

import pytest
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from xgpu_infra import vault
from xgpu_infra.catalog import CatalogError, ServerType
from xgpu_infra.domain import AllocationConflict
from xgpu_infra.environments import ProjectCloud


def seal(cloud, pid, rev=0, **overrides):
    c = cloud.vault.envelope.challenge(pid)
    key = AESGCM.generate_key(256)
    nonce = os.urandom(12)
    public = serialization.load_der_public_key(b64decode(c["spki"]))
    wrap = public.encrypt(key, padding.OAEP(mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
    data = {"name": "dev", "provider": "hetzner", "location": "fsn1", "revision": str(rev), "token": "test-private"}
    data.update(overrides)
    encrypted = AESGCM(key).encrypt(nonce, json.dumps(data).encode(), c["id"].encode())
    return {"challenge": c["id"], "wrapped": b64encode(wrap).decode(),
            "nonce": b64encode(nonce).decode(), "ciphertext": b64encode(encrypted).decode()}


def test_sealed_profiles(monkeypatch, tmp_path, store_factory):
    pid = int(uuid4().hex[:7], 16)
    key = tmp_path / "key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("XGPU_VAULT_KEY_FILE", str(key))
    monkeypatch.delenv("XGPU_CLOUD_PROFILES", raising=False)
    monkeypatch.setattr(vault, "fetch_types", lambda _: [1])
    cloud = ProjectCloud(store_factory())
    with pytest.raises(CatalogError):
        cloud.vault.save(pid + 1, seal(cloud, pid))
    bad = seal(cloud, pid)
    bad["nonce"] = b64encode(os.urandom(12)).decode()
    with pytest.raises(CatalogError):
        cloud.vault.save(pid, bad)
    packet = seal(cloud, pid)
    result = cloud.vault.save(pid, packet)
    assert result["revision"] == 1
    with pytest.raises(CatalogError):
        cloud.vault.save(pid, packet)
    assert "test-private" not in str([cloud.store.credentials(pid), result, cloud.accounts(pid)])
    assert not cloud.accounts(pid + 1)
    cloud = ProjectCloud(store_factory())
    assert cloud.vault.records(pid)["dev"][1].secret("token") == "test-private"
    with pytest.raises(AllocationConflict):
        cloud.vault.save(pid, seal(cloud, pid))
    assert cloud.vault.save(pid, seal(cloud, pid, 1))["revision"] == 2
    blob = cloud.store.credentials(pid)[0][2]
    cloud.store.write_credentials(pid + 1, "dev", 0, blob)
    with pytest.raises(CatalogError):
        cloud.accounts(pid + 1)


def test_rates_match_and_persist(monkeypatch, tmp_path, store_factory):
    pid = int(uuid4().hex[:7], 16)
    profiles = tmp_path / "profiles"
    profiles.write_text(json.dumps([{"name": "test", "project_id": pid, "location": "eu-central-1",
                                     "credentials": {}, "provider": "aws"}]))
    monkeypatch.setenv("XGPU_CLOUD_PROFILES", str(profiles))
    monkeypatch.setattr("xgpu_infra.environments.fetch_types", lambda _: [
        ServerType(name="t3.micro", sku="t3.micro", ram_mib=1024, vcpus=2)])
    cloud = ProjectCloud(store_factory())
    cloud.store.save_rates("aws", "eu-central-1", {"currency": "USD", "prices": {"t3.micro": "0.012"}, "as_of": "now"})
    cloud.refresh(pid, "test")
    assert cloud.types(pid)[0]["monthly_net"] == "8.760"
    assert cloud.offers(search="micro")["total"] == 1
    assert cloud.offers(market="us-east-1")["total"] == 0


def test_multiregion_connection(monkeypatch, tmp_path, store_factory):
    pid = int(uuid4().hex[:7], 16)
    key = tmp_path / "key"
    key.write_bytes(os.urandom(32))
    monkeypatch.setenv("XGPU_VAULT_KEY_FILE", str(key))
    monkeypatch.delenv("XGPU_CLOUD_PROFILES", raising=False)
    monkeypatch.setattr(vault, "inspect_account", lambda *_: {"items": [
        {"location": "fsn1", "network_zone": "eu-central"},
        {"location": "hel1", "network_zone": "eu-central"},
        {"location": "ash", "network_zone": "us-east"},
    ]})
    cloud = ProjectCloud(store_factory())
    cloud.vault.save(pid, seal(cloud, pid, name="000", location="eu"))
    assert set(cloud.vault.records(pid)) == {"000@fsn1", "000@hel1"}
    assert cloud.vault.metadata(pid)[0]["location"] == "eu"
    cloud.vault.save(pid, seal(cloud, pid, 1, name="000", location=""))
    assert {p["location"] for p in cloud.accounts(pid)} == {"fsn1","hel1","ash"}
    assert cloud.vault.records(pid)["000@ash"][1].location == "ash"
    assert len(cloud.store.credentials(pid)) == 1
