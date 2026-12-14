"""Filter GitHub CLI data on the relay host. Never forward the workflow log."""

import json
import re
import subprocess
import sys


def gh(*args):
    return subprocess.check_output(
        ["gh", *args], text=True, timeout=30, stderr=subprocess.DEVNULL
    )


def scan(log):
    items = []
    scanned = False
    for line in log.splitlines():
        if "\tScan infrastructure with Trivy (" not in line:
            continue
        if "Failures:" in line or "Tests:" in line:
            scanned = True
        match = re.search(r"Z ([A-Z0-9-]+-\d{3,8}) \((HIGH|CRITICAL)\):", line)
        if match:
            items.append({"id": match[1], "severity": match[2]})
    return (
        {"findings": items[:100], "truncated": len(items) > 100}
        if scanned or items
        else {}
    )


def enrich(repo, runs):
    for run in runs[:20]:
        match = re.fullmatch(
            r"\.github/workflows/xgpu-p(\d+)-([a-z][a-z0-9-]{0,47})-(?:pre-merge|post-merge|release)\.yml",
            run["path"],
        )
        if (
            not match
            or run["status"] != "completed"
            or not re.fullmatch("[a-f0-9]{40}", run["head_sha"])
        ):
            continue
        evidence = {}
        root = f"projects/{match[1]}/environments/{match[2]}"
        try:
            entries = json.loads(
                gh("api", f"repos/{repo}/contents/{root}?ref={run['head_sha']}")
            )
            evidence["stacks"] = [
                entry["name"]
                for entry in entries
                if entry["type"] == "dir"
                and entry["name"] != "modules"
                and re.fullmatch("[a-z][a-z0-9-]{0,63}", entry["name"])
            ]
        except (subprocess.SubprocessError, ValueError):
            pass
        try:
            evidence.update(
                scan(
                    gh(
                        "run",
                        "view",
                        str(run["id"]),
                        "-R",
                        repo,
                        "--attempt",
                        str(run["run_attempt"]),
                        "--log",
                    )
                )
            )
        except (subprocess.SubprocessError, ValueError):
            pass
        run["evidence"] = evidence


if __name__ == "__main__":
    data = json.load(sys.stdin)
    enrich(sys.argv[1], data["workflow_runs"])
    print(json.dumps(data))
