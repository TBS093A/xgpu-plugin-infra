"""Import normalized monthly totals from provider exports. One row per currency and environment."""

import csv
import io
import os
import re
import sys
from datetime import date, timedelta
from decimal import Decimal

from botocore.exceptions import BotoCoreError, ClientError

from xgpu_infra.catalog import CatalogError, aws_client


def ingest(db, rows):
    count = 0
    for row in rows:
        period = date.fromisoformat(row["month"] + "-01")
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


def refresh_aws(ctx, inp):
    pid = ctx.project_id
    start = date.fromisoformat(inp.month + "-01")
    name = inp.environment
    env = next(
        (
            x
            for x in ctx.svc.store.environments(pid)
            if x["name"] == name and x["provider"] == "aws"
        ),
        None,
    )
    if not env:
        raise ValueError("Unknown AWS environment")
    profile = ctx.cloud.vault.records(pid)[env["profile"]][1]
    if profile.provider != "aws":
        raise ValueError("Cloud profile mismatch")
    try:
        rows = list(
            aws_totals(
                aws_client(profile.model_copy(update={"location": "us-east-1"}), "ce"),
                pid,
                name,
                start,
            )
        )
    except (ClientError, BotoCoreError, KeyError) as exc:
        raise CatalogError(
            "Cost Explorer unavailable. Check cost allocation tags and permissions."
        ) from exc
    with ctx.svc.store.state_connection() as db:
        return {"count": ingest(db, rows)}


if __name__ == "__main__":
    from xgpu_infra.postgres import PostgresInventoryStore

    with PostgresInventoryStore(os.environ["XGPU_INFRA_DSN"]).state_connection() as db:
        print(ingest(db, csv.DictReader(sys.stdin)))
