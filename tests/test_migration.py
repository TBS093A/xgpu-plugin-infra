import copy
import subprocess
import tarfile

import pytest

from xgpu_infra import migration, worker


def source():
    return {"project_id": 1, "name": "west", "kind": "vps", "nodes": 1, "provider": "hetzner", "consumer": "core",
            "pools": [{"role": "vps", "count": 1, "type": {"architecture": "x86", "vcpus": 2, "ram_mib": 4096}}]}


@pytest.mark.parametrize("mode", migration.MODES)
def test_preserve_workload_shape_and_source(mode):
    old = source()
    new = {**copy.deepcopy(old), "name": "east", "provider": "aws"}
    migration.validate(old, new, mode)
    for field, value in (("project_id", 9), ("name", "west"), ("consumer", "artex"), ("provider", "hetzner")):
        with pytest.raises(ValueError):
            migration.validate(old, {**new, field: value}, mode)
    new["pools"][0]["type"]["vcpus"] = 1
    with pytest.raises(ValueError):
        migration.validate(old, new, mode)
    assert old == source()


def test_enforce_architecture_compatibility_for_binary_transfers():
    old = source()
    new = {**copy.deepcopy(old), "name": "east", "provider": "aws"}
    new["pools"][0]["type"]["architecture"] = "arm64"
    for mode in ("medium", "deep"):
        with pytest.raises(ValueError):
            migration.validate(old, new, mode)
    migration.validate(old, new, "infrastructure")


@pytest.mark.parametrize("mode", ["medium", "deep"])
def test_real_archive_selection(tmp_path, mode):
    import io

    for folder in ["usr/bin", "usr/sbin", "usr/local/bin", "usr/local/sbin", "usr/lib", "usr/lib64", "opt", "etc/xgpu-agent"]:
        (tmp_path / folder).mkdir(parents=True, exist_ok=True)
    (tmp_path / "usr/bin/app").touch(mode=0o755)
    (tmp_path / "usr/lib/app.so").touch()
    (tmp_path / "opt/data").touch()
    (tmp_path / "etc/xgpu-agent/agent.env").touch()
    raw = subprocess.check_output(["bash", "-euo", "pipefail", "-c", worker.transfer_command(mode)], cwd=tmp_path)
    with tarfile.open(fileobj=io.BytesIO(raw)) as archive:
        files = {path.removeprefix("./") for path in archive.getnames()}
    assert {"usr/bin/app", "usr/lib/app.so"} <= files
    assert ("opt/data" in files) == (mode == "deep")
    assert "etc/xgpu-agent/agent.env" not in files
