"""One PostgreSQL row serializes all mutations for a stack, including publication."""

import hashlib
import json
import os
import re
from pathlib import Path
from uuid import uuid4

import boto3
from botocore.config import Config
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from fastapi import HTTPException
from psycopg.rows import dict_row

DDL = """
CREATE TABLE tf_stacks (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    project_id integer NOT NULL, environment text NOT NULL, stack text NOT NULL,
    FOREIGN KEY(project_id, environment) REFERENCES environments(project_id,name),
    UNIQUE(project_id, environment, stack)
);
CREATE TABLE tf_locks (
    fence bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    stack_id bigint NOT NULL REFERENCES tf_stacks, lock_id uuid NOT NULL,
    runner text NOT NULL, expires bigint NOT NULL,
    acquired timestamptz NOT NULL DEFAULT now(), released timestamptz, recovery text,
    UNIQUE(stack_id,lock_id)
);
CREATE UNIQUE INDEX tf_exclusive ON tf_locks(stack_id) WHERE released IS NULL;
CREATE TABLE tf_versions (
    stack_id bigint NOT NULL REFERENCES tf_stacks, serial bigint NOT NULL,
    lineage uuid NOT NULL, object_key text UNIQUE NOT NULL, digest text NOT NULL,
    fence bigint REFERENCES tf_locks, restored_from bigint,
    created timestamptz NOT NULL DEFAULT now(), PRIMARY KEY(stack_id,serial)
);
"""
LIMIT = 16 * 1024 * 1024


def identity(project, environment, stack):
    if not 0 < project < 2**31 or not all(
        re.fullmatch("[a-z][a-z0-9-]{0,47}", value) for value in (environment, stack)
    ):
        raise HTTPException(400, "Invalid stack")
    return project, environment, stack


class Objects:
    def __init__(self, cfg):
        self.bucket = cfg["bucket"]
        self.cipher = AESGCM(bytes.fromhex(cfg["key"]))
        self.client = boto3.client(
            "s3",
            endpoint_url=cfg["endpoint"],
            region_name=cfg.get("region", "us-east-1"),
            aws_access_key_id=cfg["access"],
            aws_secret_access_key=cfg["secret"],
            config=Config(
                connect_timeout=3, read_timeout=10, retries={"max_attempts": 1}
            ),
        )

    def put(self, scope, raw):
        key = f"{scope}/{uuid4()}"
        nonce = os.urandom(12)
        body = nonce + self.cipher.encrypt(nonce, raw, key.encode())
        self.client.put_object(Bucket=self.bucket, Key=key, Body=body, IfNoneMatch="*")
        return key

    def get(self, scope, row):
        key = row["object_key"]
        if not key.startswith(scope + "/"):
            raise ValueError("Invalid scope")
        with self.client.get_object(Bucket=self.bucket, Key=key)["Body"] as stream:
            body = stream.read(LIMIT + 29)
        raw = self.cipher.decrypt(body[:12], body[12:], key.encode())
        if hashlib.sha256(raw).hexdigest() != row["digest"]:
            raise ValueError("Invalid state digest")
        return raw


def metadata(connect, pid, history):
    query = (
        """
        SELECT environment,stack,v.serial,v.created,v.restored_from
        FROM tf_stacks s JOIN tf_versions v ON v.stack_id=s.id
        WHERE project_id=%s ORDER BY created DESC LIMIT 100
    """
        if history
        else """
        SELECT environment,stack,v.serial,l.acquired,
            CASE WHEN l.expires <= extract(epoch from now()) THEN 'NEEDS_RECONCILIATION'
                 WHEN l.fence IS NOT NULL THEN 'LOCKED' ELSE 'READY' END AS status
        FROM tf_stacks s LEFT JOIN tf_locks l ON l.stack_id=s.id AND l.released IS NULL
        LEFT JOIN LATERAL (SELECT serial FROM tf_versions WHERE stack_id=s.id
                           ORDER BY serial DESC LIMIT 1) v ON true
        WHERE project_id=%s ORDER BY environment,stack
    """
    )
    with connect() as db:
        db.row_factory = dict_row
        rows = db.execute(query, (pid,)).fetchall()
        for row in rows:
            row["key"] = f"{row['environment']}/{row['stack']}/{row['serial']}"
        return {"items": rows}


def parse(raw):
    try:
        data = json.loads(raw)
        if (
            not isinstance(data, dict)
            or data.get("version") != 4
            or type(data.get("serial")) is not int
            or not 0 <= data["serial"] < 2**63
            or not isinstance(data.get("resources"), list)
            or not isinstance(data.get("outputs"), dict)
            or not re.fullmatch(
                "[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}", str(data.get("lineage"))
            )
        ):
            raise ValueError
        return data
    except (ValueError, RecursionError):
        raise HTTPException(400, "Invalid Terraform v4 state") from None


def restored_bytes(raw, serial):
    # Re-encoding nested JSON would silently round high precision Terraform numbers.
    parse(raw)
    text = raw.decode().strip()
    decoder = json.JSONDecoder()
    pos = 1
    while True:
        pos = re.compile(r"[\s,]*").match(text, pos).end()
        key, pos = decoder.raw_decode(text, pos)
        start = re.compile(r"[\s:]*").match(text, pos).end()
        _, pos = decoder.raw_decode(text, start)
        if key == "serial":
            return (text[:start] + str(serial) + text[pos:]).encode()


class Backend:
    def __init__(self, connect, config):
        cfg = json.loads(Path(config).read_text())
        self.connect = connect
        self.signing = bytes.fromhex(cfg["signing"])
        if len(self.signing) != 32 or self.signing == bytes.fromhex(cfg["key"]):
            raise ValueError("Separate signing and storage keys required")
        self.objects = Objects(cfg)

    def transact(  # noqa: C901, PLR0912, PLR0915
        self,
        target,
        action,
        *,
        runner="",
        expires=0,
        lock_id=None,
        raw=b"",
        expected=None,
        source=None,
    ):
        scope = "/".join(map(str, target))
        with self.connect() as db:
            db.row_factory = dict_row
            db.execute("SET LOCAL lock_timeout='10s'")
            if action == "LOCK":
                db.execute(
                    """INSERT INTO tf_stacks(project_id,environment,stack)
                    SELECT project_id,name,%s FROM environments WHERE project_id=%s AND name=%s
                    ON CONFLICT DO NOTHING""",
                    (target[2], *target[:2]),
                )
            stack = db.execute(
                """SELECT id FROM tf_stacks WHERE project_id=%s AND environment=%s
                AND stack=%s"""
                + ("" if action == "GET" else " FOR UPDATE"),
                target,
            ).fetchone()
            if not stack:
                raise HTTPException(
                    404 if action == "GET" else 409, "Unknown stack or environment"
                )
            sid = stack["id"]
            latest = db.execute(
                "SELECT * FROM tf_versions WHERE stack_id=%s ORDER BY serial DESC LIMIT 1",
                (sid,),
            ).fetchone()
            if action == "GET":
                if not latest:
                    raise HTTPException(404)
                return self.objects.get(scope, latest)
            lock = db.execute(
                """SELECT *,expires > extract(epoch from clock_timestamp()) AS valid
                FROM tf_locks WHERE stack_id=%s AND released IS NULL""",
                (sid,),
            ).fetchone()
            if action == "LOCK":
                if lock:
                    return {
                        "ID": str(lock["lock_id"]),
                        "Who": lock["runner"],
                        "Created": lock["acquired"].isoformat(),
                    }
                if not db.execute(
                    """INSERT INTO tf_locks(stack_id,lock_id,runner,expires)
                    VALUES (%s,%s,%s,%s) ON CONFLICT DO NOTHING RETURNING fence""",
                    (sid, lock_id, runner, expires),
                ).fetchone():
                    raise HTTPException(412, "Retired lock ID")
                return
            if action in ("release", "restore"):
                if expected != (latest["serial"] if latest else -1):
                    raise HTTPException(409, "Head moved")
                if action == "release":
                    if not lock or lock["valid"] or lock["fence"] != source:
                        raise HTTPException(409, "Expected expired fence required")
                    db.execute(
                        "UPDATE tf_locks SET released=now(), recovery='operator' WHERE fence=%s",
                        (source,),
                    )
                    return
                if lock or not latest or source >= expected:
                    raise HTTPException(
                        409, "Restore requires unlocked stack and earlier serial"
                    )
                old = db.execute(
                    "SELECT * FROM tf_versions WHERE stack_id=%s AND serial=%s",
                    (sid, source),
                ).fetchone()
                if not old:
                    raise HTTPException(404)
                raw = restored_bytes(self.objects.get(scope, old), expected + 1)
            else:
                if (
                    not lock
                    or lock["runner"] != runner
                    or str(lock["lock_id"]) != lock_id
                    or not lock["valid"]
                ):
                    raise HTTPException(409, "Live matching lock required")
                if action == "UNLOCK":
                    db.execute(
                        "UPDATE tf_locks SET released=now() WHERE fence=%s",
                        (lock["fence"],),
                    )
                    return
                if action != "POST":
                    raise HTTPException(405)
            if len(raw) > LIMIT:
                raise HTTPException(413)
            data = parse(raw)
            digest = hashlib.sha256(raw).hexdigest()
            if latest:
                if latest["digest"] == digest:
                    return
                if (
                    str(latest["lineage"]) != data["lineage"]
                    or data["serial"] <= latest["serial"]
                ):
                    raise HTTPException(409, "State lineage or serial conflict")
            key = self.objects.put(scope, raw)
            if (
                lock
                and not db.execute(
                    "SELECT 1 WHERE extract(epoch from clock_timestamp()) < %s",
                    (lock["expires"],),
                ).fetchone()
            ):
                raise HTTPException(409, "Expired during upload")
            db.execute(
                """INSERT INTO tf_versions(stack_id,serial,lineage,object_key,digest,fence,restored_from)
                VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                (
                    sid,
                    data["serial"],
                    data["lineage"],
                    key,
                    digest,
                    lock["fence"] if lock else None,
                    source,
                ),
            )
