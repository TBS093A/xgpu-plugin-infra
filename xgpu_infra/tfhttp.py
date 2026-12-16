"""Private Terraform HTTP transport and operator commands."""

import argparse
import hmac
import json
import os
import secrets
import time
from uuid import UUID

import psycopg
from botocore.exceptions import BotoCoreError, ClientError
from cryptography.exceptions import InvalidTag
from fastapi import Depends, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.security import HTTPBasic
from starlette.concurrency import run_in_threadpool

from xgpu_infra.tfstate import LIMIT, Backend, identity


def signature(key, target, runner):
    message = "/".join(map(str, (*target, runner)))
    return hmac.digest(key, message.encode(), "sha256").hex()


def issue(key, target, ttl=3600, readonly=False):
    runner = f"{int(time.time()) + ttl}-{secrets.token_hex(16)}"
    if readonly:
        runner += '-read'
    return runner, signature(key, target, runner)


AUTH = Depends(HTTPBasic())


def install(app, store):  # noqa: C901
    config = os.getenv("XGPU_TF_CONFIG_FILE")
    if not config:
        return
    backend = Backend(store.state_connection, config)

    @app.api_route(
        "/terraform/{project}/{environment}/{stack}",
        methods=["GET", "POST", "LOCK", "UNLOCK"],
        include_in_schema=False,
    )
    async def state(
        project: int,
        environment: str,
        stack: str,
        request: Request,
        auth=AUTH,
    ):
        target = identity(project, environment, stack)
        expires, _, _ = auth.username.partition("-")
        if (
            not hmac.compare_digest(
                signature(backend.signing, target, auth.username), auth.password
            )
            or not expires.isdigit()
            or len(expires) > 12
            or int(expires) <= time.time()
        ):
            raise HTTPException(403)
        method = request.method
        if method == "POST" and auth.username.endswith("-read"):
            raise HTTPException(403)
        raw = bytearray()
        async for part in request.stream():
            if len(raw) + len(part) > (LIMIT if method == "POST" else 16384):
                raise HTTPException(413)
            raw.extend(part)
        lock_id = request.query_params.get("ID")
        if method in ("LOCK", "UNLOCK"):
            try:
                lock_id = str(UUID(str(json.loads(raw)["ID"])))
            except (ValueError, TypeError, KeyError, RecursionError):
                raise HTTPException(400, "Invalid lock") from None
        try:
            result = await run_in_threadpool(
                backend.transact,
                target,
                method,
                runner=auth.username,
                expires=int(expires),
                lock_id=lock_id,
                raw=bytes(raw),
            )
        except HTTPException:
            raise
        except (
            psycopg.Error,
            BotoCoreError,
            ClientError,
            InvalidTag,
            ValueError,
            OSError,
        ):
            raise HTTPException(503, "State storage unavailable") from None
        if isinstance(result, dict):
            return JSONResponse(result, status_code=423)
        return Response(
            result, media_type="application/json", headers={"Cache-Control": "no-store"}
        )


def main():
    from xgpu_infra.postgres import PostgresInventoryStore

    parser = argparse.ArgumentParser()
    parser.add_argument("command", choices=["issue", "restore", "release", "inspect"])
    parser.add_argument("project", type=int)
    parser.add_argument("environment")
    parser.add_argument("stack")
    parser.add_argument("--expected", type=int)
    parser.add_argument("--source", type=int, help="old serial or expired fence")
    args = parser.parse_args()
    target = identity(args.project, args.environment, args.stack)
    store = PostgresInventoryStore(os.environ["XGPU_INFRA_DSN"])
    backend = Backend(store.state_connection, os.environ["XGPU_TF_CONFIG_FILE"])
    with store.state_connection() as db:
        row = db.execute(
            """SELECT l.fence,l.expires,(SELECT max(serial) FROM tf_versions WHERE stack_id=s.id)
            FROM environments e LEFT JOIN tf_stacks s ON e.project_id=s.project_id AND e.name=s.environment AND s.stack=%s
            LEFT JOIN tf_locks l ON s.id=l.stack_id AND l.released IS NULL
            WHERE e.project_id=%s AND e.name=%s""",
            (args.stack, *target[:2]),
        ).fetchone()
        if row is None:
            parser.error("Unknown environment")
    if args.command == "inspect":
        print(dict(zip(("fence", "expires", "serial"), row)))
    elif args.command == "issue":
        runner, password = issue(backend.signing, target)
        address = "http://xgpu-plugin-infra:8000/terraform/" + "/".join(
            map(str, target)
        )
        for field in ("ADDRESS", "LOCK_ADDRESS", "UNLOCK_ADDRESS"):
            print(f"TF_HTTP_{field}={address}")
        print(f"TF_HTTP_USERNAME={runner}\nTF_HTTP_PASSWORD={password}")
    else:
        if args.expected is None or args.source is None:
            parser.error("Specify --expected and --source")
        backend.transact(
            target, args.command, expected=args.expected, source=args.source
        )


if __name__ == "__main__":
    main()
