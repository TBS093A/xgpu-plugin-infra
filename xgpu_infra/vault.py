"""One-time browser envelopes and separately encrypted project credential records."""

from __future__ import annotations

import json
import os
import secrets
import threading
import time
from base64 import b64decode, b64encode
from functools import lru_cache
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import padding, rsa
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from xgpu_infra import group_profiles
from xgpu_infra.catalog import CatalogError, Profile, fetch_types, profiles
from xgpu_infra.domain import AllocationConflict

VAULT_DDL = """CREATE TABLE IF NOT EXISTS cloud_credentials (
    project_id INTEGER NOT NULL, name TEXT NOT NULL, revision INTEGER NOT NULL,
    encrypted TEXT NOT NULL, PRIMARY KEY(project_id,name))"""


@lru_cache(maxsize=1)
def _master(path: str):
    key = Path(path).read_bytes()
    if len(key) != 32:
        raise ValueError("Invalid vault key")
    return AESGCM(key)


def _cipher():
    return _master(os.environ["XGPU_VAULT_KEY_FILE"])


def _aad(pid, name, revision):
    return f"xgpu-infra:v1:{pid}:{name}:{revision}".encode()


class Envelope:
    def __init__(self):
        self.lock = threading.Lock()
        self.pending = {}
        self.key = None

    def challenge(self, pid):
        with self.lock:
            now = time.monotonic()
            self.pending = {k: v for k, v in self.pending.items() if v[1] > now}
            if len(self.pending) >= 128:
                raise CatalogError("Too many pending requests")
            if not self.key:
                self.key = rsa.generate_private_key(public_exponent=65537, key_size=3072)
            pub = self.key.public_key().public_bytes(serialization.Encoding.DER,
                                                    serialization.PublicFormat.SubjectPublicKeyInfo)
            uid = secrets.token_urlsafe(24)
            self.pending[uid] = (pid, now + 120)
            return {"id": uid, "spki": b64encode(pub).decode()}

    def open(self, pid, data):
        uid = data["challenge"]
        with self.lock:
            owner, expiry = self.pending.pop(uid)
        if pid != owner or time.monotonic() >= expiry or len(data["ciphertext"]) > 32768:
            raise ValueError
        key = self.key.decrypt(b64decode(data["wrapped"], validate=True), padding.OAEP(
            mgf=padding.MGF1(hashes.SHA256()), algorithm=hashes.SHA256(), label=None))
        return json.loads(AESGCM(key).decrypt(b64decode(data["nonce"], validate=True),
                                              b64decode(data["ciphertext"], validate=True), uid.encode()))


FIELDS = {
    "hetzner": ("token",),
    "aws": ("access_key_id", "secret_access_key", "session_token"),
    "azure": ("tenant_id", "subscription_id", "client_id", "client_secret"),
    "ovh": ("cloud_project", "client_id", "client_secret"),
    "gcp": ("cloud_project", "client_email", "private_key"),
}


class Vault:
    def __init__(self, store):
        self.store = store
        self.envelope = Envelope()

    def _decode(self, pid, scope=None):
        result = {}
        rows = self.store.credentials(pid) if scope is None else self.store.group_records(pid,scope)
        for name, revision, encrypted in rows:
            try:
                payload = b64decode(encrypted, validate=True)
                raw = _cipher().decrypt(payload[:12], payload[12:], _aad(scope.key if scope else pid, name, revision))
                result[name] = (revision, Profile.model_validate_json(raw).model_copy(update={"project_id":pid}))
            except (ValueError, KeyError, TypeError, OSError, InvalidTag, CatalogError, AttributeError):
                raise CatalogError("Cloud vault unavailable") from None
        return result

    def records(self, pid):
        result = {}
        scope = self.store.group_scope(pid) if hasattr(self.store,"group_scope") else None
        if scope:
            reserved=profiles(pid)
            for name,(rev,profile) in self._decode(pid,scope).items():
                if name not in reserved:
                    result[name]=(scope.revision(rev),profile)
        result.update(self._decode(pid))
        return result

    def metadata(self,pid,scope=None):
        return [{"profile":name,"provider":profile.provider,"location":profile.location,"credential_revision":rev}
            for name,(rev,profile) in self._decode(pid,scope).items()]

    def save(self, pid, data, scope=None, actor=None):
        try:
            values = self.envelope.open((pid,scope.key,actor) if scope else pid, data)
            if scope and values.get("scope_id")!=scope.key:
                raise ValueError
            provider = values["provider"]
            revision = int(values["revision"])
            if revision < 0:
                raise ValueError
            creds = {k: values[k].strip() for k in FIELDS[provider] if values.get(k)}
            if provider == "gcp":
                creds["private_key"] = creds["private_key"].replace("\\n", "\n")
            location = values["location"]
            raw = {"name": values["name"], "provider": provider, "project_id": pid, "location": location,
                   "credentials": creds}
            if provider == "ovh" and values.get("market"):
                raw["ovh_markets"] = {location: values["market"]}
            profile = Profile.model_validate(raw)
            if profile.name in profiles(pid):
                raise ValueError
            nonce = os.urandom(12)
            aad = _aad(scope.key if scope else pid, profile.name, revision + 1)
            encrypted = b64encode(nonce + _cipher().encrypt(nonce, json.dumps(raw).encode(), aad)).decode()
            rows = fetch_types(profile)
        except (ValueError, KeyError, TypeError, OSError, InvalidTag, CatalogError, AttributeError):
            raise CatalogError("Could not verify credentials or decrypt submission") from None
        saved = group_profiles.write(self.store,pid,actor,scope,profile.name,revision,encrypted) if scope else self.store.write_credentials(pid, profile.name, revision, encrypted)
        if not saved:
            raise AllocationConflict("Refresh credential revision before replacing")
        return {"profile": profile.name, "revision": revision + 1, "verified_types": len(rows)}
