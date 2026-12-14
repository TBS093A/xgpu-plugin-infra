"""Import normalized monthly totals from provider exports. One row per currency and environment."""

import csv
import io
import os
import re
import sys
from datetime import date, timedelta
from decimal import Decimal

import httpx
from botocore.exceptions import BotoCoreError, ClientError

from xgpu_infra.catalog import CatalogError, aws_client, azure_connection


def ingest(db, rows):
    count = 0
    for row in rows:
        period = date.fromisoformat(row["month"] + "-01")
        if not re.fullmatch(r"-?\d{1,16}(?:\.\d{1,12})?", str(row["amount"])):
            raise ValueError("Invalid invoice amount")
        amount = Decimal(row["amount"])
        if not amount.is_finite() or not re.fullmatch("[A-Z]{3}", row["currency"]):
            raise ValueError("Invalid invoice total")
        result = db.execute(
            """INSERT INTO cloud_charges(project_id,environment,provider,period,currency,amount)
            SELECT project_id,name,%s,%s,%s,%s FROM environments WHERE project_id=%s AND name=%s
            AND definition::jsonb->>'provider'=%s
            ON CONFLICT(project_id,environment,provider,period,currency) DO UPDATE SET amount=excluded.amount""",
            (
                row["provider"],
                period,
                row["currency"],
                amount,
                int(row["project_id"]),
                row["environment"],
                row["provider"],
            ),
        )
        if result.rowcount != 1:
            raise ValueError("Unknown environment or provider mismatch")
        count += 1
    return count


def import_statement(ctx, inp):
    items = list(csv.DictReader(io.StringIO(inp.statement)))
    if not items or any(
        set(row) != {"environment", "provider", "month", "amount", "currency"}
        for row in items
    ):
        raise ValueError("Expected environment,provider,month,amount,currency")
    with ctx.svc.store.state_connection() as db:
        return {
            "count": ingest(db, ({**r, "project_id": ctx.project_id} for r in items))
        }


def aws_totals(client, pid, name, start):
    end = (start + timedelta(days=32)).replace(day=1)
    args = {
        "TimePeriod": {"Start": start.isoformat(), "End": end.isoformat()},
        "Granularity": "MONTHLY",
        "Metrics": ["UnblendedCost"],
        "Filter": {
            "And": [
                {"Tags": {"Key": k, "Values": [str(v)]}}
                for k, v in (("xgpu-project", pid), ("xgpu-environment", name))
            ]
        },
    }
    response = client.get_cost_and_usage(**args)
    if response.get("NextPageToken"):
        raise ValueError("Incomplete Cost Explorer response")
    for item in response["ResultsByTime"]:
        cost = item["Total"]["UnblendedCost"]
        yield {
            "month": start.strftime("%Y-%m"),
            "project_id": pid,
            "provider": "aws",
            "environment": name,
            "amount": cost["Amount"],
            "currency": cost["Unit"],
        }


def azure_totals(profile, pid, name, start):
    last = (start + timedelta(days=32)).replace(day=1) - timedelta(days=1)
    query = {
        "type": "Usage",
        "timeframe": "Custom",
        "timePeriod": {"from": f"{start}T00:00:00Z", "to": f"{last}T23:59:59Z"},
        "dataset": {
            "granularity": "None",
            "aggregation": {"totalCost": {"name": "PreTaxCost", "function": "Sum"}},
            "filter": {
                "and": [
                    {"tags": {"name": key, "operator": "In", "values": [str(value)]}}
                    for key, value in (
                        ("xgpu-project", pid),
                        ("xgpu-environment", name),
                    )
                ]
            },
        },
    }
    with httpx.Client(timeout=8) as client:
        base, headers = azure_connection(profile, client)
        url = base + "/providers/Microsoft.CostManagement/query?api-version=2025-03-01"
        response = client.post(url, headers=headers, json=query).raise_for_status()
        if response.status_code == 204:
            return
        result = response.json()["properties"]
    if result.get("nextLink"):
        raise ValueError("Incomplete Cost Management response")
    columns = [column["name"] for column in result["columns"]]
    for values in result["rows"]:
        row = dict(zip(columns, values, strict=True))
        yield {
            "month": start.strftime("%Y-%m"),
            "project_id": pid,
            "provider": "azure",
            "environment": name,
            "amount": format(Decimal(str(row["PreTaxCost"])), "f"),
            "currency": row["Currency"],
        }


def refresh_cost(ctx, inp):
    pid = ctx.project_id
    start = date.fromisoformat(inp.month + "-01")
    name = inp.environment
    env = next(
        (
            x
            for x in ctx.svc.store.environments(pid)
            if x["name"] == name and x["provider"] in ("azure", "aws")
        ),
        None,
    )
    if not env:
        raise ValueError("Unknown billing environment")
    profile = ctx.cloud.vault.records(pid)[env["profile"]][1]
    if profile.provider != env["provider"]:
        raise ValueError("Cloud profile mismatch")
    try:
        rows = (
            list(azure_totals(profile, pid, name, start))
            if profile.provider == "azure"
            else list(
                aws_totals(
                    aws_client(
                        profile.model_copy(update={"location": "us-east-1"}), "ce"
                    ),
                    pid,
                    name,
                    start,
                )
            )
        )
    except (ClientError, BotoCoreError, KeyError, httpx.HTTPError) as exc:
        raise CatalogError(
            "Billing API unavailable. Check cost allocation tags and permissions."
        ) from exc
    if not rows:
        raise ValueError("No matching provider charges for this month")
    with ctx.svc.store.state_connection() as db:
        return {"count": ingest(db, rows)}


if __name__ == "__main__":
    from xgpu_infra.postgres import PostgresInventoryStore

    with PostgresInventoryStore(os.environ["XGPU_INFRA_DSN"]).state_connection() as db:
        print(ingest(db, csv.DictReader(sys.stdin)))
