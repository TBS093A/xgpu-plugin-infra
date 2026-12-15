"""Consume one trusted job per container. No Docker socket or database access.

A job builds one stack, from a reviewed Git source or from the templates shipped in this image, then
(for an approved template apply, or a ``configure`` run) configures its hosts: the Ansible bootstrap,
and Kubespray for clusters. Every command's output is redacted and streamed to the plugin, which
also serves as the run's heartbeat. Self-contained: runs under ``python -I`` beside nothing but httpx.
"""

import base64
import hashlib
import json
import os
import re
import subprocess
import threading
import time
from pathlib import Path

import httpx

API = "http://xgpu-plugin-infra:8000/internal/terraform/"
ROOT = Path("/work")
TEMPLATES = Path(os.getenv("XGPU_INFRA_TEMPLATES") or "/opt/xgpu/templates")
LIMIT = 16 * 1024 * 1024
TIMEOUTS = {"terraform": 1800, "ansible": 3600, "kubespray": 3 * 3600}
_SKIP = {".terraform", "__pycache__", ".git"}


def tree_digest(root):
    """sha256 over the relative paths and contents of every file below ``root``, in a stable order."""
    root = Path(root)
    digest = hashlib.sha256()
    for path in sorted(p for p in root.rglob("*") if p.is_file() and not _SKIP & set(p.relative_to(root).parts)):
        if path.is_symlink():
            raise ValueError("Unsafe template bundle")
        digest.update(path.relative_to(root).as_posix().encode() + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()


MAINTENANCE = ("health", "backup", "upgrade", "inspect_node", "cordon", "uncordon", "drain", "stop_agent")


def removed_workers(doc):
    prefixes = {"hcloud_server": "hcloud", "aws_instance": "aws"}
    removed = []
    for item in doc.get("resource_changes", []):
        if item.get("type") not in prefixes or "delete" not in item["change"]["actions"]:
            continue
        if item["name"] not in ("worker", "extra_worker") or item["change"]["actions"] != ["delete"]:
            raise ValueError("A cluster resize cannot replace nodes or delete the control plane")
        removed.append(prefixes[item["type"]] + "-" + str(item["change"]["before"]["id"]))
    return removed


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
                    + (item["address"] if item.get("name") in ("worker", "extra_worker") else item["address"].split("[")[0])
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
    for path in ("/usr", "/etc", "/dev", "/work", "/sys", "/proc", str(TEMPLATES)):
        args.extend(["--landlock-rule", "path-beneath:read-file:" + path])
    return [*args, "--", *cmd]


def redactor(secrets):
    """Replace every secret (and its base64 form) in a line; short values are never secrets here."""
    values = sorted({s for s in secrets if s and len(s) >= 8}, key=len, reverse=True)

    def redact(line):
        for value in values:
            line = line.replace(value, "[REDACTED]")
        return line

    return redact


class Log:
    """Batches redacted output lines to the plugin; a silent stage still sends a heartbeat each minute."""

    def __init__(self, send, redact):
        self.send, self.redact = send, redact
        self.lines, self.lock, self.stage = [], threading.Lock(), "CHECKOUT"
        self.stopped = threading.Event()
        self.thread = threading.Thread(target=self._loop, daemon=True)
        self.thread.start()

    def write(self, line):
        with self.lock:
            self.lines.append([self.stage, self.redact(line.rstrip("\n"))[:2000]])

    def flush(self, heartbeat=False):
        with self.lock:
            batch, self.lines = self.lines[:200], self.lines[200:]
        if batch or heartbeat:
            try:
                self.send(batch)
            except httpx.HTTPError:
                with self.lock:
                    self.lines[:0] = batch[-1000:]

    def _loop(self):
        beat = time.monotonic()
        while not self.stopped.wait(2):
            due = time.monotonic() - beat > 60
            self.flush(heartbeat=due)
            beat = time.monotonic() if due else beat

    def close(self):
        self.stopped.set()
        self.thread.join(5)
        for _ in range(10):
            if not self.lines:
                break
            self.flush()


def inventory_contract(outputs):
    """The stack's ``inventory`` and ``network`` outputs, as ``terraform output -json`` returns them."""
    hosts = outputs.get("inventory", {}).get("value") or []
    network = outputs.get("network", {}).get("value") or {}
    return {"inventory": hosts, "network": network}


def snapshot_target(doc, expected):
    nodes = [r for r in doc.get("resource_changes", []) if r["type"] == "hcloud_server"]
    if len(nodes) != 1 or nodes[0]["change"]["actions"] != ["delete"]:
        raise ValueError("A snapshot requires exactly one planned server deletion")
    node = nodes[0]["change"]["before"]
    if "hcloud-" + str(node["id"]) != expected:
        raise ValueError("Snapshot host does not match the previous deployment")
    return node


def take_snapshot(client, node, run, record, log):
    """Stop gracefully, persist the image receipt, then allow Terraform to proceed."""
    path = "servers/" + str(int(node["id"]))
    server = client.get(path).raise_for_status().json()["server"]
    if server["name"] != node["name"] or server["volumes"] or server["status"] not in ("running", "off"):
        raise ValueError("Unexpected server, attached volume or busy host")
    restart = server["status"] == "running"
    try:
        if restart:
            client.post(path + "/actions/shutdown").raise_for_status()
            for _ in range(60):
                if client.get(path).raise_for_status().json()["server"]["status"] == "off":
                    break
                time.sleep(3)
            else:
                raise ValueError("Shutdown timed out. No deletion attempted.")
        result = client.post(path + "/actions/create_image", json={
            "type": "snapshot", "description": node["name"] + " / " + run,
            "labels": {"xgpu-run": run},
        }).raise_for_status().json()
        image_id = int(result["image"]["id"])
        log(f"Creating Hetzner snapshot {image_id}")
        for _ in range(180):
            image = client.get(f"images/{image_id}").raise_for_status().json()["image"]
            if image["status"] == "available":
                if image["type"] != "snapshot" or image["labels"].get("xgpu-run") != run:
                    raise ValueError("Unexpected snapshot metadata")
                if not record({"image_id": image_id, "disk_gb": image["disk_size"], "size_gb": image["image_size"]}):
                    raise ValueError("Snapshot not recorded")
                log(f"Snapshot {image_id} available and recorded")
                return
            if image["status"] != "creating":
                raise ValueError("Snapshot creation failed")
            time.sleep(5)
        raise ValueError("Snapshot timeout. Check retained images in Hetzner.")
    except Exception:
        if restart:
            client.post(path + "/actions/poweron").raise_for_status()
        raise


def transfer_command(mode):
    # The boot disk remains provider-native. Never unpack an archive as root on a running target.
    if mode == "deep":
        return ("tar --one-file-system --numeric-owner --acls --xattrs --sparse "
                "--exclude=./proc --exclude=./sys --exclude=./dev --exclude=./run "
                "--exclude=./etc/xgpu-agent --exclude=./var/lib/xgpu-migration -cpf - .")
    if mode == "medium":
        return ("find usr/bin usr/sbin usr/local/bin usr/local/sbin usr/lib usr/lib64 opt "
                "-xdev -type f \\( -perm /111 -o -name '*.so*' \\) -print0 | "
                "tar --numeric-owner --null --no-recursion -cpf - -T -")
    raise ValueError("Invalid transfer mode")


def transfer(job, inventory, log):
    import ipaddress
    import shlex

    spec = job["migration"]
    hosts = inventory["all"]["hosts"]
    if len(hosts) != 1:
        raise ValueError("Expected one target")
    dest = next(iter(hosts.values()))["ansible_host"]
    key = ROOT / "source_key"
    key.write_text(job["source_key"])
    key.chmod(0o600)

    def remote(user, address, identity, code):
        if user not in ("root", "ubuntu") or not ipaddress.ip_address(address).is_global:
            raise ValueError("Migration requires public VPS addresses")
        return ["ssh", "-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new",
                "-o", "UserKnownHostsFile=/work/known_hosts", "-o", "ConnectTimeout=15",
                "-o", "ServerAliveInterval=20", "-o", "ServerAliveCountMax=3",
                "-i", str(identity), f"{user}@{address}", "sudo -n bash -euo pipefail -c " + shlex.quote(code)]

    if not re.fullmatch(r"[a-f0-9-]{36}", job["id"]) or dest == spec["address"]:
        raise ValueError("Unsafe transfer destination")
    folder = "/var/lib/xgpu-migration/" + job["id"]
    def target(cmd):
        return remote(job["target_user"], dest, ROOT / "id_ed25519", cmd)
    source = remote(spec["user"], spec["address"], key, "cd / && " + transfer_command(spec["mode"]))
    try:
        # Keep payloads off runner storage and logs. A failed transfer remains a partial archive.
        with subprocess.Popen(source, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as reader:
            try:
                write = f"umask 077; mkdir -p {folder}; cd {folder}; cat > payload.part; sha256sum payload.part"
                digest = subprocess.check_output(target(write), stdin=reader.stdout, timeout=3600).split()[0].decode()
                if reader.wait(timeout=30) or not re.fullmatch("[a-f0-9]{64}", digest):
                    raise ValueError("Source archive incomplete. Destination not promoted.")
            finally:
                if reader.poll() is None:
                    reader.kill()
        verify = (f"cd {folder}; echo '{digest}  payload.part' | sha256sum -c - >/dev/null; "
                  "tar -tf payload.part >/dev/null; mv payload.part payload.tar")
        subprocess.run(target(verify), check=True, timeout=900)
        log.write(f"Staged {spec['mode']} archive at {folder}/payload.tar. Verify applications before cutover.")
    finally:
        key.unlink(missing_ok=True)


class Job:
    def __init__(self, job, result, log):
        self.job, self.result, self.log = job, result, log
        self.env = {
            "PATH": "/usr/local/bin:/usr/bin:/bin",
            "HOME": "/work",
            "TMPDIR": "/work",
            "GIT_TERMINAL_PROMPT": "0",
            "TF_IN_AUTOMATION": "1",
            "TF_INPUT": "0",
            "CHECKPOINT_DISABLE": "1",
        }
        self.cwd = ROOT

    def phase(self, name):
        self.result["phase"] = self.log.stage = name

    def capture(self, *cmd, extra=None):
        """Run a command whose stdout is data (never logged); stderr is logged."""
        done = subprocess.run(
            sandbox(cmd),
            cwd=self.cwd,
            env={**self.env, **(extra or {})},
            timeout=240,
            capture_output=True,
            check=False,
        )
        for line in done.stderr.decode(errors="replace").splitlines():
            self.log.write(line)
        done.check_returncode()
        return done.stdout

    def stream(self, *cmd, extra=None, timeout=TIMEOUTS["terraform"], ok=(0,)):
        """Run a command, streaming its merged output to the log; returns the exit code (one of ``ok``)."""
        proc = subprocess.Popen(
            sandbox(cmd),
            cwd=self.cwd,
            env={**self.env, **(extra or {})},
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            errors="replace",
        )
        timer = threading.Timer(timeout, proc.kill)
        timer.start()
        try:
            for line in proc.stdout:
                self.log.write(line)
            code = proc.wait()
        finally:
            timer.cancel()
        if code not in ok:
            raise subprocess.CalledProcessError(code, cmd[0])
        return code

    # --- sources ---------------------------------------------------------------------------------

    def checkout_git(self):
        job = self.job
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
        self.capture("git", "init", "-q", "repo")
        self.cwd = ROOT / "repo"
        self.capture("git", "fetch", "--depth=1", "--no-tags", job["repo"], job["sha"] or "refs/heads/" + job["branch"], extra=git)
        self.capture("git", "checkout", "-q", "--detach", "FETCH_HEAD")
        sha = self.capture("git", "rev-parse", "HEAD").decode().strip()
        if job["sha"] and sha != job["sha"]:
            raise ValueError("Commit changed")
        if any(
            p.is_symlink() or p.name in (".terraform", "terraform.tfstate", "terraform.tfstate.backup")
            for p in self.cwd.rglob("*")
        ):
            raise ValueError("Unsafe repo")
        self.cwd = (self.cwd / job["directory"]).resolve(strict=True)
        if not self.cwd.is_relative_to(ROOT / "repo"):
            raise ValueError("Unsafe directory")
        return sha

    def checkout_template(self):
        """Copy the image's stacks to the writable work tree; the bundle must be the one planned with."""
        bundle = tree_digest(TEMPLATES)
        if bundle != self.job["bundle"]:
            raise ValueError("Template bundle changed")
        self.capture("cp", "-r", str(TEMPLATES / "terraform"), str(ROOT / "repo"))
        self.cwd = ROOT / "repo" / self.job["template"]
        if self.job.get("designer_hcl"):
            (self.cwd / "designer.auto.tfvars").write_text(self.job["designer_hcl"])
        self.log.write(f"template {self.job['template']} bundle {bundle[:12]}")
        return bundle[:40]

    # --- terraform -------------------------------------------------------------------------------

    def init(self):
        self.phase("INIT")
        self.env.update(self.job["env"])
        self.stream("terraform", "init", "-input=false", "-lockfile=readonly", "-no-color")
        metadata = json.loads((self.cwd / ".terraform/terraform.tfstate").read_bytes())
        if metadata["backend"]["type"] != "http" or any(
            metadata["backend"]["config"].get(k)
            for k in ("address", "lock_address", "unlock_address", "username", "password")
        ):
            raise ValueError("Use an empty HTTP backend")
        self.phase("VALIDATE")
        self.stream("terraform", "validate", "-no-color")

    def plan(self, sha):
        self.phase("PLAN")
        flags = {"plan": [], "destroy": ["-destroy"], "drift": ["-refresh-only"]}[self.job["intent"]]
        saved = ROOT / "saved.plan"
        code = self.stream(
            "terraform", "plan", "-input=false", "-no-color", "-detailed-exitcode", "-out=" + str(saved), *flags,
            ok=(0, 2),
        )
        self.phase("SHOW")
        if saved.stat().st_size > LIMIT:
            raise ValueError("Plan too large")
        doc = json.loads(self.capture("terraform", "show", "-json", str(saved)))
        choice = self.job.get("checkpoint")
        notice = ""
        if self.job.get("migration"):
            move = self.job["migration"]
            if any("delete" in change["change"]["actions"] for change in doc["resource_changes"]):
                raise ValueError("A migration may not replace or delete resources")
            notice = f"Migration from {move['source']} ({move['mode']}). Source retained. "
            if move["mode"] != "infrastructure":
                notice += "Private data transfer to a staged archive. No automatic application cutover. "
        if choice == "save":
            snapshot_target(doc, self.job["snapshot_host"])
            notice = "Stop VPS and retain a NEW billable disk snapshot before deletion. "
        elif choice in ("restore", "fast"):
            changes = [r["change"] for r in doc["resource_changes"] if r["type"] == "hcloud_server"]
            if len(changes) != 1 or changes[0]["actions"] != ["create"]:
                raise ValueError("Restore requires a new VPS")
            notice = "Restore snapshot " + self.env["TF_VAR_restore_image"] + (
                " with fresh enrollment only. " if choice == "fast" else " with full bootstrap. "
            )
        self.result.update(
            sha=sha,
            changes=code == 2,
            preview=notice + preview(doc),
            plan=base64.b64encode(saved.read_bytes()).decode(),
        )

    def host_files(self, plan):
        key = ROOT / "id_ed25519"
        key.write_text(self.job["ssh_private_key"])
        key.chmod(0o600)
        inventory = ROOT / "inventory.json"
        variables = plan["inventory"]["all"]["vars"]
        if plan.get("agent"):
            variables.update(xgpu_tower=plan["agent"]["tower"], xgpu_workload_image=plan.get("workload_image"),
                             xgpu_agent_revision=(TEMPLATES / "agent.commit").read_text().strip())
        inventory.write_text(json.dumps(plan["inventory"]))
        ansible = {
            "ANSIBLE_PRIVATE_KEY_FILE": str(key),
            "ANSIBLE_REMOTE_USER": plan["ssh_user"],
            "ANSIBLE_SSH_ARGS": "-o StrictHostKeyChecking=accept-new -o UserKnownHostsFile=/work/known_hosts "
            "-o ControlMaster=auto -o ControlPersist=60s",
            "ANSIBLE_LOCAL_TEMP": "/work/.ansible/tmp",
            "ANSIBLE_FORCE_COLOR": "0",
            "ANSIBLE_NOCOLOR": "1",
            "ANSIBLE_RETRY_FILES_ENABLED": "0",
            "ANSIBLE_STDOUT_CALLBACK": "default",
        }
        return inventory, ansible

    def maintenance(self, inventory, ansible, action, **variables):
        self.phase("ANSIBLE")
        self.stream("ansible-playbook", "-i", str(inventory), str(TEMPLATES / "ansible" / "maintenance.yml"),
                    "-e", json.dumps({"operation": action, **variables}), extra=ansible, timeout=TIMEOUTS["ansible"])

    def apply(self, rpc):
        raw = base64.b64decode(self.job["plan"], validate=True)
        if hashlib.sha256(raw).hexdigest() != self.job["digest"]:
            raise ValueError("Plan mismatch")
        saved = ROOT / "saved.plan"
        saved.write_bytes(raw)
        resize = None
        if self.job.get("template") and self.job["intent"] == "plan" and self.job["template"].endswith("-kubespray"):
            self.phase("SHOW")
            doc = json.loads(self.capture("terraform", "show", "-json", str(saved)))
            removed = removed_workers(doc)
            if removed:
                old = inventory_contract(doc["prior_state"]["values"]["outputs"])
                resize = self.host_files(rpc("resize", {**self.lease(), **old, "removed": removed}))
                self.maintenance(*resize, "resize_check")
        if self.job.get("checkpoint") == "save":
            self.phase("SNAPSHOT")
            doc = json.loads(self.capture("terraform", "show", "-json", str(saved)))
            node = snapshot_target(doc, self.job["snapshot_host"])
            with httpx.Client(base_url="https://api.hetzner.cloud/v1/", timeout=30, trust_env=False,
                              headers={"Authorization": "Bearer " + self.env["HCLOUD_TOKEN"]}) as client:
                take_snapshot(client, node, self.job["id"],
                              lambda data: rpc("snapshot", {**self.lease(), **data}).get("saved"), self.log.write)
        self.phase("APPLY")
        try:
            self.stream("terraform", "apply", "-input=false", "-no-color", str(saved))
        finally:
            rescue = self.cwd / "errored.tfstate"
            if rescue.is_file() and not rescue.is_symlink() and rescue.stat().st_size <= LIMIT:
                self.result["rescue"] = base64.b64encode(rescue.read_bytes()).decode()

        if resize:
            self.maintenance(*resize, "resize_cleanup")

    # --- host configuration ----------------------------------------------------------------------

    def configure(self, rpc):
        """Report the stack's hosts; the plugin answers with the stages to run on them (or none)."""
        self.phase("OUTPUTS")
        outputs = json.loads(self.capture("terraform", "output", "-json", "-no-color"))
        plan = rpc("outputs", {**self.lease(), **inventory_contract(outputs)})
        if plan.get("refused"):
            raise ValueError(plan["refused"])
        if not plan.get("stages"):
            return
        inventory, ansible = self.host_files(plan)
        if self.job["intent"] == "upgrade":
            self.kubespray(plan["kubespray"], inventory, ansible, upgrade=True)
            return
        if plan["stages"] == [self.job["intent"]]:
            self.maintenance(inventory, ansible, self.job["intent"])
            return
        if "ansible" in plan["stages"] and self.job.get("checkpoint") != "fast":
            self.phase("ANSIBLE")
            self.stream(
                "ansible-playbook", "-i", str(inventory), str(TEMPLATES / "ansible" / "bootstrap.yml"),
                extra={**ansible, "ANSIBLE_ROLES_PATH": str(TEMPLATES / "ansible" / "roles")},
                timeout=TIMEOUTS["ansible"],
            )
        if "kubespray" in plan["stages"]:
            self.kubespray(plan["kubespray"], inventory, ansible)
            self.cwd = ROOT
            self.stream("ansible-playbook", "-i", str(inventory), str(TEMPLATES / "ansible" / "gpu.yml"),
                        extra=ansible, timeout=TIMEOUTS["ansible"])

        if self.job.get("source_key"):
            self.phase("TRANSFER")
            transfer(self.job, plan["inventory"], self.log)
        if plan.get("agent"):
            self.phase("AGENT")
            self.enroll(rpc, plan, inventory, ansible)

    def enroll(self, rpc, plan, inventory, ansible):
        # Credentials stay out of inventory, process arguments, log streams and the finish payload.
        from tempfile import TemporaryDirectory

        nodes = rpc("enroll", self.lease())
        hosts = plan["inventory"]["all"]["hosts"]
        cluster = bool(plan.get("workload_image"))
        expected = {name for name, host in hosts.items() if host.get("xgpu_training")}
        if not nodes or set(nodes) != expected:
            raise ValueError("Unexpected enrollment response")
        tokens = [node["token"] for node in nodes.values() if node["token"]]
        previous = self.log.redact
        mask = redactor(tokens + [base64.b64encode(t.encode()).decode() for t in tokens])
        self.log.redact = lambda line: previous(mask(line))
        with TemporaryDirectory(dir=ROOT) as temp:
            folder = Path(temp)
            for name, info in nodes.items():
                token = info["token"]
                if token:
                    (folder / f"{name}.env").write_text(
                        f"XGPU_BACKEND_URL={plan['agent']['tower']}\nXGPU_SERVER_TOKEN={token}\n"
                        f"XGPU_RUNNER={'native' if cluster else 'docker'}\nXGPU_GPUS=auto\n"
                        "XGPU_CAPABILITIES=batch-inference,image-generation,lora-finetune,inference-server\n"
                    )
                if info["collector"]:
                    (folder / f"{name}.json").write_text(json.dumps(info["collector"]))
                hosts[name].update(xgpu_server_id=info["server_id"], xgpu_deliver=bool(token),
                                   xgpu_otel_enabled=bool(info["collector"]), xgpu_delivery_dir=str(folder))
            inventory.write_text(json.dumps(plan["inventory"]))
            self.stream(
                "ansible-playbook", "-i", str(inventory), str(TEMPLATES / "ansible" / ("pods.yml" if cluster else "enroll.yml")),
                extra={**ansible, "ANSIBLE_ROLES_PATH": str(TEMPLATES / "ansible" / "roles")},
                timeout=TIMEOUTS["ansible"],
            )
        self.result["registered"] = True

    def kubespray(self, release, inventory, ansible, *, upgrade=False):
        """Kubespray at the pinned tag, in its own virtualenv (it pins its own Ansible)."""
        self.phase("KUBESPRAY")
        self.cwd = ROOT
        self.stream("git", "clone", "-q", "--depth=1", "--branch", release["version"], release["repository"], "kubespray")
        self.stream("python", "-m", "venv", "kubespray-venv")
        venv = ROOT / "kubespray-venv" / "bin"
        self.stream(str(venv / "pip"), "install", "-q", "--no-cache-dir", "-r", "kubespray/requirements.txt", timeout=900)
        self.cwd = ROOT / "kubespray"
        if upgrade:
            defaults = self.cwd / "roles/kubespray-defaults/defaults/main/main.yml"
            version = re.search(r"""^kube_version:\s*["']?v?(\d+\.\d+\.\d+)["']?\s*(?:#.*)?$""", defaults.read_text(), re.MULTILINE)
            if not version:
                raise ValueError("Unable to determine Kubernetes version from this Kubespray release")
            self.log.write(f"Upgrade via {release['version']} to Kubernetes {version[1]}")
            self.cwd = ROOT
            self.maintenance(inventory, ansible, "upgrade", target_version=version[1])
            self.cwd = ROOT / "kubespray"
            self.phase("KUBESPRAY")
        group_vars = TEMPLATES / "kubespray" / "group_vars"
        self.stream(
            str(venv / "ansible-playbook"), "-i", str(inventory), "upgrade-cluster.yml" if upgrade else "cluster.yml", "--become",
            *(["-e", "serial=1"] if upgrade else []),
            "-e", "@" + str(group_vars / "all.yml"), "-e", "@" + str(group_vars / "k8s_cluster.yml"),
            extra={**ansible, "PATH": str(venv) + ":" + self.env["PATH"]},
            timeout=TIMEOUTS["kubespray"],
        )

        if upgrade:
            self.cwd = ROOT
            self.maintenance(inventory, ansible, "verify_upgrade", target_version=version[1])

    def lease(self):
        return {"id": self.job["id"], "lease": self.job["lease"]}

    def run(self, rpc):
        job = self.job
        sha = self.checkout_template() if job.get("template") else self.checkout_git()
        self.init()
        if job["intent"] in ("configure", *MAINTENANCE):
            self.configure(rpc)
        elif job["plan"]:
            self.apply(rpc)
            if job.get("template"):
                self.configure(rpc)
        else:
            self.plan(sha)
        self.phase("DONE")


def execute(job, result, rpc, log):
    Job(job, result, log).run(rpc)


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
    secrets = [*job["env"].values(), job.get("token") or "", job.get("ssh_private_key") or "", job.get("source_key") or ""]
    redact = redactor([*secrets, *(base64.b64encode(s.encode()).decode() for s in secrets if s)])
    log = Log(lambda lines: rpc("log", {"id": job["id"], "lease": job["lease"], "lines": lines}), redact)
    try:
        execute(job, result, rpc, log)
    except (subprocess.SubprocessError, OSError, ValueError, KeyError, httpx.HTTPError) as exc:
        log.write(f"{result['phase']} failed: {type(exc).__name__}: {exc}")
    finally:
        log.close()
        print(job["id"], result["phase"], flush=True)
        for _ in range(10):
            try:
                rpc("finish", result)
                break
            except httpx.HTTPError:
                time.sleep(5)


if __name__ == "__main__":
    main()
