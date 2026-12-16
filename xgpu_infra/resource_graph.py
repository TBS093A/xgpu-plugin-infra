"""Logical dependencies of bundled designs, independent of canvas positions."""

from xgpu_infra import designer, enrollment, templates, workloads


def build(definition, pins, *, draft=False):  # noqa: C901
    """Emit a DAG in dependency order. Only include resolved software."""
    design = definition["design"]
    aws = definition["provider"] == "aws"
    nat = design["mode"] == "nat"
    lan = aws or design["mode"] == "private_lan"
    nodes = {}
    edges = []

    def add(key, kind, label, detail, *parents):
        if key in nodes or any(p not in nodes for p in parents):
            raise ValueError(f"Invalid dependency order for {key}")
        nodes[key] = {"id": key, "kind": kind, "label": label, "detail": detail}
        edges.extend({"from": parent, "to": key} for parent in parents)

    if lan:
        add("network", "network", "AWS VPC" if aws else "Hetzner LAN", design["cidr"])
        add("subnet", "network", "Node subnet", design["subnet"], "network")
    add(
        "firewall",
        "security",
        "Security group" if aws else "Firewall",
        "Node access",
        *(["network"] if aws else []),
    )
    add("key", "security", "SSH key", "Runner access")
    deps = ["firewall", "key"]
    if lan:
        deps.append("subnet")
    if aws:
        add("internet", "network", "Internet gateway", "Public routing", "network")
        if nat:
            add("edge", "network", "Public subnet", design["edge"], "network")
            add("nat", "network", "NAT gateway", "Outbound access", "edge", "internet")
            add("jump", "compute", "Bastion", "SSH access", "edge", "internet", "key")
            deps.extend(["nat", "jump"])
        else:
            deps.append("internet")

    workers = []
    for p in sorted(
        definition["pools"],
        key=lambda p: (p["role"] != "control_plane", p.get("slot", 0)),
    ):
        role = p["role"]
        slot = p.get("slot", 0)
        key = f"pool{slot}" if slot else role
        label = {
            "control_plane": "Control plane",
            "vps": "VPS",
            "worker": f"Pool {slot}" if slot else "Main pool",
        }[role]
        detail = f"{p['count']} × {p['type'].get('sku') or 'Select type'}"
        if role != "control_plane":
            detail += " · " + (
                p.get("consumer") or definition.get("consumer") or "free"
            )
            workers.append((key, str(slot)))
        add(key, "compute", label, detail, *deps)

    if definition["kind"] == "kubespray":
        add(
            "cluster",
            "cluster",
            "Kubernetes",
            "Kubespray",
            "control_plane",
            *(key for key, _ in workers),
        )
    for key, slot in workers:
        for name, version in pins.get(slot, {}).items():
            item = workloads.BUNDLED[name]
            parents = [key]
            if "cluster" in nodes and name in ("infra.agent", "infra.collector"):
                parents.append("cluster")
            parents.extend(f"{key}/{dep}" for dep in item.requires)
            add(
                f"{key}/{name}",
                "software",
                item.display_name,
                f"{nodes[key]['label']} · v{version}",
                *parents,
            )
    return {"schema": 1, "draft": draft, "nodes": list(nodes.values()), "edges": edges}


def preview(ctx, definition, *, draft=False):
    with ctx.svc.store.state_connection() as db:
        collector = enrollment.endpoints(db, ctx.project_id)["collector"]
    return build(definition, workloads.resolve(definition, collector), draft=draft)


def draft_graph(ctx, inp):
    template = templates.get(inp.template)
    body = workloads.draft_body(inp)
    planes = body["planes"]
    pools = [{"role": "control_plane", "count": planes, "type": {}}] if planes else []
    pools.extend(
        dict(p, role="worker" if planes else "vps", type={}) for p in body["pools"]
    )
    design = designer.Design.model_validate(body["design"])
    design.check(
        template.provider, template.kind, sum(p["count"] for p in body["pools"]), planes
    )
    if template.provider == "hetzner" and len(body["pools"]) > 1:
        designer.check_worker_subnet(
            design, [workloads.DraftPool.model_validate(p) for p in body["pools"][1:]]
        )
    return preview(
        ctx,
        {
            "provider": template.provider,
            "kind": template.kind,
            "design": body["design"],
            "pools": pools,
        },
        draft=True,
    )
