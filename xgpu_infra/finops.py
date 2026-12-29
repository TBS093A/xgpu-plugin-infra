"""Infra FinOps: per-consumer cost attribution (core/harness/artex/unassigned), idle-waste detection & telemetry coverage."""

from __future__ import annotations

import re
from typing import Any

from xgpu_infra.domain import Consumer, Machine

_HOURS_PER_MONTH = 730.0
_RATE_GPU_HOURLY_USD = 0.35
_RATE_VCPU_HOURLY_USD = 0.015
_RATE_RAM_GIB_HOURLY_USD = 0.002


def _parse_ram_gib(raw: str) -> float:
    text = (raw or "").strip().lower()
    if not text:
        return 0.0
    m = re.match(r"^([0-9]+(?:\.[0-9]+)?)\s*([a-z]*)", text)
    if not m:
        return 0.0
    val = float(m.group(1))
    unit = m.group(2)
    if unit in ("mib", "mb", "m"):
        return val / 1024.0
    if unit in ("tib", "tb", "t"):
        return val * 1024.0
    return val


def _machine_hourly_usd(machine: Machine) -> float:
    explicit = machine.labels.get("xgpu-hourly-usd") or machine.labels.get("hourly_usd")
    if explicit:
        try:
            return max(0.0, float(explicit))
        except ValueError:
            pass
    gpu_count = len(machine.gpu or ())
    vcpus = int((machine.cpu or {}).get("cores") or 0)
    ram_gib = _parse_ram_gib(machine.ram)
    return round(
        gpu_count * _RATE_GPU_HOURLY_USD
        + vcpus * _RATE_VCPU_HOURLY_USD
        + ram_gib * _RATE_RAM_GIB_HOURLY_USD,
        4,
    )


def _has_telemetry_collector(machine: Machine) -> bool:
    return bool(
        machine.labels.get("xgpu-telemetry")
        or machine.labels.get("otel-collector")
        or machine.labels.get("dcgm-exporter")
    )


def build_finops_report(ctx: Any, _inp: Any) -> dict[str, Any]:
    """Compute per-consumer infrastructure TCO, idle waste, and OTel/DCGM observability readiness."""
    machines = ctx.svc.store.list_machines(project_id=ctx.project_id)
    by_consumer: dict[str, dict[str, Any]] = {
        c.value: {
            "consumer": c.value,
            "machines": 0,
            "online_machines": 0,
            "gpu_count": 0,
            "vcpus": 0,
            "ram_gib": 0.0,
            "hourly_usd": 0.0,
            "monthly_usd": 0.0,
            "telemetry_enabled": 0,
        }
        for c in Consumer
    }

    idle_machines: list[dict[str, Any]] = []
    blind_spots: list[str] = []
    total_hourly = 0.0
    idle_hourly = 0.0
    telemetry_count = 0

    for m in machines:
        bucket = by_consumer.setdefault(
            m.consumer.value,
            {
                "consumer": m.consumer.value,
                "machines": 0,
                "online_machines": 0,
                "gpu_count": 0,
                "vcpus": 0,
                "ram_gib": 0.0,
                "hourly_usd": 0.0,
                "monthly_usd": 0.0,
                "telemetry_enabled": 0,
            },
        )
        hourly = _machine_hourly_usd(m)
        ram_gib = round(_parse_ram_gib(m.ram), 1)
        gpu_count = len(m.gpu or ())
        vcpus = int((m.cpu or {}).get("cores") or 0)
        has_otel = _has_telemetry_collector(m)

        bucket["machines"] += 1
        bucket["online_machines"] += 1 if m.online else 0
        bucket["gpu_count"] += gpu_count
        bucket["vcpus"] += vcpus
        bucket["ram_gib"] = round(bucket["ram_gib"] + ram_gib, 1)
        bucket["hourly_usd"] = round(bucket["hourly_usd"] + hourly, 4)
        bucket["monthly_usd"] = round(bucket["hourly_usd"] * _HOURS_PER_MONTH, 2)
        if has_otel:
            bucket["telemetry_enabled"] += 1
            telemetry_count += 1
        elif m.consumer != Consumer.FREE:
            blind_spots.append(m.name)

        total_hourly += hourly
        if m.consumer == Consumer.FREE or not m.online:
            reason = "unassigned_consumer" if m.consumer == Consumer.FREE else "offline_allocated"
            idle_hourly += hourly
            idle_machines.append(
                {
                    "external_uid": m.external_uid,
                    "name": m.name,
                    "site": m.site,
                    "consumer": m.consumer.value,
                    "reason": reason,
                    "monthly_waste_usd": round(hourly * _HOURS_PER_MONTH, 2),
                }
            )

    recommendations: list[str] = []
    if idle_machines:
        recommendations.append(
            f"{len(idle_machines)} machine(s) are idle or unassigned (~${round(idle_hourly * _HOURS_PER_MONTH, 2)}/mo): "
            "allocate them to core/harness/artex or scale down cloud nodes."
        )
    if blind_spots:
        recommendations.append(
            f"{len(blind_spots)} allocated host(s) lack OTel/DCGM collector labels ({', '.join(blind_spots[:5])}): "
            "apply infra.render_collector_profile to enable GPU telemetry."
        )

    return {
        "project_id": ctx.project_id,
        "total_machines": len(machines),
        "total_hourly_usd": round(total_hourly, 4),
        "total_monthly_usd": round(total_hourly * _HOURS_PER_MONTH, 2),
        "estimated_monthly_waste_usd": round(idle_hourly * _HOURS_PER_MONTH, 2),
        "telemetry_coverage_pct": round((telemetry_count / len(machines)) * 100.0, 1) if machines else 100.0,
        "by_consumer": list(by_consumer.values()),
        "idle_machines": idle_machines,
        "recommendations": recommendations,
    }
