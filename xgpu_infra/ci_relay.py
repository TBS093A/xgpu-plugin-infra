"""Forward trusted gh CLI results from stdin through the local webhook endpoint."""

import hmac
import json
import sys

import httpx

from xgpu_infra.gitops import bindings


def main():
    name = sys.argv[1]
    binding = next(b for b in bindings() if b.repo == name)
    count = 0
    with httpx.Client(base_url="http://127.0.0.1:8000", trust_env=False) as client:
        for run in json.load(sys.stdin)["workflow_runs"]:
            repo = run["repository"]
            if (
                repo["id"] != binding.repo_id
                or repo["full_name"].lower() != name.lower()
            ):
                raise ValueError("Unexpected repository")
            raw = json.dumps({"repository": repo, "workflow_run": run}).encode()
            signature = hmac.digest(
                binding.secret.get_secret_value().encode(), raw, "sha256"
            ).hex()
            response = client.post(
                "/hooks/github",
                content=raw,
                headers={
                    "X-Hub-Signature-256": "sha256=" + signature,
                    "Content-Type": "application/json",
                },
            )
            count += response.raise_for_status().json()["accepted"]
    print(f"Matched {count} workflow runs")


if __name__ == "__main__":
    main()
