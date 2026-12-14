"""Refresh persisted subscriptions outside request handling, with one leader per feed class."""

import logging
from threading import Event, Thread

from xgpu_infra.domain import AllocationConflict
from xgpu_infra.environments import CATALOG_SECONDS, RATE_SECONDS, ProjectCloud, expired

log = logging.getLogger("uvicorn.error")


class Refresher:
    def __init__(self, cloud: ProjectCloud):
        self.cloud = cloud
        self.store = cloud.store
        self.stop = Event()
        self.threads = []

    def start(self):
        for kind in ("catalogs", "rates"):
            thread = Thread(target=self.loop, args=(kind,), daemon=True, name=f"infra-{kind}")
            thread.start()
            self.threads.append(thread)

    def close(self):
        self.stop.set()
        for thread in self.threads:
            thread.join(timeout=1)

    def loop(self, kind):
        while not self.stop.is_set():
            try:
                with self.store.machine_lock(f"infra.refresh.{kind}"):
                    if kind == "catalogs":
                        self.catalogs()
                    else:
                        self.rates()
            except AllocationConflict:
                pass
            except Exception as exc:  # noqa: BLE001 - supervise DB outages without logging credentials
                log.warning("refresh loop=%s error=%s", kind, type(exc).__name__)
            self.stop.wait(60)

    def catalogs(self):
        for pid, name, old in self.store.active_catalogs():
            if self.stop.is_set():
                return
            if expired(old.get("refreshed_at"), CATALOG_SECONDS):
                try:
                    self.cloud.refresh(pid, name, previous=old)
                    log.info("regional catalog updated project=%s", pid)
                except Exception as exc:  # noqa: BLE001 - isolate failures between tenants
                    log.warning("catalog refresh failed project=%s error=%s", pid, type(exc).__name__)

    def rates(self):
        from xgpu_infra.rates import download

        feeds = {(provider, market): data for provider, market, data in self.store.rates()}
        for _, _, catalog in self.store.active_catalogs():
            provider = catalog["provider"]
            if provider in ("aws", "azure"):
                feeds.setdefault((provider, catalog["location"]), {})
            elif provider == "ovh" and catalog.get("billing_market"):
                feeds.setdefault((provider, catalog["billing_market"]), {})
        for (provider, market), old in feeds.items():
            if self.stop.is_set():
                return
            if expired(old.get("as_of"), RATE_SECONDS):
                try:
                    new = download(provider, market, previous=old)
                    self.store.save_rates(provider, market, new)
                    log.info("public prices checked provider=%s count=%d", provider, len(new["prices"]))
                except Exception as exc:  # noqa: BLE001 - retry independently without logging raw responses
                    log.warning("price refresh failed provider=%s error=%s", provider, type(exc).__name__)
