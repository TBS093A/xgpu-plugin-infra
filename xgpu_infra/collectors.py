"""Versioned OpenTelemetry & NVIDIA DCGM collector profiles for VM, bare-metal, and Kubernetes (OBS01).

Key invariants:
- Collector runs alongside the XGPU agent (never embedding a TSDB inside the agent).
- Supports ``vm``, ``bare-metal``, and ``kubernetes`` (DaemonSet) deployment profiles.
- Preserves multiline exception tracebacks via regex line-start reassembly.
- Avoids duplicate scrapes/log sources (validates unique receiver and pipeline names).
- Marks unavailable hardware metrics (e.g. GPU metrics on CPU-only hosts) explicitly as
  ``unsupported`` rather than emitting misleading zeros.
- Configures a bounded disk-backed retry/sending queue for short network outages (no false
  ``exactly-once`` claim; overflow is explicitly metered).
"""

from __future__ import annotations

import enum
import json
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlsplit


class TargetKind(str, enum.Enum):
    VM = "vm"
    BARE_METAL = "bare-metal"
    KUBERNETES = "kubernetes"


COLLECTOR_PROFILE_VERSION = "1.1.0"


@dataclass(frozen=True)
class CollectorProfileRequest:
    target_kind: TargetKind
    site: str
    otlp_gateway_endpoint: str
    project_id: int | None = None
    has_nvidia_gpu: bool = False
    server_id: int | None = None
    bearer_auth: bool = False
    dcgm_endpoint: str = "http://127.0.0.1:9400/metrics"
    scrape_interval_seconds: int = 15
    buffer_max_mb: int = 256
    buffer_max_age_seconds: int = 600
    retention_days: int = 14
    redact_keys: tuple[str, ...] = ("authorization", "token", "secret", "password", "api_key")


def render_collector_profile(req: CollectorProfileRequest) -> dict[str, Any]:  # noqa: C901
    """Build a versioned, deduplicated OTel collector profile + deployment unit (OBS01)."""
    endpoint = urlsplit(req.otlp_gateway_endpoint)
    if (endpoint.scheme not in {"https", "http"} or not endpoint.hostname or endpoint.username is not None
            or endpoint.query or endpoint.fragment or "$" in req.otlp_gateway_endpoint or "$" in req.site):
        raise ValueError("Provide a gateway base URL without credentials or interpolation")
    if req.bearer_auth and endpoint.scheme != "https":
        raise ValueError("Bearer authentication requires HTTPS")
    if req.server_id is not None and (req.server_id <= 0 or req.target_kind == TargetKind.KUBERNETES):
        raise ValueError("A positive server ID may only be set on an individual host")
    if req.scrape_interval_seconds < 5 or req.scrape_interval_seconds > 300:
        raise ValueError("scrape_interval_seconds must be between 5 and 300")
    if req.buffer_max_mb < 16 or req.buffer_max_mb > 16384:
        raise ValueError("buffer_max_mb must be between 16 and 16384")

    receivers: dict[str, Any] = {
        "otlp": {
            "protocols": {"grpc": {"endpoint": "127.0.0.1:4317"}, "http": {"endpoint": "127.0.0.1:4318"}},
        },
        "hostmetrics": {
            "collection_interval": f"{req.scrape_interval_seconds}s",
            "scrapers": {
                "cpu": {},
                "memory": {},
                "disk": {},
                "network": {},
                "load": {},
            },
        },
    }

    metrics_receivers = ["otlp", "hostmetrics"]
    logs_receivers: list[str] = ["otlp"]
    metric_capabilities: dict[str, str] = {
        "cpu": "supported",
        "memory": "supported",
        "disk": "supported",
        "network": "supported",
        "gpu": "supported" if req.has_nvidia_gpu else "unsupported",
    }

    if req.has_nvidia_gpu:
        target = req.dcgm_endpoint.removeprefix("http://").removesuffix("/metrics")
        if req.target_kind == TargetKind.KUBERNETES and target == "127.0.0.1:9400":
            target = "${env:K8S_NODE_IP}:9400"
        receivers["prometheus/dcgm"] = {
            "config": {
                "scrape_configs": [
                    {
                        "job_name": "nvidia-dcgm",
                        "scrape_interval": f"{req.scrape_interval_seconds}s",
                        "static_configs": [{"targets": [target]}],
                    }
                ]
            }
        }
        metrics_receivers.append("prometheus/dcgm")

    multiline_operator = {
        "type": "recombine",
        "combine_field": "body",
        "is_first_entry": r'body matches "^(\\d{4}-\\d{2}-\\d{2}|\\{|Traceback \\(most recent call last\\):|[A-Z]+\\s)"',
        "max_log_size": 65536,
    }

    if req.target_kind == TargetKind.KUBERNETES:
        receivers["hostmetrics"]["root_path"] = "/hostfs"
        receivers["filelog/containers"] = {
            "include": ["/var/log/pods/*/*/*.log"],
            "include_file_path": True,
            "operators": [
                {"type": "container", "id": "container-parser"},
                multiline_operator,
            ],
        }
        logs_receivers.append("filelog/containers")
    else:
        receivers["journald/host"] = {
            "units": ["xgpu-agent", "docker"],
            "operators": [multiline_operator],
        }
        logs_receivers.append("journald/host")

    # Enforce zero duplicate receiver bindings across pipelines
    assert len(metrics_receivers) == len(set(metrics_receivers))
    assert len(logs_receivers) == len(set(logs_receivers))

    processors: dict[str, Any] = {
        "memory_limiter": {"check_interval": "2s", "limit_mib": max(128, req.buffer_max_mb)},
        "batch": {"send_batch_size": 1024, "timeout": "5s"},
        "resource": {
            "attributes": [
                *([{"key": "xgpu.server_id", "value": str(req.server_id), "action": "upsert"}]
                  if req.server_id is not None else []),
                {"key": "xgpu.site", "value": req.site, "action": "upsert"},
                {"key": "xgpu.target_kind", "value": req.target_kind.value, "action": "upsert"},
                *(
                    [{"key": "xgpu.project_id", "value": str(req.project_id), "action": "upsert"}]
                    if req.project_id is not None
                    else []
                ),
            ]
        },
        "redaction": {
            "allow_all_keys": True,
            "blocked_values": [f"(?i)({key})\\s*[:=]\\s*\\S+" for key in req.redact_keys],
        },
    }

    if req.target_kind == TargetKind.KUBERNETES:
        processors["resource"]["attributes"].append(
            {"key": "k8s.node.name", "value": "${env:K8S_NODE_NAME}", "action": "upsert"}
        )

    exporters: dict[str, Any] = {
        "otlphttp/gateway": {
            "endpoint": req.otlp_gateway_endpoint,
            "encoding": "json",
            **({"headers": {"Authorization": "Bearer ${env:XGPU_OTLP_TOKEN}"}} if req.bearer_auth else {}),
            "retry_on_failure": {
                "enabled": True,
                "initial_interval": "2s",
                "max_interval": "30s",
                "max_elapsed_time": f"{req.buffer_max_age_seconds}s",
            },
            "sending_queue": {
                "enabled": True,
                "num_consumers": 4,
                "queue_size": max(100, req.buffer_max_mb * 4),
                "storage": "file_storage/buffer",
            },
        }
    }

    otel_config: dict[str, Any] = {
        "extensions": {
            "file_storage/buffer": {
                "directory": "/var/lib/xgpu-otel/buffer",
                "create_directory": True,
                "compaction": {"on_start": True, "directory": "/var/lib/xgpu-otel/buffer"},
            }
        },
        "receivers": receivers,
        "processors": processors,
        "exporters": exporters,
        "service": {
            "extensions": ["file_storage/buffer"],
            "pipelines": {
                "metrics": {
                    "receivers": metrics_receivers,
                    "processors": ["memory_limiter", "resource", "batch"],
                    "exporters": ["otlphttp/gateway"],
                },
                "logs": {
                    "receivers": logs_receivers,
                    "processors": ["memory_limiter", "resource", "redaction", "batch"],
                    "exporters": ["otlphttp/gateway"],
                },
                "traces": {
                    "receivers": ["otlp"],
                    "processors": ["memory_limiter", "resource", "batch"],
                    "exporters": ["otlphttp/gateway"],
                },
            },
        },
    }

    deployment_artifact: dict[str, Any]
    if req.target_kind == TargetKind.KUBERNETES:
        deployment_artifact = {
            "kind": "DaemonSet",
            "apiVersion": "apps/v1",
            "metadata": {"name": "xgpu-otel-collector", "namespace": "xgpu-observability"},
            "spec": {
                "selector": {"matchLabels": {"app": "xgpu-otel-collector"}},
                "template": {
                    "metadata": {"labels": {"app": "xgpu-otel-collector"}},
                    "spec": {
                        "automountServiceAccountToken": False,
                        "volumes": [
                            {"name": "config", "configMap": {"name": "xgpu-otel-collector"}},
                            {"name": "pods", "hostPath": {"path": "/var/log/pods", "type": "Directory"}},
                            {"name": "buffer", "hostPath": {"path": "/var/lib/xgpu-otel", "type": "DirectoryOrCreate"}},
                            *[{"name": name, "hostPath": {"path": f"/{name}", "type": "Directory"}}
                              for name in ("proc", "sys")],
                        ],
                        "containers": [
                            {
                                "name": "otel-collector",
                                "image": "otel/opentelemetry-collector-contrib:0.167.0@sha256:f563e1c93442c64c14b6922c9ec92ef611b74af509987e17014e685d64f2b8d0",
                                "args": ["--config=/etc/xgpu-otel/config.yaml"],
                                "securityContext": {
                                    "runAsUser": 0, "allowPrivilegeEscalation": False,
                                    "readOnlyRootFilesystem": True, "capabilities": {"drop": ["ALL"]},
                                },
                                "env": [
                                    {"name": "K8S_NODE_IP", "valueFrom": {"fieldRef": {"fieldPath": "status.hostIP"}}},
                                    {"name": "K8S_NODE_NAME", "valueFrom": {"fieldRef": {"fieldPath": "spec.nodeName"}}},
                                    *([{"name": "XGPU_OTLP_TOKEN", "valueFrom": {"secretKeyRef": {
                                        "name": "xgpu-otel-auth", "key": "token"}}}] if req.bearer_auth else []),
                                ],
                                "volumeMounts": [
                                    {"name": "config", "mountPath": "/etc/xgpu-otel", "readOnly": True},
                                    {"name": "pods", "mountPath": "/var/log/pods", "readOnly": True},
                                    {"name": "buffer", "mountPath": "/var/lib/xgpu-otel"},
                                    *[{"name": name, "mountPath": f"/hostfs/{name}", "readOnly": True}
                                      for name in ("proc", "sys")],
                                ],
                            }
                        ]
                    },
                },
            },
        }
    else:
        deployment_artifact = {
            "kind": "systemd-unit",
            "unit_name": "xgpu-otel-collector.service",
            "exec_start": "/usr/local/bin/otelcol-contrib --config=/etc/xgpu-otel/config.yaml",
            "buffer_dir": "/var/lib/xgpu-otel/buffer",
            "restart_policy": "always",
        }

    return {
        "profile_version": COLLECTOR_PROFILE_VERSION,
        "target_kind": req.target_kind.value,
        "site": req.site,
        "retention_days": req.retention_days,
        "buffer_policy": {
            "max_mb": req.buffer_max_mb,
            "max_age_seconds": req.buffer_max_age_seconds,
            "delivery_semantics": "at_least_once_bounded_drop_on_overflow",
        },
        "metric_capabilities": metric_capabilities,
        "otel_config": otel_config,
        "deployment": deployment_artifact,
        **({"config_map": {
            "apiVersion": "v1",
            "kind": "ConfigMap",
            "metadata": dict(deployment_artifact["metadata"]),
            "data": {"config.yaml": json.dumps(otel_config)},
        }} if req.target_kind == TargetKind.KUBERNETES else {}),
    }
