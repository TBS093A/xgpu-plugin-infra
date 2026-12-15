"""Cross-provider deployment into a separate environment. Never change the source."""
import json
import os

from xgpu_infra import templates

MODES = ("infrastructure", "medium", "deep")


def validate(source, target, mode):
    if mode not in MODES or source["name"] == target["name"] or source["project_id"] != target["project_id"]:
        raise ValueError("Choose a new target in the same project")
    if source["provider"] == target["provider"] or source["kind"] != target["kind"]:
        raise ValueError("Use the same topology on another provider")
    if source["consumer"] != target["consumer"]:
        raise ValueError("Preserve the workload destination")
    if mode != "infrastructure" and (source["kind"] != "vps" or source["nodes"] != 1):
        raise ValueError("File transfer requires a single VPS. Use infrastructure mode for clusters.")
    def indexed(d):
        return {(p["role"], p.get("slot", 0)): p for p in d["pools"]}
    before, after = indexed(source), indexed(target)
    if before.keys() != after.keys():
        raise ValueError("Preserve all source pools")
    for slot, old in before.items():
        new = after[slot]
        if (old["count"], old.get("consumer")) != (new["count"], new.get("consumer")):
            raise ValueError("Pool sizes and destinations must match")
        a, b = old["type"], new["type"]
        if any((b.get(k) or 0) < (a.get(k) or 0) for k in ("vcpus", "ram_mib", "gpu_count")):
            raise ValueError("Choose equivalent or larger CPU, RAM and GPU capacity")
        if mode != "infrastructure" and (not a.get("architecture") or a["architecture"] != b.get("architecture")):
            raise ValueError("Binary transfer needs a matching CPU architecture")
    if mode != "infrastructure" and (target.get("design") or {}).get("mode") == "nat":
        raise ValueError("Transfer needs direct runner SSH access")


def policy(db, row, target):
    stored = json.loads(row.get("pinned") or "{}").get("migration") or {}
    mode = stored.get("mode") or row.get("migration_mode")
    if not mode:
        return {}
    name = stored.get("source") or row.get("migration_source")
    if row["intent"] != "plan" or row["stack"] != "main" or row["revision"] != 1:
        raise ValueError("Migrate into a new main stack")
    pid = row["project_id"]
    result = db.execute("SELECT definition FROM environments WHERE project_id=%s AND name=%s",
                        (pid, name)).fetchone()
    if not result:
        raise ValueError("Unknown source environment")
    source = json.loads(result["definition"])
    validate(source, target, mode)
    spec = {"mode": mode, "source": name, "revision": source["revision"]}
    if mode != "infrastructure":
        allowed = f"{pid}/{name}/{target['name']}/{mode}"
        if allowed not in os.getenv("XGPU_MIGRATION_TRANSFERS", "").split(","):
            raise ValueError("Operator must authorize this exact source, destination and transfer mode")
        last = db.execute("""SELECT status,hosts,revision,template FROM tf_runs WHERE project_id=%s
            AND environment=%s AND stack='main' AND status NOT IN ('NO_CHANGES','REVIEW','SUPERSEDED','FAILED')
            ORDER BY created DESC LIMIT 1""", (pid, name)).fetchone()
        template = templates.for_environment(source)
        if not last or last["status"] != "CONFIGURED" or last["template"] != template.id or last["revision"] != source["revision"]:
            raise ValueError("A configured source with a matching template is required")
        hosts = json.loads(last["hosts"])
        if len(hosts) != 1 or hosts[0]["role"] != "vps":
            raise ValueError("Source VPS missing")
        spec.update(address=hosts[0]["address"], uid=hosts[0]["external_uid"], user=template.ssh_user)
    return {"migration": spec}
