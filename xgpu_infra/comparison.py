"""Filter immutable public and project snapshots without assuming stock or FX rates."""
from decimal import Decimal
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field


class Comparison(BaseModel):
    model_config = ConfigDict(extra="forbid")
    provider: str = ""
    market: str = ""
    profile: str = ""
    search: str = ""
    currency: str = ""
    min_cpu: int = Field(default=0, ge=0)
    min_ram_gib: int = Field(default=0, ge=0)
    min_gpu: int = Field(default=0, ge=0)
    max_hourly: Decimal | None = Field(default=None, gt=0, allow_inf_nan=False)
    available_only: bool = False
    order: Literal["hourly", "monthly", "gpu", "ram", "cpu"] = "hourly"
    offset: int = Field(default=0, ge=0)

    def matches(self, row):
        for field in ("provider", "profile", "currency"):
            value = getattr(self, field)
            if value and value.lower() != (row.get(field) or "").lower():
                return False
        if self.market and self.market.lower() != (row.get("location") or row["rate_market"]).lower():
            return False
        if self.available_only and row.get("availability") != "Available":
            return False
        if self.max_hourly is not None:
            price = row.get("hourly_net")
            if price is None or Decimal(price) > self.max_hourly:
                return False
        return ((row.get("vcpus") or 0) >= self.min_cpu
                and (row.get("ram_mib") or 0) >= self.min_ram_gib * 1024
                and (row.get("gpu_count") or 0) >= self.min_gpu
                and self.search.lower() in " ".join(str(row.get(k) or "") for k in ("name", "sku", "gpu_model")).lower())

    def rank(self, row):
        if self.order in ("hourly", "monthly"):
            value = row.get(self.order + "_net")
            return value is None, row.get("currency") or "", Decimal(value or 0), row["key"]
        value = row.get({"gpu": "gpu_count", "ram": "ram_mib", "cpu": "vcpus"}[self.order])
        return value is None, -(value or 0), row["key"]

    def page(self, rows, size=50):
        if self.max_hourly is not None and not self.currency:
            raise ValueError("Choose a currency for the hourly budget")
        matches = sorted((row for row in rows if self.matches(row)), key=self.rank)
        end = self.offset + size
        return {"items": matches[self.offset:end], "total": len(matches),
                "next_offset": end if end < len(matches) else None}
