"""Constrain cluster operations to the project, environment and current Terraform hosts."""

import json

from xgpu_infra import provisioned

NODE_ACTIONS = ("inspect_node", "cordon", "uncordon", "drain", "stop_agent")
MAINTENANCE = ("health", "backup", "upgrade", *NODE_ACTIONS)


def policy(store, row, release):
    action = row["intent"]
    result = {"stages": [action]}
    # Rebuild from current state on claim. A change invalidates the signed-off target.
    requested = json.loads(row["pinned"]) if row.get("pinned") else row
    if action in NODE_ACTIONS:
        uid = requested.get("node_uid")
        machine = store.get_machine(uid) if isinstance(uid, str) and uid else None
        if (
            not machine
            or machine.owner_project_id != row["project_id"]
            or machine.labels.get("xgpu-environment") != row["environment"]
            or machine.labels.get("xgpu-role") not in ("control_plane", "worker")
            or (action != "inspect_node" and machine.labels["xgpu-role"] != "worker")
        ):
            raise ValueError("Select a current worker from this environment")
        if action == "stop_agent":
            if (
                not machine.core_server_id
                or machine.consumer.value != "core"
                or machine.management_mode.value != "managed"
            ):
                raise ValueError("Select a managed training agent")
            result["server_id"] = machine.core_server_id
        result.update(
            node_uid=uid, node_name=machine.name, node_address=machine.address
        )
    if action == "upgrade":
        if requested.get("release") != release["version"]:
            raise ValueError("The project release changed. Review the upgrade again.")
        result.update(release=release["version"], kubespray=release)
    return result


def operation(definition, built, pinned):
    action = pinned["stages"][0]
    inventory = provisioned.ansible_inventory(
        definition, pinned["template"], built, cluster=True
    )
    if action in NODE_ACTIONS:
        match = next(
            (h for h in built.inventory if h.external_uid == pinned["node_uid"]), None
        )
        if (
            not match
            or match.name != pinned["node_name"]
            or match.address != pinned["node_address"]
            or (action != "inspect_node" and match.role != "worker")
        ):
            raise ValueError("The selected node changed. Refresh the environment.")
        inventory["all"]["vars"].update(
            xgpu_target=match.name, xgpu_server=pinned.get("server_id")
        )
    return {
        "stages": [action],
        "ssh_user": pinned["ssh_user"],
        "inventory": inventory,
        "kubespray": pinned.get("kubespray"),
    }


def resize(store, row, data):
    """Validate the pre-apply inventory and the IDs of workers being removed."""
    definition = json.loads(row["definition"])
    if (
        not row["template"]
        or row["intent"] != "plan"
        or definition["kind"] != "kubespray"
    ):
        raise ValueError("Expected an approved cluster resize")
    built = provisioned.Outputs.model_validate(data)
    removed = set(data["removed"])
    if not removed or not removed.issubset(
        {h.external_uid for h in built.inventory if h.role == "worker"}
    ):
        raise ValueError("Unknown worker in Terraform plan")
    remaining = built.model_copy(
        update={
            "inventory": tuple(
                h for h in built.inventory if h.external_uid not in removed
            )
        }
    )
    remaining.check(definition, destroyed=False)
    retiring = []
    for host in built.inventory:
        machine = store.get_machine(host.external_uid)
        if (
            not machine
            or machine.owner_project_id != row["project_id"]
            or machine.name != host.name
            or machine.address != host.address
            or machine.labels.get("xgpu-environment") != row["environment"]
            or machine.labels.get("xgpu-role") != host.role
        ):
            raise ValueError("Cluster inventory changed")
        if host.external_uid in removed:
            if (
                machine.management_mode.value != "managed"
                or machine.consumer.value not in ("core", "unassigned")
            ):
                raise ValueError("Release the worker before reducing capacity")
            retiring.append({"name": host.name, "server": machine.core_server_id or 0})
    inventory = provisioned.ansible_inventory(
        definition, row["template"], built, cluster=True
    )
    inventory["all"]["vars"]["xgpu_retiring"] = retiring
    return {"inventory": inventory, "ssh_user": json.loads(row["pinned"])["ssh_user"]}
