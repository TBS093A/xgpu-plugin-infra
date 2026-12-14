"""Consume one trusted job per container. No Docker socket or database access."""

import base64
import hashlib
import json
import os
import subprocess
import time
from pathlib import Path

import httpx

API = "http://xgpu-plugin-infra:8000/internal/terraform/"
ROOT = Path("/work")
LIMIT = 16 * 1024 * 1024


def preview(doc):
    rows = []
    for group in ("resource_changes", "resource_drift"):
        for item in doc.get(group, []):
            actions = item["change"]["actions"]
            if actions != ["no-op"]:
                rows.append(
                    ("drift " if group == "resource_drift" else "")
                    + "/".join(actions)
                    + " "
                    + item["address"].split("[")[0]
                )
    for name, item in doc.get("output_changes", {}).items():
        if item["actions"] != ["no-op"]:
            rows.append("output " + name)
    summary = ", ".join(rows)
    if len(summary) > 4000:
        raise ValueError("Split this plan before review")
    return summary or "No changes"


def sandbox(cmd):
    # Fail closed on hosts without Landlock. Queue credentials live under /run.
    args = ["setpriv", "--no-new-privs", "--landlock-access", "fs:read-file"]
    for path in ("/usr", "/etc", "/dev", "/work", "/sys"):
        args.extend(["--landlock-rule", "path-beneath:read-file:" + path])
    return [*args, "--", *cmd]


def execute(job, result):
    env = {
        "PATH": "/usr/local/bin:/usr/bin:/bin",
        "HOME": "/work",
        "TMPDIR": "/work",
        "GIT_TERMINAL_PROMPT": "0",
        "TF_IN_AUTOMATION": "1",
        "TF_INPUT": "0",
        "CHECKPOINT_DISABLE": "1",
    }
    cwd = ROOT

    def run(*cmd, extra=None):
        return subprocess.run(
            sandbox(cmd),
            cwd=cwd,
            env={**env, **(extra or {})},
            timeout=240,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            check=True,
        ).stdout

    git = {
        "GIT_CONFIG_COUNT": "1",
        "GIT_CONFIG_KEY_0": "http.followRedirects",
        "GIT_CONFIG_VALUE_0": "false",
    }
    if job["token"]:
        token = base64.b64encode(("x-access-token:" + job["token"]).encode()).decode()
        git.update(
            GIT_CONFIG_COUNT="2",
            GIT_CONFIG_KEY_1="http.extraHeader",
            GIT_CONFIG_VALUE_1="Authorization: Basic " + token,
        )
    run("git", "init", "-q", "repo")
    cwd = ROOT / "repo"
    run(
        "git",
        "fetch",
        "--depth=1",
        "--no-tags",
        job["repo"],
        job["sha"] or "refs/heads/" + job["branch"],
        extra=git,
    )
    run("git", "checkout", "-q", "--detach", "FETCH_HEAD")
    sha = run("git", "rev-parse", "HEAD").decode().strip()
    if job["sha"] and sha != job["sha"]:
        raise ValueError("Commit changed")
    if any(
        p.is_symlink()
        or p.name in (".terraform", "terraform.tfstate", "terraform.tfstate.backup")
        for p in cwd.rglob("*")
    ):
        raise ValueError("Unsafe repo")
    cwd = (cwd / job["directory"]).resolve(strict=True)
    if not cwd.is_relative_to(ROOT / "repo"):
        raise ValueError("Unsafe directory")
    result["phase"] = "INIT"
    env.update(job["env"])
    run("terraform", "init", "-input=false", "-lockfile=readonly", "-no-color")
    metadata = json.loads((cwd / ".terraform/terraform.tfstate").read_bytes())
    if metadata["backend"]["type"] != "http" or any(
        metadata["backend"]["config"].get(k)
        for k in ("address", "lock_address", "unlock_address", "username", "password")
    ):
        raise ValueError("Use an empty HTTP backend")
    result["phase"] = "VALIDATE"
    run("terraform", "validate", "-no-color")
    plan = ROOT / "saved.plan"
    if job["plan"]:
        raw = base64.b64decode(job["plan"], validate=True)
        if hashlib.sha256(raw).hexdigest() != job["digest"]:
            raise ValueError("Plan mismatch")
        plan.write_bytes(raw)
        result["phase"] = "APPLY"
        try:
            run("terraform", "apply", "-input=false", "-no-color", str(plan))
        finally:
            rescue = cwd / "errored.tfstate"
            if (
                rescue.is_file()
                and not rescue.is_symlink()
                and rescue.stat().st_size <= LIMIT
            ):
                result["rescue"] = base64.b64encode(rescue.read_bytes()).decode()
    else:
        result["phase"] = "PLAN"
        flags = {"plan": [], "destroy": ["-destroy"], "drift": ["-refresh-only"]}[
            job["intent"]
        ]
        try:
            run(
                "terraform",
                "plan",
                "-input=false",
                "-no-color",
                "-detailed-exitcode",
                "-out=" + str(plan),
                *flags,
            )
            changes = False
        except subprocess.CalledProcessError as exc:
            if exc.returncode != 2:
                raise
            changes = True
        result["phase"] = "SHOW"
        if plan.stat().st_size > LIMIT:
            raise ValueError("Plan too large")
        doc = json.loads(run("terraform", "show", "-json", str(plan)))
        result.update(
            sha=sha,
            changes=changes,
            preview=preview(doc),
            plan=base64.b64encode(plan.read_bytes()).decode(),
        )
    result["phase"] = "DONE"


def main():
    key = Path("/run/secrets/tf_worker").read_text().strip()

    def rpc(action, data):
        return (
            httpx.post(
                API + action,
                headers={"Authorization": "Bearer " + key},
                json=data,
                timeout=60,
                trust_env=False,
            )
            .raise_for_status()
            .json()
        )

    while True:
        try:
            job = rpc("claim", {})
            if job:
                break
        except httpx.HTTPError:
            print("Queue unavailable", flush=True)
        time.sleep(5)
    os.umask(0o077)
    result = {"id": job["id"], "lease": job["lease"], "phase": "CHECKOUT"}
    try:
        execute(job, result)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError):
        pass
    finally:
        print(job["id"], result["phase"], flush=True)
        for _ in range(10):
            try:
                rpc("finish", result)
                break
            except httpx.HTTPError:
                time.sleep(5)


if __name__ == "__main__":
    main()
