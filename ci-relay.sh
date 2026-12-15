#!/usr/bin/env bash
# Run as the local gh user on a Docker host without inbound GitHub connectivity.
set -euo pipefail
repo="${1:?expected owner/repository}"
[[ "$repo" =~ ^[A-Za-z0-9-]+/[A-Za-z0-9_.-]+$ ]] || exit 2
container="${INFRA_CONTAINER:-xgpu-xgpu-plugin-infra-1}"
helper="$(dirname "$0")/ci_evidence.py"
previous=""
while true; do
  if data=$(gh api "repos/$repo/actions/runs?per_page=100" --jq '{workflow_runs:[.workflow_runs[]|{id,run_attempt,path,event,head_sha,status,conclusion,created_at,updated_at,repository:{id:.repository.id,full_name:.repository.full_name},pull_requests:[.pull_requests[]?|{number,base:{ref:.base.ref}}]}]}'); then
    digest=$(printf '%s' "$data" | sha256sum)
    if [[ "$previous" != "$digest" ]]; then
      if printf '%s' "$data" | python3 "$helper" "$repo" | docker exec -i "$container" python -m xgpu_infra.ci_relay "$repo"; then
        previous="$digest"
      elif [[ "${2:-}" == "--once" ]]; then exit 1; fi
    fi
  elif [[ "${2:-}" == "--once" ]]; then exit 1; fi
  if [[ "${2:-}" == "--once" ]]; then break; fi
  sleep 120
done
