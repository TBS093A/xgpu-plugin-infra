"""Operator-side retail rate imports. No cloud account credentials or customer data."""

from __future__ import annotations

import argparse
import csv
import re
from collections.abc import Iterator
from datetime import UTC, datetime
from decimal import Decimal
from urllib.parse import urlsplit

import httpx

Rate = tuple[str, Decimal]
OVH_CURRENCY = {"PL": "PLN", "DE": "EUR", "FR": "EUR"}


def gpu_quantity(sku: str, quantity: str) -> int | None:
    # The bulk CSV also uses its GPU column for Inferentia and Qualcomm accelerators.
    if quantity.isdigit() and re.match(r"^(?:gr?|p)[0-9]", sku):
        return int(quantity)
    return None


class Unchanged(Exception):
    pass


def aws(client: httpx.Client, region: str, sizing: dict | None = None, metadata: dict | None = None) -> Iterator[Rate]:
    url = f"https://pricing.us-east-1.amazonaws.com/offers/v1.0/aws/AmazonEC2/current/{region}/index.csv"
    headers = {"If-None-Match": metadata["etag"]} if metadata and metadata.get("etag") else {}
    with client.stream("GET", url, headers=headers) as response:
        if response.status_code == 304 and headers:
            raise Unchanged
        if metadata is not None:
            metadata["etag"] = response.headers.get("etag")
        response.raise_for_status()
        lines = response.iter_lines()
        header = next(line for line in lines if line.startswith('"SKU",'))
        columns = next(csv.reader([header]))
        expected = {
            "TermType": "OnDemand", "Product Family": "Compute Instance", "Region Code": region,
            "Location Type": "AWS Region", "Unit": "Hrs", "Currency": "USD", "Tenancy": "Shared",
            "Operating System": "Linux", "operation": "RunInstances", "CapacityStatus": "Used",
            "Pre Installed S/W": "NA", "License Model": "No License required",
        }
        checks = [(columns.index(k), v) for k, v in expected.items()]
        for row in csv.reader(lines):
            if all(row[i] == v for i, v in checks):
                sku = row[columns.index("Instance Type")]
                if sizing is not None:
                    memory = row[columns.index("Memory")].replace(",", "").removesuffix(" GiB")
                    cpu, gpu = row[columns.index("vCPU")], row[columns.index("GPU")]
                    sizing[sku] = {
                        "vcpus": int(cpu) if cpu.isdigit() else None,
                        "ram_mib": int(Decimal(memory) * 1024) if re.fullmatch(r"[0-9]+(?:\.[0-9]+)?", memory) else None,
                        "gpu_count": gpu_quantity(sku, gpu),
                    }
                yield sku, Decimal(row[columns.index("PricePerUnit")])


def azure(client: httpx.Client, region: str) -> Iterator[Rate]:
    query = f"armRegionName eq '{region}' and serviceName eq 'Virtual Machines' and priceType eq 'Consumption'"
    url = "https://prices.azure.com/api/retail/prices"
    now = datetime.now(UTC).isoformat()[:19]
    for page in range(100):
        parsed = urlsplit(url)
        if parsed.scheme != "https" or parsed.hostname != "prices.azure.com" or parsed.port not in (443, None):
            raise ValueError("Invalid retail continuation")
        doc = client.get(url, params={"$filter": query} if page == 0 else None).raise_for_status().json()
        for row in doc["Items"]:
            sku = row["armSkuName"]
            name = " ".join(row[k] for k in ("productName", "skuName", "meterName")).lower()
            if (sku and row["armRegionName"] == region and row["currencyCode"] == "USD"
                    and row["type"] == "Consumption" and row["unitOfMeasure"] == "1 Hour"
                    and row["isPrimaryMeterRegion"] and row["tierMinimumUnits"] == 0
                    and row["effectiveStartDate"][:19] <= now < (row.get("effectiveEndDate") or "9999")[:19]
                    and not any(word in name for word in ("windows", "spot", "low priority", "red hat", "suse"))):
                yield sku, Decimal(str(row["retailPrice"]))
        url = doc.get("NextPageLink")
        if not url:
            return
    raise ValueError("Azure pagination incomplete")


def ovh(client: httpx.Client, market: str) -> Iterator[Rate]:
    # Explicit billing subsidiary and product suffix, never guess them from a datacenter.
    subsidiary, _, suffix = market.partition(":")
    if not re.fullmatch("[A-Z]{2}", subsidiary) or suffix not in ("", "3AZ", "LZ.EU", "LZ.EUROZONE", "LZ.AF"):
        raise ValueError("Invalid OVH market")
    doc = client.get("https://eu.api.ovh.com/v1/order/catalog/public/cloud",
                     params={"ovhSubsidiary": subsidiary}).raise_for_status().json()
    if doc["locale"]["subsidiary"] != subsidiary or doc["locale"]["currencyCode"] != OVH_CURRENCY[subsidiary]:
        raise ValueError("Unexpected OVH subsidiary")
    end = ".consumption" + ("." + suffix if suffix else "")
    for row in doc["addons"]:
        if row["product"] != "publiccloud-instance" or not row["planCode"].endswith(end):
            continue
        for price in row["pricings"]:
            if (price["intervalUnit"] == "hour" and price["interval"] == 1 and price["mode"] == "default"
                    and price["commitment"] == 0 and price["quantity"] == {"min": 1, "max": None}):
                yield row["planCode"].removesuffix(end), Decimal(price["price"]) / 100_000_000


def download(provider: str, market: str, previous: dict | None = None) -> dict:
    if provider != "ovh" and not re.fullmatch("[a-z0-9-]{1,63}", market):
        raise ValueError("Invalid region")
    if provider == "ovh" and market.split(":")[0] not in OVH_CURRENCY:
        raise ValueError("Unsupported OVH subsidiary")
    currency = OVH_CURRENCY[market.split(":")[0]] if provider == "ovh" else "USD"
    metadata = {"etag": (previous or {}).get("etag")}
    sizing = {}
    rates: dict[str, set[Decimal]] = {}
    with httpx.Client(timeout=45, follow_redirects=False) as client:
        feed = aws(client, market, sizing, metadata) if provider == "aws" else {"azure": azure, "ovh": ovh}[provider](client, market)
        try:
            for sku, amount in feed:
                if amount.is_finite() and amount > 0:
                    rates.setdefault(sku, set()).add(amount)
        except Unchanged:
            if not previous or not previous.get("prices"):
                raise ValueError("Missing previous price snapshot") from None
            return {**previous, "as_of": datetime.now(UTC).isoformat()}
    prices = {k: format(next(iter(v)), "f") for k, v in rates.items() if len(v) == 1}
    if not prices:
        raise ValueError("No unambiguous prices")
    return {**metadata, "currency": currency, "prices": prices, "sizing": sizing, "as_of": datetime.now(UTC).isoformat()}


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("provider", choices=("aws", "azure", "ovh"))
    parser.add_argument("market")
    args = parser.parse_args()
    snapshot = download(args.provider, args.market)
    from xgpu_infra.app import build_default_service

    store = build_default_service().store
    store.save_rates(args.provider, args.market, snapshot)
    print(args.provider, args.market, len(snapshot["prices"]), snapshot["currency"])


if __name__ == "__main__":
    main()
