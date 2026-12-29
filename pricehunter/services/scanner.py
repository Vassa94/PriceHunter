"""Orquestador de escaneo de tiendas + planificador diario (APScheduler)."""

from __future__ import annotations

import asyncio
import json
import logging
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx
from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.cron import CronTrigger

from pricehunter.connectors.ar_stores import MercadoLibreARConnector
from pricehunter.connectors.base import ConnectorBlockedError
from pricehunter.connectors.registry import get_connector
from pricehunter.db.database import Database, utcnow_iso
from pricehunter.db.models import RawListing
from pricehunter.services.ai_classifier import AIClassifier
from pricehunter.services.alert_engine import AlertEngine
from pricehunter.services.bandai_msrp import extract_jan_code, lookup_official_msrp
from pricehunter.services.catalog_service import CatalogService
from pricehunter.services.fx import fetch_and_store_fx
from pricehunter.services.landed_cost import calculate_landed_cost
from pricehunter.services.market_index import MarketIndexService
from pricehunter.services.notifiers import NotificationDispatcher

logger = logging.getLogger(__name__)


class ScanService:
    """Ejecuta escaneos completos o por kit y gestiona la programación 2–3 veces/día."""

    def __init__(self, db: Database, env_gemini_api_key: str = "") -> None:
        self.db = db
        self.env_gemini_api_key = env_gemini_api_key
        self.catalog = CatalogService(db)
        self.market_index = MarketIndexService(db)
        self._scan_lock = asyncio.Lock()
        self.scheduler = AsyncIOScheduler()
        self._started = False
        self.progress: dict[str, Any] = {
            "done_kits": 0,
            "total_kits": 0,
            "current_kit": "",
            "listings_found": 0,
        }

    @property
    def is_scanning(self) -> bool:
        return self._scan_lock.locked()

    def start_scheduler(self) -> None:
        if self._started:
            return
        self.scheduler.start()
        self._started = True
        self.reload_schedule()

    def stop_scheduler(self) -> None:
        if self._started:
            self.scheduler.shutdown(wait=False)
            self._started = False

    def reload_schedule(self) -> list[str]:
        """Reprograma los horarios diarios desde app_settings['schedule']."""
        if not self._started:
            return []
        for job in list(self.scheduler.get_jobs()):
            if job.id.startswith("pricehunter_daily_"):
                self.scheduler.remove_job(job.id)

        sched = self.db.get_setting("schedule")
        if not sched.get("enabled", True):
            return []

        tz = str(sched.get("timezone") or "America/Argentina/Buenos_Aires")
        hours = sched.get("hours") or ["08:00", "14:00", "20:00"]
        scheduled_times: list[str] = []
        for idx, hhmm in enumerate(hours):
            try:
                h_str, m_str = str(hhmm).strip().split(":")
                hour, minute = int(h_str), int(m_str)
                self.scheduler.add_job(
                    self.run_scan,
                    CronTrigger(hour=hour, minute=minute, timezone=tz),
                    kwargs={"trigger": "scheduled"},
                    id=f"pricehunter_daily_{idx}",
                    replace_existing=True,
                )
                scheduled_times.append(f"{hour:02d}:{minute:02d}")
            except Exception as exc:
                logger.warning("Horario inválido '%s': %s", hhmm, exc)
        return scheduled_times

    def next_runs(self) -> list[str]:
        if not self._started:
            return []
        runs = [j.next_run_time.isoformat() for j in self.scheduler.get_jobs() if j.next_run_time]
        return sorted(runs)

    def _load_ml_sweep_cache(self) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = 'ml_sweep_cache'").fetchone()
        if not row:
            return {}
        try:
            return json.loads(row["value_json"]) or {}
        except Exception:
            return {}

    def _save_ml_sweep_cache(self, payload: dict[str, Any]) -> None:
        self.db.set_setting("ml_sweep_cache", payload)

    def _merge_punctual_into_ml_cache(
        self,
        store: dict[str, Any],
        query: str,
        items: list[RawListing],
    ) -> None:
        """Fusiona los resultados de una consulta puntual de ML en ml_sweep_cache y registra caché negativa."""
        cached = self._load_ml_sweep_cache()
        existing_raw = cached.get("items") if isinstance(cached.get("items"), list) else []
        by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for entry in existing_raw:
            if not isinstance(entry, dict):
                continue
            eid = str(entry.get("external_id") or "")
            if not eid:
                continue
            if eid not in by_id:
                order.append(eid)
            by_id[eid] = entry
        for it in items:
            dumped = it.model_dump()
            eid = str(dumped.get("external_id") or "")
            if not eid:
                continue
            if eid not in by_id:
                order.append(eid)
            by_id[eid] = dumped
        merged_items = [by_id[eid] for eid in order]
        checked = dict(cached.get("punctual_checked") or {})
        key = self._norm_punctual_key(query)
        if key:
            checked[key] = utcnow_iso()
            if len(checked) > 60:
                checked = dict(sorted(checked.items(), key=lambda kv: str(kv[1]), reverse=True)[:60])
        updated = dict(cached)
        updated.setdefault("fetched_at", utcnow_iso())
        updated["items"] = merged_items
        updated["items_count"] = len(merged_items)
        updated["punctual_checked"] = checked
        self._save_ml_sweep_cache(updated)
        if items:
            self.market_index.ingest_store_items(store, items, is_complete_catalog=False)

    def _load_store_catalog_cache(self, store_id: int) -> dict[str, Any]:
        key = f"store_catalog_cache_{int(store_id)}"
        with self.db.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
        if not row:
            return {}
        try:
            return json.loads(row["value_json"]) or {}
        except Exception:
            return {}

    def _save_store_catalog_cache(self, store_id: int, payload: dict[str, Any]) -> None:
        self.db.set_setting(f"store_catalog_cache_{int(store_id)}", payload)

    @staticmethod
    def _norm_punctual_key(query: str) -> str:
        return " ".join(str(query or "").strip().lower().split())

    def _is_punctual_query_cached(self, cached_meta: dict[str, Any], query: str, ttl_hours: float) -> bool:
        key = self._norm_punctual_key(query)
        if not key:
            return False
        checked = cached_meta.get("punctual_checked")
        if not isinstance(checked, dict):
            return False
        ts_raw = str(checked.get(key) or "").strip()
        if not ts_raw:
            return False
        try:
            dt = datetime.fromisoformat(ts_raw.replace("Z", "+00:00"))
            age_h = (datetime.now(timezone.utc) - dt).total_seconds() / 3600.0
            return age_h < max(0.5, float(ttl_hours))
        except Exception:
            return False

    def _merge_punctual_into_store_cache(
        self,
        store_id: int,
        query: str,
        items: list[RawListing],
    ) -> None:
        """Guarda los resultados (y también las búsquedas vacías) de una desambiguación en la caché global de la tienda."""
        cached = self._load_store_catalog_cache(store_id)
        existing_raw = cached.get("items") if isinstance(cached.get("items"), list) else []
        by_id: dict[str, dict[str, Any]] = {}
        order: list[str] = []
        for entry in existing_raw:
            if not isinstance(entry, dict):
                continue
            eid = str(entry.get("external_id") or "")
            if not eid:
                continue
            if eid not in by_id:
                order.append(eid)
            by_id[eid] = entry

        for it in items:
            dumped = it.model_dump()
            eid = str(dumped.get("external_id") or "")
            if not eid:
                continue
            if eid not in by_id:
                order.append(eid)
            by_id[eid] = dumped

        merged_items = [by_id[eid] for eid in order]
        checked = dict(cached.get("punctual_checked") or {})
        key = self._norm_punctual_key(query)
        if key:
            checked[key] = utcnow_iso()
            # Mantener acotado el diccionario de consultas puntuales recientes
            if len(checked) > 60:
                sorted_keys = sorted(checked.items(), key=lambda kv: str(kv[1]), reverse=True)[:60]
                checked = dict(sorted_keys)

        updated = dict(cached)
        updated.setdefault("fetched_at", utcnow_iso())
        updated.setdefault("mode", "global_sweep")
        updated["items"] = merged_items
        updated["items_count"] = len(merged_items)
        updated["in_stock_count"] = sum(1 for x in merged_items if x.get("in_stock", True))
        updated["punctual_checked"] = checked
        self._save_store_catalog_cache(store_id, updated)
        if items:
            with self.db.connect() as conn:
                st_row = conn.execute("SELECT * FROM stores WHERE id = ?", (store_id,)).fetchone()
            if st_row:
                self.market_index.ingest_store_items(dict(st_row), items, is_complete_catalog=False)

    def _mark_store_cooldown(self, store_id: int, hours: float = 2.0) -> None:
        cached = self._load_store_catalog_cache(store_id)
        updated = dict(cached) if cached else {}
        updated["blocked_until"] = (datetime.now(timezone.utc) + timedelta(hours=hours)).isoformat()
        updated.setdefault("items", [])
        self._save_store_catalog_cache(store_id, updated)

    def _get_store_identities_map(self, store_slug: str) -> dict[str, dict[str, object]]:
        """Carga las identidades ya desambiguadas por IA para una tienda (external_id -> {name, grade, valid})."""
        with self.db.connect() as conn:
            rows = conn.execute(
                """
                SELECT external_id, identified_name, identified_grade, is_authentic_official, condition
                FROM listing_identities
                WHERE store_slug = ?
                """,
                (store_slug,),
            ).fetchall()
        out: dict[str, dict[str, object]] = {}
        for r in rows:
            is_valid = bool(r["is_authentic_official"]) and r["condition"] not in (
                "built",
                "junk_parts",
                "accessory_only",
            )
            out[str(r["external_id"])] = {
                "name": str(r["identified_name"] or ""),
                "grade": str(r["identified_grade"] or ""),
                "valid": is_valid,
            }
        return out

    async def get_or_refresh_store_catalog(
        self,
        client: httpx.AsyncClient,
        store: dict[str, Any],
        proxy_name: str,
        *,
        force_refresh: bool = False,
        min_refresh_age_hours: float = 0.0,
    ) -> tuple[list[RawListing], str | None, bool, int]:
        """Obtiene el catálogo/barrido global cacheado de una tienda o lo refresca en 1 sola pasada."""
        connector = get_connector(store, proxy_name=proxy_name)
        if not connector.is_global_sweep_enabled():
            return [], None, False, 0

        s_id = int(store["id"])
        catalog_url = connector.get_catalog_url()
        sweep_queries = connector.get_sweep_queries()
        max_pages = max(1, min(int(connector.config.get("catalog_max_pages") or 6), 25))
        cache_hours = connector.get_cache_hours()
        now_dt = datetime.now(timezone.utc)

        cached = self._load_store_catalog_cache(s_id)
        cached_items = [RawListing(**x) for x in cached.get("items") or []] if cached.get("items") is not None else []

        # 1. Respetar enfriamiento anti-bot (HTTP 403/429/503) para no insistir ni provocar baneo IP
        blocked_until_raw = str(cached.get("blocked_until") or "").strip()
        if not force_refresh and blocked_until_raw:
            try:
                blocked_dt = datetime.fromisoformat(blocked_until_raw.replace("Z", "+00:00"))
                if now_dt < blocked_dt:
                    mins_left = max(1, int((blocked_dt - now_dt).total_seconds() // 60))
                    logger.info(
                        "Caché [%s]: en enfriamiento anti-bot (%dm restantes), reutilizando %d ítems cacheados",
                        store["slug"],
                        mins_left,
                        len(cached_items),
                    )
                    if cached_items:
                        return cached_items, None, True, 0
                    return [], f"[{store['slug']}] En enfriamiento anti-bot ({mins_left}m restantes)", True, 0
            except Exception:
                pass

        # 2. Reutilizar caché global vigente (0 requests HTTP)
        if cached.get("fetched_at") and cached.get("items") is not None:
            same_url = str(cached.get("catalog_url") or "") == catalog_url
            same_queries = bool(catalog_url) or (cached.get("queries") == sweep_queries)
            if same_url and same_queries:
                try:
                    fetched_dt = datetime.fromisoformat(str(cached["fetched_at"]).replace("Z", "+00:00"))
                    age_hours = (now_dt - fetched_dt).total_seconds() / 3600.0
                except Exception:
                    age_hours = 9999.0
                effective_ttl = min_refresh_age_hours if (force_refresh and min_refresh_age_hours > 0) else cache_hours
                if (not force_refresh and age_hours < cache_hours) or (force_refresh and min_refresh_age_hours > 0 and age_hours < effective_ttl):
                    logger.info(
                        "Catálogo global [%s]: reutilizando caché de %.1fh (%d productos, 0 HTTP)",
                        store["slug"],
                        age_hours,
                        len(cached_items),
                    )
                    return cached_items, None, True, 0

        # 3. Refresco global controlado (1 sola pasada secuencial por tienda)
        try:
            items, pages, mode, is_complete = await asyncio.wait_for(
                connector.fetch_global_catalog(client, max_pages=max_pages),
                timeout=75.0,
            )
            # Si una tienda con catalog_url se cortó a mitad de paginación (bloqueo parcial/timeout),
            # fusionar los ítems recién bajados con el caché previo para no perder páginas posteriores ni desactivar kits.
            merged_items = list(items)
            if mode == "catalog_url" and not is_complete and cached_items:
                fresh_ids = {i.external_id for i in items}
                preserved_tail = [ci for ci in cached_items if ci.external_id not in fresh_ids]
                if preserved_tail:
                    merged_items.extend(preserved_tail)
                    logger.warning(
                        "Catálogo [%s] parcial (%d nuevos): preservando %d ítems previos para evitar pérdida de stock",
                        store["slug"],
                        len(items),
                        len(preserved_tail),
                    )
            self._mark_store_status(s_id, "ok", "")
            self._save_store_catalog_cache(
                s_id,
                {
                    "fetched_at": utcnow_iso(),
                    "mode": mode,
                    "catalog_url": catalog_url,
                    "queries": sweep_queries,
                    "pages": pages,
                    "is_complete": bool(is_complete),
                    "blocked_until": "",
                    "items_count": len(merged_items),
                    "in_stock_count": sum(1 for i in merged_items if i.in_stock),
                    "items": [i.model_dump() for i in merged_items],
                },
            )
            self.market_index.ingest_store_items(store, items, is_complete_catalog=bool(is_complete))
            logger.info(
                "Catálogo global [%s] (%s): refrescado OK (%d productos, %d en stock, %d reqs, completo=%s)",
                store["slug"],
                mode,
                len(merged_items),
                sum(1 for i in merged_items if i.in_stock),
                pages,
                is_complete,
            )
            return merged_items, None, False, pages
        except ConnectorBlockedError as exc:
            self._mark_store_status(s_id, "blocked", str(exc))
            cooldown_until = (now_dt + timedelta(hours=2)).isoformat()
            # Preservar ítems previos (stale-while-error) y registrar enfriamiento de 2h
            preserved = dict(cached) if cached else {}
            preserved["blocked_until"] = cooldown_until
            preserved.setdefault("items", [])
            self._save_store_catalog_cache(s_id, preserved)
            err_msg = f"[{store['slug']}] Bloqueo anti-bot (pausa automática 2h): {exc}"
            if cached_items:
                logger.warning("%s — usando %d ítems previos en caché", err_msg, len(cached_items))
                return cached_items, err_msg, True, 0
            return [], err_msg, False, 0
        except Exception as exc:
            clean_err = str(exc).split("\n")[0][:140]
            self._mark_store_status(s_id, "error", clean_err)
            if cached_items:
                return cached_items, f"[{store['slug']}] Error refrescando (usando caché previa): {clean_err}", True, 0
            return [], f"[{store['slug']}] Error cargando catálogo global: {clean_err}", False, 0

    async def get_or_refresh_ml_sweep(
        self,
        client: httpx.AsyncClient,
        store: dict[str, Any],
        proxy_name: str,
        *,
        force_refresh: bool = False,
    ) -> tuple[list[RawListing], str | None, bool]:
        """Devuelve el catálogo barrido de ML desde caché SQLite (0 créditos) o refresca 1 vez con 2-3 queries."""
        connector = get_connector(store, proxy_name=proxy_name)
        if not isinstance(connector, MercadoLibreARConnector) or not connector.is_sweep_enabled():
            return [], None, False

        provider = connector.get_provider()
        sweep_queries = connector.get_sweep_queries()
        sweep_pages = connector.get_sweep_pages() if provider == "serpapi" else 1
        serpapi_filters = str(connector.config.get("serpapi_filters") or "").strip()
        serpapi_sort = str(connector.config.get("serpapi_sort") or "").strip()
        interval_hours = max(1.0, float(connector.config.get("sweep_interval_hours") or 12.0))

        cached = self._load_ml_sweep_cache()
        if not force_refresh and cached.get("fetched_at") and cached.get("items"):
            same_provider = cached.get("provider") == provider
            same_queries = cached.get("queries") == sweep_queries
            same_opts = (
                int(cached.get("pages") or 1) == sweep_pages
                and str(cached.get("filters") or "") == serpapi_filters
                and str(cached.get("sort") or "") == serpapi_sort
            )
            try:
                fetched_dt = datetime.fromisoformat(str(cached["fetched_at"]).replace("Z", "+00:00"))
                age_hours = (datetime.now(timezone.utc) - fetched_dt).total_seconds() / 3600.0
            except Exception:
                age_hours = 9999.0
            if same_provider and same_queries and same_opts and age_hours < interval_hours:
                raw_items = [RawListing(**x) for x in cached["items"]]
                logger.info(
                    "ML Barrido General: reutilizando caché de %.1fh (%d publicaciones, 0 créditos)",
                    age_hours,
                    len(raw_items),
                )
                return raw_items, None, True

        try:
            per_sweep_timeout = 110.0 if provider == "apify" else 85.0
            items = await asyncio.wait_for(
                connector.sweep_catalog(client, sweep_queries=sweep_queries, max_per_query=48),
                timeout=per_sweep_timeout,
            )
            self._save_ml_sweep_cache(
                {
                    "fetched_at": utcnow_iso(),
                    "provider": provider,
                    "queries": sweep_queries,
                    "pages": sweep_pages,
                    "filters": serpapi_filters,
                    "sort": serpapi_sort,
                    "items_count": len(items),
                    "items": [i.model_dump() for i in items],
                }
            )
            self._mark_store_status(store["id"], "ok", "")
            self.market_index.ingest_store_items(store, items, is_complete_catalog=False)
            logger.info(
                "ML Barrido General (%s): %d queries -> %d publicaciones cacheadas por %.0fh",
                provider,
                len(sweep_queries),
                len(items),
                interval_hours,
            )
            return items, None, False
        except ConnectorBlockedError as exc:
            self._mark_store_status(store["id"], "blocked", str(exc))
            return [], f"[{store['slug']}] Bloqueo/cuota en barrido ML: {exc}", False
        except Exception as exc:
            clean_err = str(exc).split("\n")[0][:140]
            self._mark_store_status(store["id"], "error", clean_err)
            return [], f"[{store['slug']}] Error en barrido ML: {clean_err}", False

    async def run_scan(
        self,
        *,
        trigger: str = "manual",
        kit_id: int | None = None,
        store_id: int | None = None,
        force_ml_sweep: bool = False,
        force_refresh: bool = False,
    ) -> dict[str, Any]:
        """Corre un escaneo completo (o filtrado por kit/tienda) priorizando Barrido Global + Caché."""
        if self._scan_lock.locked():
            return {"status": "already_running", "message": "Ya hay un escaneo en ejecución."}

        async with self._scan_lock:
            now_start = utcnow_iso()
            with self.db.connect() as conn:
                cur = conn.execute(
                    "INSERT INTO scrape_runs (trigger, status, started_at) VALUES (?, 'running', ?)",
                    (trigger, now_start),
                )
                run_id = cur.lastrowid

                kit_sql = "SELECT * FROM kits WHERE enabled = 1"
                kit_params: list[Any] = []
                if kit_id is not None:
                    kit_sql = "SELECT * FROM kits WHERE id = ?"
                    kit_params = [kit_id]
                kits = [dict(r) for r in conn.execute(kit_sql, kit_params).fetchall()]

                store_sql = "SELECT * FROM stores WHERE enabled = 1"
                store_params: list[Any] = []
                if store_id is not None:
                    store_sql = "SELECT * FROM stores WHERE id = ?"
                    store_params = [store_id]
                stores = [dict(r) for r in conn.execute(store_sql, store_params).fetchall()]

            errors: list[str] = []
            listings_found = 0
            stores_queried = 0
            all_new_alerts: list[dict[str, Any]] = []

            classifier = AIClassifier(self.db, env_api_key=self.env_gemini_api_key)
            alert_engine = AlertEngine(self.db)
            dispatcher = NotificationDispatcher(self.db)
            landed_cfg = self.db.get_setting("landed_cost")
            proxy_name = str(landed_cfg.get("proxy_name") or "JPFans")

            self.progress = {
                "done_kits": 0,
                "total_kits": len(kits),
                "current_kit": "",
                "listings_found": 0,
            }

            sem = asyncio.Semaphore(3)
            english_jp_adapters = {"hlj", "surugaya_en", "amazon_jp", "shopify", "amiami", "plaza_japan"}

            async def _fetch_store(
                client: httpx.AsyncClient,
                store: dict[str, Any],
                query: str,
                *,
                jan_code: str = "",
                fallback_query: str = "",
            ):
                connector = get_connector(store, proxy_name=proxy_name)
                per_store_timeout = 55.0 if connector.config.get("apify_token") else 18.0
                jan_clean = "".join(ch for ch in str(jan_code or "") if ch.isdigit())
                use_jan_first = (
                    len(jan_clean) == 13
                    and store["adapter"] in ("surugaya_jp", "surugaya_en", "jdirect_shopping", "amiami", "plaza_japan")
                )
                eff_query = jan_clean if use_jan_first else query
                async with sem:
                    try:
                        raw_listings = await asyncio.wait_for(
                            connector.search(client, eff_query, max_results=10),
                            timeout=per_store_timeout,
                        )
                        if not raw_listings and use_jan_first and query != eff_query:
                            raw_listings = await asyncio.wait_for(
                                connector.search(client, query, max_results=10),
                                timeout=per_store_timeout,
                            )
                        if not raw_listings and fallback_query and fallback_query != query:
                            raw_listings = await asyncio.wait_for(
                                connector.search(client, fallback_query, max_results=10),
                                timeout=per_store_timeout,
                            )
                        self._mark_store_status(store["id"], "ok", "")
                        if store["adapter"] == "mercadolibre_ar":
                            self._merge_punctual_into_ml_cache(store, query, raw_listings)
                        elif connector.is_global_sweep_enabled():
                            self._merge_punctual_into_store_cache(int(store["id"]), query, raw_listings)
                        return store, raw_listings, None, True
                    except ConnectorBlockedError as exc:
                        self._mark_store_status(store["id"], "blocked", str(exc))
                        if store["adapter"] != "mercadolibre_ar":
                            self._mark_store_cooldown(int(store["id"]))
                        return store, [], f"[{store['slug']}] Bloqueo temporal/anti-bot: {exc}", True
                    except Exception as exc:
                        clean_err = str(exc).split("\n")[0][:140]
                        self._mark_store_status(store["id"], "error", clean_err)
                        return store, [], f"[{store['slug']}] Error buscando '{query}': {clean_err}", True

            async with httpx.AsyncClient(timeout=18.0) as client:
                fx = await fetch_and_store_fx(self.db, client=client)

                # Fase 1: Barrido Global + Caché por tienda (en paralelo entre tiendas DISTINTAS, secuencial dentro de cada una)
                store_catalogs: dict[int, list[RawListing]] = {}
                complete_catalog_stores: set[int] = set()
                failed_global_stores: set[int] = set()
                blocked_stores: set[int] = set()
                sweep_sem = asyncio.Semaphore(4)

                async def _prepare_store_cache(store: dict[str, Any]):
                    s_id = int(store["id"])
                    async with sweep_sem:
                        if store["adapter"] == "mercadolibre_ar":
                            conn_ml = get_connector(store, proxy_name=proxy_name)
                            if isinstance(conn_ml, MercadoLibreARConnector) and conn_ml.is_sweep_enabled():
                                catalog, sweep_err, from_cache = await self.get_or_refresh_ml_sweep(
                                    client,
                                    store,
                                    proxy_name,
                                    force_refresh=(force_ml_sweep or force_refresh),
                                )
                                reqs = 0 if from_cache else (len(conn_ml.get_sweep_queries()) * conn_ml.get_sweep_pages())
                                return s_id, catalog, sweep_err, reqs, False, bool(sweep_err and not catalog)
                            return s_id, None, None, 0, False, False

                        conn_st = get_connector(store, proxy_name=proxy_name)
                        if conn_st.is_global_sweep_enabled():
                            should_force = force_refresh or (trigger == "scheduled")
                            min_age = 2.0 if (trigger == "scheduled" and not force_refresh) else 0.0
                            catalog, cat_err, from_cache, pages = await self.get_or_refresh_store_catalog(
                                client,
                                store,
                                proxy_name,
                                force_refresh=should_force,
                                min_refresh_age_hours=min_age,
                            )
                            cached_meta = self._load_store_catalog_cache(s_id)
                            is_complete = bool(cached_meta.get("is_complete", bool(conn_st.get_catalog_url())))
                            is_blocked = bool(cached_meta.get("blocked_until")) or (cat_err and "anti-bot" in cat_err.lower())
                            reqs = 0 if from_cache else max(1, pages)
                            return s_id, catalog, cat_err, reqs, is_complete, bool(is_blocked)
                        return s_id, None, None, 0, False, False

                self.progress["current_kit"] = "Cargando catálogos globales en caché..."
                if kit_id is None and self.catalog.is_stale(max_age_days=7):
                    try:
                        await self.catalog.sync_from_remote(client=client)
                    except Exception as exc:
                        logger.debug("No se pudo refrescar catálogo maestro Bandai: %s", exc)
                prep_results = await asyncio.gather(*[_prepare_store_cache(s) for s in stores])
                for s_id, catalog, err_msg, reqs, is_complete, is_blocked in prep_results:
                    stores_queried += reqs
                    if err_msg:
                        errors.append(err_msg)
                    if is_blocked:
                        blocked_stores.add(s_id)
                    if catalog is not None:
                        if catalog or not err_msg:
                            store_catalogs[s_id] = catalog
                            if is_complete:
                                complete_catalog_stores.add(s_id)
                        else:
                            failed_global_stores.add(s_id)

                # Fase 2: Cruce local de toda la Watchlist contra el caché global + goteo puntual cacheado en JP parciales
                # Priorizar los kits que tienen 0 coincidencias en caché para que el cupo puntual JP vaya primero a kits sin stock
                global_punctual_budget: dict[int, int] = {}
                max_global_punctual_per_store = 12

                def _quick_cache_hits(k_row: dict[str, Any]) -> int:
                    hits_cnt = 0
                    q_ar_l = json.loads(k_row.get("queries_ar") or "[]")
                    q_ar0 = q_ar_l[0] if q_ar_l else ""
                    for s_row in stores:
                        sid = int(s_row["id"])
                        if sid in store_catalogs and MercadoLibreARConnector.match_catalog_for_kit(
                            store_catalogs[sid], k_row, query_ar=q_ar0, max_results=1
                        ):
                            hits_cnt += 1
                    return hits_cnt

                if kit_id is None and len(kits) > 1:
                    kits.sort(key=_quick_cache_hits)

                for kit_idx, kit in enumerate(kits):
                    self.progress["current_kit"] = kit["name"]
                    queries_jp = json.loads(kit.get("queries_jp") or "[]")
                    queries_en = json.loads(kit.get("queries_en") or "[]")
                    queries_ar = json.loads(kit.get("queries_ar") or "[]")

                    # Si faltan queries por plataforma, generarlas 1 sola vez con IA (cacheado) y guardarlas en el kit
                    if not queries_jp or not queries_en or not queries_ar:
                        plan, _ = await classifier.optimize_search_queries_async(kit["name"])
                        queries_jp = queries_jp or [plan.query_jp]
                        queries_en = queries_en or [plan.query_en]
                        queries_ar = queries_ar or [plan.query_ar]
                        with self.db.connect() as conn:
                            conn.execute(
                                "UPDATE kits SET queries_jp = ?, queries_en = ?, queries_ar = ? WHERE id = ?",
                                (
                                    json.dumps(queries_jp, ensure_ascii=False),
                                    json.dumps(queries_en, ensure_ascii=False),
                                    json.dumps(queries_ar, ensure_ascii=False),
                                    kit["id"],
                                ),
                            )
                        kit["queries_jp"] = json.dumps(queries_jp, ensure_ascii=False)
                        kit["queries_en"] = json.dumps(queries_en, ensure_ascii=False)
                        kit["queries_ar"] = json.dumps(queries_ar, ensure_ascii=False)

                    tasks = []
                    swept_results: list[tuple[dict[str, Any], list[RawListing], str | None, bool]] = []
                    for store in stores:
                        s_id = int(store["id"])
                        if s_id in failed_global_stores:
                            continue

                        if s_id in store_catalogs:
                            ident_map = self._get_store_identities_map(store["slug"])
                            matched = MercadoLibreARConnector.match_catalog_for_kit(
                                store_catalogs[s_id],
                                kit,
                                query_ar=queries_ar[0] if queries_ar else "",
                                max_results=10,
                                identities=ident_map,
                            )
                            # Consulta puntual cacheada cuando el barrido parcial no trajo el kit:
                            # - Mercado Libre SerpApi: SOLO en escaneo individual (kit_id is not None) para cuidar créditos mensuales.
                            # - Tiendas JP parciales gratuitas (Mandarake/Solaris/HLJ/Suruga-ya/Amazon JP): también en escaneo global
                            #   con goteo acotado (máx 8 kits nuevos por tienda/corrida) y caché negativa de 6h para no saturar.
                            if (
                                not matched
                                and s_id not in complete_catalog_stores
                                and s_id not in blocked_stores
                            ):
                                if store["adapter"] == "mercadolibre_ar":
                                    if kit_id is not None:
                                        conn_ml = get_connector(store, proxy_name=proxy_name)
                                        if isinstance(conn_ml, MercadoLibreARConnector) and conn_ml.get_provider() == "serpapi":
                                            query = queries_ar[0]
                                            ml_meta = self._load_ml_sweep_cache()
                                            ml_ttl = max(1.0, float(conn_ml.config.get("sweep_interval_hours") or 12.0))
                                            if force_refresh or not self._is_punctual_query_cached(ml_meta, query, ml_ttl):
                                                tasks.append(_fetch_store(client, store, query))
                                                continue
                                elif store["adapter"] != "mercari_jp" and (
                                    kit_id is not None
                                    or (
                                        store["region"] == "JP"
                                        and global_punctual_budget.get(s_id, 0) < max_global_punctual_per_store
                                    )
                                ):
                                    fallback_q = ""
                                    if store["region"] == "AR":
                                        query = queries_ar[0]
                                    elif store["adapter"] in english_jp_adapters:
                                        query = queries_en[0]
                                    else:
                                        query = queries_jp[0]
                                        if store["adapter"] == "mandarake" and queries_en:
                                            fallback_q = queries_en[0]
                                    conn_chk = get_connector(store, proxy_name=proxy_name)
                                    cached_meta = self._load_store_catalog_cache(s_id)
                                    if force_refresh or not self._is_punctual_query_cached(
                                        cached_meta, query, conn_chk.get_cache_hours()
                                    ):
                                        if kit_id is None:
                                            global_punctual_budget[s_id] = global_punctual_budget.get(s_id, 0) + 1
                                        tasks.append(
                                            _fetch_store(
                                                client,
                                                store,
                                                query,
                                                jan_code=str(kit.get("jan_code") or ""),
                                                fallback_query=fallback_q,
                                            )
                                        )
                                        continue

                            swept_results.append((store, matched, None, s_id in complete_catalog_stores))
                            continue

                        # Tienda con global_sweep desactivado manualmente -> consulta puntual clásica
                        if store["region"] == "AR":
                            query = queries_ar[0]
                        elif store["adapter"] in english_jp_adapters:
                            query = queries_en[0]
                        else:
                            query = queries_jp[0]
                        tasks.append(_fetch_store(client, store, query))
                    stores_queried += len(tasks)

                    batch_results = list(await asyncio.gather(*tasks)) + swept_results
                    cross_store_items: list[tuple[dict[str, Any], Any]] = []
                    seen_by_store: dict[int, list[str]] = {}
                    ok_store_complete: dict[int, bool] = {}

                    for store, raw_listings, err_msg, is_authoritative in batch_results:
                        if err_msg:
                            errors.append(err_msg)
                            if "bloqueo" in err_msg.lower() or "anti-bot" in err_msg.lower():
                                blocked_stores.add(int(store["id"]))
                            continue
                        s_id = int(store["id"])
                        ok_store_complete[s_id] = is_authoritative
                        for raw in raw_listings:
                            cross_store_items.append((store, raw))
                            seen_by_store.setdefault(s_id, []).append(raw.external_id)

                    # 1 sola llamada compacta multi-tienda a Gemini por kit (en vez de 1 por tienda)
                    evaluated = await classifier.evaluate_kit_cross_store_async(kit, cross_store_items)
                    listings_found += len(evaluated)
                    self.progress["listings_found"] = listings_found
                    if classifier.last_status_note:
                        self.progress["ai_status"] = classifier.last_status_note

                    for store, raw, ev, ai_hash in evaluated:
                        breakdown = calculate_landed_cost(
                            price_original=raw.price_original,
                            currency=raw.currency,
                            region=store["region"],
                            box_tier=kit["box_tier"],
                            fx=fx,
                            landed_cfg=landed_cfg,
                            store_adapter=store["adapter"],
                            supports_free_shipping=bool(store.get("supports_free_shipping", 0)),
                        )
                        self._upsert_listing_and_snapshot(
                            kit_id=int(kit["id"]),
                            store_id=int(store["id"]),
                            raw=raw,
                            ev=ev,
                            ai_hash=ai_hash,
                            price_ars_base=breakdown.price_ars_base,
                            price_ars_landed=breakdown.price_ars_landed,
                        )
                        # Auto-completar JAN-13 en la Watchlist si el kit no tenía y una publicación válida lo trae
                        if ev.is_match and ev.is_authentic_bandai and not (kit.get("jan_code") or "").strip():
                            det_jan = extract_jan_code(raw.url, raw.title, raw.external_id)
                            if det_jan:
                                kit["jan_code"] = det_jan
                                with self.db.connect() as conn:
                                    conn.execute(
                                        "UPDATE kits SET jan_code = ? WHERE id = ? AND (jan_code IS NULL OR jan_code = '')",
                                        (det_jan, int(kit["id"])),
                                    )

                    for s_id, is_authoritative in ok_store_complete.items():
                        self._deactivate_missing(
                            int(kit["id"]),
                            s_id,
                            seen_by_store.get(s_id, []),
                            partial_sweep=not is_authoritative,
                        )

                    kit_alerts = alert_engine.evaluate_kit(int(kit["id"]), scan_started_at=now_start)
                    all_new_alerts.extend(kit_alerts)
                    self.progress["done_kits"] = kit_idx + 1

            # Traducir por lotes cualquier oferta nueva en japonés de Mercado Global (cacheado permanente en SQLite)
            if kit_id is None:
                try:
                    tr_res = await classifier.translate_japanese_market_offers_async(max_batches=4, batch_size=35)
                    if tr_res.get("translated") or tr_res.get("invalidated"):
                        self.market_index.recanonicalize_all()
                except Exception as exc:
                    logger.debug("Error traduciendo títulos JP de Mercado Global: %s", exc)

            await dispatcher.dispatch_alerts(all_new_alerts)

            finished = utcnow_iso()
            with self.db.connect() as conn:
                conn.execute(
                    """
                    UPDATE scrape_runs
                    SET status = 'completed', kits_scanned = ?, stores_queried = ?,
                        listings_found = ?, new_alerts = ?, ai_calls = ?,
                        errors_json = ?, finished_at = ?
                    WHERE id = ?
                    """,
                    (
                        len(kits),
                        stores_queried,
                        listings_found,
                        len(all_new_alerts),
                        classifier.calls_made_in_run,
                        json.dumps(errors[:50], ensure_ascii=False),
                        finished,
                        run_id,
                    ),
                )

            return {
                "run_id": run_id,
                "status": "completed",
                "kits_scanned": len(kits),
                "stores_queried": stores_queried,
                "listings_found": listings_found,
                "new_alerts": len(all_new_alerts),
                "ai_calls": classifier.calls_made_in_run,
                "errors_count": len(errors),
            }

    def _mark_store_status(self, store_id: int, status: str, error: str) -> None:
        with self.db.connect() as conn:
            conn.execute(
                "UPDATE stores SET last_status = ?, last_error = ?, last_checked_at = ? WHERE id = ?",
                (status, error[:260], utcnow_iso(), store_id),
            )

    def _upsert_listing_and_snapshot(
        self,
        *,
        kit_id: int,
        store_id: int,
        raw: Any,
        ev: Any,
        ai_hash: str,
        price_ars_base: float,
        price_ars_landed: float,
    ) -> int:
        now = utcnow_iso()
        with self.db.connect() as conn:
            # No contaminar el historial de un kit con resultados irrelevantes que ni siquiera mencionan el modelo
            if (not ev.is_match) and str(ev.reason or "").startswith("Faltan términos:"):
                existing = conn.execute(
                    "SELECT id FROM listings WHERE kit_id = ? AND store_id = ? AND external_id = ?",
                    (kit_id, store_id, raw.external_id),
                ).fetchone()
                if not existing:
                    return 0
            conn.execute(
                """
                INSERT INTO listings (
                    kit_id, store_id, external_id, url, proxy_url, title,
                    seller_name, seller_type, condition, in_stock, image_url,
                    price_original, currency, price_ars_base, price_ars_landed,
                    is_valid_match, is_authentic_bandai, ai_confidence, ai_reason,
                    ai_hash, first_seen_at, last_seen_at, is_active
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1)
                ON CONFLICT(kit_id, store_id, external_id) DO UPDATE SET
                    url = excluded.url,
                    proxy_url = excluded.proxy_url,
                    title = excluded.title,
                    seller_name = excluded.seller_name,
                    seller_type = excluded.seller_type,
                    condition = excluded.condition,
                    in_stock = excluded.in_stock,
                    image_url = excluded.image_url,
                    price_original = excluded.price_original,
                    currency = excluded.currency,
                    price_ars_base = excluded.price_ars_base,
                    price_ars_landed = excluded.price_ars_landed,
                    is_valid_match = excluded.is_valid_match,
                    is_authentic_bandai = excluded.is_authentic_bandai,
                    ai_confidence = excluded.ai_confidence,
                    ai_reason = excluded.ai_reason,
                    ai_hash = excluded.ai_hash,
                    last_seen_at = excluded.last_seen_at,
                    is_active = 1
                """,
                (
                    kit_id,
                    store_id,
                    raw.external_id,
                    raw.url,
                    raw.proxy_url,
                    raw.title,
                    raw.seller_name,
                    ev.seller_type,
                    ev.condition,
                    int(raw.in_stock),
                    raw.image_url,
                    raw.price_original,
                    raw.currency,
                    price_ars_base,
                    price_ars_landed,
                    int(ev.is_match),
                    int(ev.is_authentic_bandai),
                    ev.confidence,
                    ev.reason,
                    ai_hash,
                    now,
                    now,
                ),
            )
            listing_id = int(
                conn.execute(
                    "SELECT id FROM listings WHERE kit_id = ? AND store_id = ? AND external_id = ?",
                    (kit_id, store_id, raw.external_id),
                ).fetchone()["id"]
            )
            if ev.is_match and ev.is_authentic_bandai:
                conn.execute(
                    """
                    INSERT INTO price_snapshots (
                        listing_id, kit_id, store_id, price_original, currency,
                        price_ars_base, price_ars_landed, in_stock, captured_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        listing_id,
                        kit_id,
                        store_id,
                        raw.price_original,
                        raw.currency,
                        price_ars_base,
                        price_ars_landed,
                        int(raw.in_stock),
                        now,
                    ),
                )
            return listing_id

    def _deactivate_missing(
        self,
        kit_id: int,
        store_id: int,
        seen_ids: list[str],
        *,
        partial_sweep: bool = False,
    ) -> None:
        with self.db.connect() as conn:
            if not seen_ids:
                if partial_sweep:
                    # En barridos parciales (ej. top 48 de Amazon JP), no borrar listados vistos hace menos de 72h
                    cutoff = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat()
                    conn.execute(
                        "UPDATE listings SET is_active = 0 WHERE kit_id = ? AND store_id = ? AND last_seen_at < ?",
                        (kit_id, store_id, cutoff),
                    )
                    return
                conn.execute(
                    "UPDATE listings SET is_active = 0 WHERE kit_id = ? AND store_id = ?",
                    (kit_id, store_id),
                )
                return
            placeholders = ",".join("?" for _ in seen_ids)
            conn.execute(
                f"UPDATE listings SET is_active = 0 WHERE kit_id = ? AND store_id = ? AND external_id NOT IN ({placeholders})",
                [kit_id, store_id, *seen_ids],
            )

    async def discover_query(
        self,
        query: str,
        box_tier: str | None = None,
        *,
        punctual_fallback: bool = False,
    ) -> dict[str, Any]:
        """Búsqueda libre priorizando caché global de todas las tiendas; consulta puntual solo para desambiguación."""
        q = (query or "").strip()
        if not q:
            return {"query": "", "query_plan": None, "official_msrp": None, "results": [], "errors": []}

        with self.db.connect() as conn:
            stores = [dict(r) for r in conn.execute("SELECT * FROM stores WHERE enabled = 1").fetchall()]

        landed_cfg = self.db.get_setting("landed_cost")
        proxy_name = str(landed_cfg.get("proxy_name") or "JPFans")
        fx = self.db.get_latest_fx()
        classifier = AIClassifier(self.db, env_api_key=self.env_gemini_api_key)

        # 1. Armar las mejores queries por plataforma (JP / EN / AR) en 1 sola llamada cacheada
        plan, plan_source = await classifier.optimize_search_queries_async(q)
        effective_box = box_tier or plan.box_tier
        english_jp_adapters = {"hlj", "surugaya_en", "mandarake", "amazon_jp", "shopify", "amiami", "plaza_japan"}
        sem = asyncio.Semaphore(4)

        cached_ml = self._load_ml_sweep_cache()
        cached_ml_items = [RawListing(**x) for x in cached_ml.get("items", [])] if cached_ml.get("items") else []

        virtual = {
            "name": plan.official_name or q,
            "grade": plan.grade,
            "jan_code": plan.jan_code,
            "required_keywords": plan.required_keywords,
            "queries_jp": [plan.query_jp],
            "queries_en": [plan.query_en],
        }

        cache_stores_used = 0
        punctual_queries_made = 0
        missing_punctual_stores: list[str] = []

        async def _query_one(client: httpx.AsyncClient, store: dict[str, Any]):
            nonlocal cache_stores_used, punctual_queries_made
            connector = get_connector(store, proxy_name=proxy_name)
            s_id = int(store["id"])

            if isinstance(connector, MercadoLibreARConnector) and connector.is_sweep_enabled():
                if cached_ml_items:
                    cache_stores_used += 1
                    ident_map = self._get_store_identities_map(store["slug"])
                    local_hits = MercadoLibreARConnector.match_catalog_for_kit(
                        cached_ml_items,
                        virtual,
                        query_ar=plan.query_ar,
                        max_results=8,
                        identities=ident_map,
                    )
                    return store, local_hits, None
                # Sin caché de ML todavía -> no gastar créditos en búsqueda libre
                return store, [], None

            if store["region"] == "AR":
                store_q = plan.query_ar
            elif store["adapter"] in english_jp_adapters:
                store_q = plan.query_en
            else:
                store_q = plan.query_jp

            if connector.is_global_sweep_enabled():
                cat_items, cat_err, _, _ = await self.get_or_refresh_store_catalog(client, store, proxy_name)
                cached_meta = self._load_store_catalog_cache(s_id)
                is_complete = bool(cached_meta.get("is_complete", bool(connector.get_catalog_url())))
                is_blocked = bool(cached_meta.get("blocked_until")) or bool(cat_err and "anti-bot" in cat_err.lower())
                already_checked = self._is_punctual_query_cached(cached_meta, store_q, connector.get_cache_hours())

                if cat_items:
                    cache_stores_used += 1
                    ident_map = self._get_store_identities_map(store["slug"])
                    local_hits = MercadoLibreARConnector.match_catalog_for_kit(
                        cat_items,
                        virtual,
                        query_ar=plan.query_ar,
                        max_results=8,
                        identities=ident_map,
                    )
                    if local_hits or is_complete or is_blocked or already_checked or not punctual_fallback:
                        if not local_hits and not is_complete and not is_blocked and not already_checked:
                            missing_punctual_stores.append(str(store["name"]))
                        return store, local_hits, None
                elif is_blocked or already_checked or not punctual_fallback:
                    if not is_blocked and not is_complete and not already_checked:
                        missing_punctual_stores.append(str(store["name"]))
                    return store, [], cat_err

            # Consulta puntual solo cuando global_sweep está desactivado o el usuario pidió desambiguación en vivo
            per_store_timeout = 55.0 if connector.config.get("apify_token") else 25.0 if connector.config.get("serpapi_key") else 14.0
            async with sem:
                try:
                    punctual_queries_made += 1
                    items = await asyncio.wait_for(connector.search(client, store_q, max_results=8), timeout=per_store_timeout)
                    self._mark_store_status(s_id, "ok", "")
                    if store["adapter"] != "mercadolibre_ar" and connector.is_global_sweep_enabled():
                        self._merge_punctual_into_store_cache(s_id, store_q, items)
                    return store, items, None
                except ConnectorBlockedError as exc:
                    self._mark_store_status(s_id, "blocked", str(exc))
                    if store["adapter"] != "mercadolibre_ar":
                        self._mark_store_cooldown(s_id)
                    return store, [], f"[{store['slug']}] {exc}"
                except Exception as exc:
                    # Recordar que ya se intentó consultar esta query en la tienda para no re-ofrecerla en bucle
                    if store["adapter"] != "mercadolibre_ar" and connector.is_global_sweep_enabled():
                        self._merge_punctual_into_store_cache(s_id, store_q, [])
                    return store, [], f"[{store['slug']}] {exc}"

        async with httpx.AsyncClient(timeout=18.0, follow_redirects=True) as client:
            msrp_task = asyncio.create_task(lookup_official_msrp(plan.query_en, client=client))
            store_results = await asyncio.gather(*[_query_one(client, s) for s in stores])
            official_msrp = await msrp_task

        virtual_kit = {
            "id": 0,
            "name": plan.official_name or q,
            "grade": plan.grade,
            "scale": plan.scale,
            "msrp_jpy": official_msrp["msrp_jpy"] if official_msrp else 0,
            "required_keywords": plan.required_keywords,
            "excluded_keywords": plan.excluded_keywords,
            "queries_jp": [plan.query_jp],
        }

        cross_items: list[tuple[dict[str, Any], Any]] = []
        errors: list[str] = []
        for store, raw_items, err in store_results:
            if err:
                errors.append(err)
                continue
            for item in raw_items:
                cross_items.append((store, item))

        # 2. Validar TODOS los resultados de todas las tiendas en 1 solo lote compacto
        evaluated = await classifier.evaluate_kit_cross_store_async(virtual_kit, cross_items)
        combined: list[dict[str, Any]] = []
        for store, raw, ev, ai_hash in evaluated:
            if not raw.in_stock or not ev.is_match or not ev.is_authentic_bandai:
                continue
            bd = calculate_landed_cost(
                price_original=raw.price_original,
                currency=raw.currency,
                region=store["region"],
                box_tier=effective_box,
                fx=fx,
                landed_cfg=landed_cfg,
                store_adapter=store["adapter"],
                supports_free_shipping=bool(store.get("supports_free_shipping", 0)),
            )
            msrp_ratio = None
            if official_msrp and raw.currency == "JPY" and official_msrp["msrp_jpy"] > 0:
                msrp_ratio = round((raw.price_original / official_msrp["msrp_jpy"] - 1.0) * 100.0, 1)
            combined.append(
                {
                    "store_id": int(store["id"]),
                    "store_name": store["name"],
                    "store_slug": store["slug"],
                    "region": store["region"],
                    "external_id": raw.external_id,
                    "title": raw.title,
                    "seller_name": raw.seller_name,
                    "seller_type": ev.seller_type,
                    "condition": ev.condition,
                    "in_stock": raw.in_stock,
                    "image_url": raw.image_url,
                    "price_original": raw.price_original,
                    "currency": raw.currency,
                    "price_ars_base": bd.price_ars_base,
                    "price_ars_landed": bd.price_ars_landed,
                    "vs_msrp_pct": msrp_ratio,
                    "url": raw.url,
                    "proxy_url": raw.proxy_url,
                    "ai_confidence": ev.confidence,
                    "ai_reason": ev.reason,
                    "ai_hash": ai_hash,
                }
            )

        combined.sort(key=lambda x: x["price_ars_landed"])
        return {
            "query": q,
            "query_plan": plan.model_dump(),
            "query_plan_source": plan_source,
            "official_msrp": official_msrp,
            "ai_status": classifier.last_status_note or "Heurístico",
            "ai_calls": classifier.calls_made_in_run,
            "ai_tokens": classifier.tokens_used_in_run,
            "cache_stores_used": cache_stores_used,
            "punctual_queries_made": punctual_queries_made,
            "can_punctual_disambiguate": (len(missing_punctual_stores) > 0) and not punctual_fallback,
            "missing_stores_count": len(missing_punctual_stores),
            "missing_store_names": missing_punctual_stores,
            "results": combined,
            "errors": errors,
        }
