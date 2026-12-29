"""Aplicación FastAPI principal: REST API + Dashboard Web + Ciclo de vida del Scheduler."""

from __future__ import annotations

import asyncio
import json
import logging
import os
import re
import sqlite3
import statistics
import tempfile
from contextlib import asynccontextmanager
from datetime import date
from pathlib import Path
from typing import Any

import httpx
from fastapi import BackgroundTasks, Body, FastAPI, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, Response
from fastapi.staticfiles import StaticFiles
from fastapi.templating import Jinja2Templates
from pydantic import BaseModel

from pricehunter import __version__
from pricehunter.config import RuntimeConfig
from pricehunter.connectors.registry import AVAILABLE_ADAPTERS, get_connector
from pricehunter.db.database import Database, utcnow_iso
from pricehunter.db.models import ChannelIn, ChannelPatch, KitIn, StoreIn, StorePatch
from pricehunter.db.seed import seed_initial_data
from pricehunter.services.ai_classifier import AIClassifier
from pricehunter.services.bandai_msrp import lookup_official_msrp
from pricehunter.services.fx import fetch_and_store_fx
from pricehunter.services.landed_cost import calculate_landed_cost
from pricehunter.services.notifiers import ALL_ALERT_TYPES, NotificationDispatcher
from pricehunter.services.scanner import ScanService
from pricehunter.services.store_prober import probe_store_url

logger = logging.getLogger(__name__)

WEB_DIR = Path(__file__).resolve().parent
TEMPLATES = Jinja2Templates(directory=str(WEB_DIR / "templates"))


class SimulateRequest(BaseModel):
    price_original: float | None = None
    price_jpy: float | None = None  # Compatibilidad retroactiva
    currency: str = "JPY"
    box_tier: str = "medium"
    store_adapter: str = "mercari_jp"
    supports_free_shipping: bool = False
    shipping_mode: str | None = None
    custom_shipping_amount: float | None = None
    custom_shipping_currency: str = "USD"
    local_ar_price: float | None = None


class DiscoverRequest(BaseModel):
    query: str
    box_tier: str | None = None
    punctual_fallback: bool = False


class MsrpLookupRequest(BaseModel):
    query: str


class StoreProbeRequest(BaseModel):
    url: str
    query: str = ""


def create_app(config: RuntimeConfig | None = None) -> FastAPI:
    cfg = config or RuntimeConfig.from_env()
    db = Database(cfg.db_path)
    seed_initial_data(db)
    scanner = ScanService(db, env_gemini_api_key=cfg.env_gemini_api_key)

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        # Marcar corridas huérfanas de un reinicio/corte anterior como interrumpidas
        with db.connect() as conn:
            conn.execute(
                "UPDATE scrape_runs SET status = 'interrupted', finished_at = ? WHERE status = 'running'",
                (utcnow_iso(),),
            )
            mkt_cnt = int(conn.execute("SELECT COUNT(*) AS c FROM market_offers").fetchone()["c"])
        if mkt_cnt == 0:
            try:
                bf = scanner.market_index.backfill_from_caches()
                if bf["upserted"]:
                    logger.info("Índice global de mercado inicializado desde caché (%d ofertas)", bf["upserted"])
            except Exception:
                pass
        else:
            try:
                recan = scanner.market_index.recanonicalize_all()
                if recan:
                    logger.info("Índice global de mercado re-canonicalizado al iniciar (%d ofertas actualizadas)", recan)
            except Exception:
                pass
        if not cfg.disable_scheduler:
            scanner.start_scheduler()
            logger.info("Scheduler PriceHunter iniciado. Próximas corridas: %s", scanner.next_runs())
            if scanner.catalog.count() == 0:
                async def _bootstrap_catalog():
                    try:
                        await scanner.catalog.sync_from_remote()
                        recan2 = scanner.market_index.recanonicalize_all()
                        logger.info("Catálogo maestro Bandai listo al arranque (%d ofertas re-enlazadas)", recan2)
                    except Exception as exc:
                        logger.debug("No se pudo inicializar catálogo maestro al arranque: %s", exc)

                asyncio.create_task(_bootstrap_catalog())
        yield
        scanner.stop_scheduler()

    app = FastAPI(
        title="PriceHunter",
        version=__version__,
        description="Monitor y arbitraje de precios de model kits (Japón ↔ Argentina)",
        lifespan=lifespan,
    )
    app.state.config = cfg
    app.state.db = db
    app.state.scanner = scanner

    app.mount("/static", StaticFiles(directory=str(WEB_DIR / "static")), name="static")

    @app.get("/", response_class=HTMLResponse)
    async def index(request: Request):
        return TEMPLATES.TemplateResponse(request, "index.html", {"version": __version__})

    @app.get("/health")
    async def health():
        return {
            "status": "ok",
            "version": __version__,
            "scanning": scanner.is_scanning,
            "next_runs": scanner.next_runs(),
        }

    def _recalculate_active_listings(fx_row: dict[str, Any], landed_cfg: dict[str, Any]) -> int:
        with db.connect() as conn:
            rows = conn.execute(
                """
                SELECT l.id, l.price_original, l.currency, k.box_tier,
                       s.region, s.adapter, s.supports_free_shipping
                FROM listings l
                JOIN kits k ON k.id = l.kit_id
                JOIN stores s ON s.id = l.store_id
                WHERE l.is_active = 1
                """
            ).fetchall()
            for row in rows:
                bd = calculate_landed_cost(
                    price_original=float(row["price_original"]),
                    currency=row["currency"],
                    region=row["region"],
                    box_tier=row["box_tier"],
                    fx=fx_row,
                    landed_cfg=landed_cfg,
                    store_adapter=row["adapter"],
                    supports_free_shipping=bool(row["supports_free_shipping"]),
                )
                conn.execute(
                    "UPDATE listings SET price_ars_base = ?, price_ars_landed = ? WHERE id = ?",
                    (bd.price_ars_base, bd.price_ars_landed, row["id"]),
                )
        return len(rows)

    # --- Overview / Dashboard ---
    @app.get("/api/overview")
    async def api_overview(official_only: bool = Query(default=False)):
        fx = db.get_latest_fx()
        ai_cfg = db.get_setting("ai")
        sched_cfg = db.get_setting("schedule")
        alert_rules = db.get_setting("alert_rules")
        landed_cfg = db.get_setting("landed_cost")
        proxy_name = str(landed_cfg.get("proxy_name") or "JPFans")
        local_margin_pct = float(alert_rules.get("local_beats_import_margin_pct") or 10.0)
        local_margin_mult = 1.0 + local_margin_pct / 100.0

        with db.connect() as conn:
            kits = [dict(r) for r in conn.execute("SELECT * FROM kits ORDER BY id ASC").fetchall()]
            stores = [dict(r) for r in conn.execute("SELECT * FROM stores ORDER BY region DESC, name ASC").fetchall()]
            listings_rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT l.*, s.slug AS store_slug, s.name AS store_name, s.region AS store_region
                    FROM listings l
                    JOIN stores s ON s.id = l.store_id
                    WHERE l.is_active = 1 AND l.in_stock = 1 AND l.is_valid_match = 1
                      AND l.is_authentic_bandai = 1 AND s.enabled = 1
                    ORDER BY l.price_ars_landed ASC
                    """
                ).fetchall()
            ]
            recent_alerts = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT a.*, k.name AS kit_name, l.url AS listing_url, l.proxy_url,
                           l.price_original, l.currency, l.price_ars_base, l.price_ars_landed,
                           s.name AS store_name, s.region AS store_region, l.seller_name, l.seller_type
                    FROM alerts a
                    JOIN kits k ON k.id = a.kit_id
                    JOIN listings l ON l.id = a.listing_id
                    JOIN stores s ON s.id = l.store_id
                    ORDER BY a.id DESC LIMIT 25
                    """
                ).fetchall()
            ]
            last_run = conn.execute("SELECT * FROM scrape_runs ORDER BY id DESC LIMIT 1").fetchone()
            last_completed = conn.execute(
                "SELECT finished_at FROM scrape_runs WHERE status = 'completed' ORDER BY id DESC LIMIT 1"
            ).fetchone()
            scanned_kit_ids = {
                int(r["kit_id"])
                for r in conn.execute("SELECT DISTINCT kit_id FROM listings").fetchall()
            }

        if official_only:
            listings_rows = [x for x in listings_rows if x["seller_type"] == "official_shop"]

        by_kit: dict[int, list[dict[str, Any]]] = {}
        for item in listings_rows:
            by_kit.setdefault(int(item["kit_id"]), []).append(item)

        jpy_per_usd = float(fx.get("jpy_per_usd") or 152.0)
        comparisons = []
        for k in kits:
            if not k["enabled"]:
                continue
            k_items = by_kit.get(int(k["id"]), [])
            jp = [x for x in k_items if x["store_region"] == "JP"]
            ar = [x for x in k_items if x["store_region"] == "AR"]
            best_jp = jp[0] if jp else None
            best_ar = min(ar, key=lambda x: x["price_ars_landed"]) if ar else None
            ar_median = round(statistics.median([x["price_ars_landed"] for x in ar]), 2) if ar else None

            jp_vs_msrp_pct = None
            msrp_jpy = int(k.get("msrp_jpy") or 0)
            if best_jp and msrp_jpy > 0:
                orig_cur = (best_jp.get("currency") or "JPY").upper()
                orig_val = float(best_jp.get("price_original") or 0)
                if orig_val > 0:
                    jp_equiv = orig_val if orig_cur == "JPY" else orig_val * jpy_per_usd
                    jp_vs_msrp_pct = round((jp_equiv / msrp_jpy - 1.0) * 100)

            verdict = "sin_datos"
            was_scanned = (int(k["id"]) in scanned_kit_ids) or bool(
                last_completed and last_completed["finished_at"] and str(k.get("created_at") or "") <= str(last_completed["finished_at"])
            )
            verdict_label = "Sin stock actual" if was_scanned else "Pendiente de escaneo"
            savings_vs_ar = None
            savings_ars = None
            if best_jp and best_ar:
                ar_eff = float(best_ar["price_ars_landed"] or best_ar["price_ars_base"])
                if ar_eff <= best_jp["price_ars_landed"] * local_margin_mult:
                    verdict = "local_conviene"
                    verdict_label = "Conviene Local AR"
                    savings_vs_ar = round((1 - ar_eff / best_jp["price_ars_landed"]) * 100, 1)
                    savings_ars = round(best_jp["price_ars_landed"] - ar_eff, 2)
                else:
                    verdict = "importar_jp"
                    verdict_label = "Conviene Importar JP"
                    if ar_eff and ar_eff > 0:
                        savings_vs_ar = round((1 - best_jp["price_ars_landed"] / ar_eff) * 100, 1)
                        savings_ars = round(ar_eff - best_jp["price_ars_landed"], 2)
            elif best_jp:
                verdict = "solo_jp"
                verdict_label = "Solo en JP"
            elif best_ar:
                verdict = "solo_ar"
                verdict_label = "Solo en AR"

            try:
                qjp_list = json.loads(k.get("queries_jp") or "[]")
            except Exception:
                qjp_list = []
            comparisons.append(
                {
                    "kit": {
                        "id": k["id"],
                        "name": k["name"],
                        "grade": k["grade"],
                        "scale": k["scale"],
                        "mold_year": k["mold_year"],
                        "msrp_jpy": k["msrp_jpy"],
                        "box_tier": k["box_tier"],
                        "target_ars_local": k.get("target_ars_local"),
                        "query_jp": str(qjp_list[0]) if qjp_list else k["name"],
                        "enabled": bool(k["enabled"]),
                        "notes": k["notes"],
                    },
                    "best_jp": best_jp,
                    "best_ar": best_ar,
                    "ar_median": ar_median,
                    "jp_vs_msrp_pct": jp_vs_msrp_pct,
                    "listings_count": len(k_items),
                    "verdict": verdict,
                    "verdict_label": verdict_label,
                    "savings_pct": savings_vs_ar,
                    "savings_ars": savings_ars,
                }
            )

        # Ordenar priorizando primero oportunidades en Argentina y luego excepcionales de Japón
        verdict_rank = {
            "local_conviene": 0,
            "importar_jp": 1,
            "solo_ar": 2,
            "solo_jp": 3,
            "sin_datos": 4,
        }
        comparisons.sort(
            key=lambda c: (
                verdict_rank.get(c["verdict"], 5),
                -(c["savings_pct"] if c["savings_pct"] is not None else -9999.0),
                -(c["savings_ars"] if c["savings_ars"] is not None else 0.0),
                c["kit"]["id"],
            )
        )

        comp_by_kit = {int(c["kit"]["id"]): c for c in comparisons}
        for alert in recent_alerts:
            comp = comp_by_kit.get(int(alert["kit_id"]))
            if comp:
                alert["best_jp_landed"] = comp["best_jp"]["price_ars_landed"] if comp["best_jp"] else None
                alert["best_ar_base"] = comp["best_ar"]["price_ars_base"] if comp["best_ar"] else None

        local_deals = [c for c in comparisons if c["verdict"] == "local_conviene" and (c["savings_ars"] or 0) > 0]
        import_deals = [c for c in comparisons if c["verdict"] == "importar_jp" and (c["savings_ars"] or 0) > 0]
        best_pool = local_deals or import_deals
        best_deal_row = max(best_pool, key=lambda c: c["savings_ars"] or 0, default=None)
        best_deal = (
            {
                "kit_id": best_deal_row["kit"]["id"],
                "kit_name": best_deal_row["kit"]["name"],
                "savings_ars": best_deal_row["savings_ars"],
                "savings_pct": best_deal_row["savings_pct"],
                "verdict": best_deal_row["verdict"],
            }
            if best_deal_row
            else None
        )

        return {
            "fx": fx,
            "proxy_name": proxy_name,
            "kpis": {
                "kits_total": len(kits),
                "kits_enabled": sum(1 for k in kits if k["enabled"]),
                "stores_total": len(stores),
                "stores_enabled": sum(1 for s in stores if s["enabled"]),
                "active_listings": len(listings_rows),
                "alerts_recent": len(recent_alerts),
                "deals_local": sum(1 for c in comparisons if c["verdict"] == "local_conviene"),
                "deals_import": sum(1 for c in comparisons if c["verdict"] == "importar_jp"),
                "solo_jp": sum(1 for c in comparisons if c["verdict"] == "solo_jp"),
                "solo_ar": sum(1 for c in comparisons if c["verdict"] == "solo_ar"),
                "best_deal": best_deal,
                "ai_configured": bool(ai_cfg.get("api_key") or cfg.env_gemini_api_key),
                "ai_model": ai_cfg.get("model", "gemini-4-hydrogen"),
                "ai_calls_today": ai_cfg.get("calls_today", 0),
                "ai_tokens_today": ai_cfg.get("tokens_today", 0),
                "ai_daily_limit": ai_cfg.get("daily_call_limit", 200),
            },
            "schedule": {
                "enabled": sched_cfg.get("enabled", True),
                "hours": sched_cfg.get("hours", []),
                "next_runs": scanner.next_runs(),
                "is_scanning": scanner.is_scanning,
                "progress": scanner.progress,
            },
            "last_run": dict(last_run) if last_run else None,
            "comparisons": comparisons,
            "recent_alerts": recent_alerts,
        }

    # --- Kits / Watchlist ---
    @app.get("/api/kits")
    async def list_kits():
        with db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM kits ORDER BY id ASC").fetchall()]
        for r in rows:
            for col in ("queries_jp", "queries_en", "queries_ar", "required_keywords", "excluded_keywords"):
                r[col] = json.loads(r.get(col) or "[]")
            r["enabled"] = bool(r["enabled"])
        return rows

    @app.post("/api/kits", status_code=201)
    async def create_kit(payload: KitIn):
        now = utcnow_iso()
        q_jp = payload.queries_jp
        q_en = payload.queries_en
        q_ar = payload.queries_ar
        req_kw = payload.required_keywords
        exc_kw = payload.excluded_keywords
        jan_code = re.sub(r"[^0-9]", "", str(payload.jan_code or ""))[:13]
        grade = payload.grade
        scale = payload.scale
        box_tier = payload.box_tier

        # Si el usuario solo escribió el nombre, optimizar búsquedas por plataforma 1 sola vez (cacheado)
        if not q_jp or not q_en or not q_ar:
            clf = AIClassifier(db, env_api_key=cfg.env_gemini_api_key)
            plan, _ = await clf.optimize_search_queries_async(payload.name)
            q_jp = q_jp or [plan.query_jp]
            q_en = q_en or [plan.query_en]
            q_ar = q_ar or [plan.query_ar]
            req_kw = req_kw or plan.required_keywords
            exc_kw = exc_kw or plan.excluded_keywords
            if not jan_code and plan.jan_code:
                jan_code = re.sub(r"[^0-9]", "", str(plan.jan_code))[:13]

        try:
            with db.connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO kits (
                        name, grade, scale, mold_year, msrp_jpy, box_tier,
                        queries_jp, queries_en, queries_ar, required_keywords, excluded_keywords,
                        jan_code, target_ars_local, notes, enabled, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        payload.name.strip(),
                        grade,
                        scale,
                        payload.mold_year,
                        payload.msrp_jpy,
                        box_tier,
                        json.dumps(q_jp, ensure_ascii=False),
                        json.dumps(q_en, ensure_ascii=False),
                        json.dumps(q_ar, ensure_ascii=False),
                        json.dumps(req_kw, ensure_ascii=False),
                        json.dumps(exc_kw, ensure_ascii=False),
                        jan_code,
                        payload.target_ars_local,
                        payload.notes,
                        int(payload.enabled),
                        now,
                        now,
                    ),
                )
                kit_id = int(cur.lastrowid)
                seeded_count = 0
                if payload.initial_listings:
                    store_rows = conn.execute("SELECT id, slug FROM stores").fetchall()
                    store_id_by_slug = {str(r["slug"]): int(r["id"]) for r in store_rows}
                    valid_store_ids = {int(r["id"]) for r in store_rows}
                    for item in payload.initial_listings:
                        s_id = int(item.get("store_id") or 0)
                        if s_id not in valid_store_ids:
                            s_id = store_id_by_slug.get(str(item.get("store_slug") or ""), 0)
                        if s_id not in valid_store_ids:
                            continue
                        ext_id = str(item.get("external_id") or item.get("url") or "").strip()
                        title = str(item.get("title") or "").strip()
                        url = str(item.get("url") or "").strip()
                        price_orig = float(item.get("price_original") or 0)
                        if not ext_id or not title or not url or price_orig <= 0:
                            continue
                        price_base = float(item.get("price_ars_base") or price_orig)
                        price_landed = float(item.get("price_ars_landed") or price_base)
                        currency = str(item.get("currency") or "ARS").upper()
                        cur_l = conn.execute(
                            """
                            INSERT OR REPLACE INTO listings (
                                kit_id, store_id, external_id, url, proxy_url, title,
                                seller_name, seller_type, condition, in_stock, image_url,
                                price_original, currency, price_ars_base, price_ars_landed,
                                is_valid_match, is_authentic_bandai, ai_confidence, ai_reason,
                                ai_hash, first_seen_at, last_seen_at, is_active
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, 1, ?, ?, ?, ?, ?, 1)
                            """,
                            (
                                kit_id,
                                s_id,
                                ext_id,
                                url,
                                str(item.get("proxy_url") or ""),
                                title,
                                str(item.get("seller_name") or ""),
                                str(item.get("seller_type") or "unknown"),
                                str(item.get("condition") or "new_unbuilt"),
                                int(bool(item.get("in_stock", True))),
                                str(item.get("image_url") or ""),
                                price_orig,
                                currency,
                                price_base,
                                price_landed,
                                float(item.get("ai_confidence") or 0.95),
                                str(item.get("ai_reason") or "Validado en búsqueda en vivo"),
                                str(item.get("ai_hash") or ""),
                                now,
                                now,
                            ),
                        )
                        l_id = int(cur_l.lastrowid)
                        conn.execute(
                            """
                            INSERT INTO price_snapshots (
                                listing_id, kit_id, store_id, price_original, currency,
                                price_ars_base, price_ars_landed, in_stock, captured_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                l_id,
                                kit_id,
                                s_id,
                                price_orig,
                                currency,
                                price_base,
                                price_landed,
                                int(bool(item.get("in_stock", True))),
                                now,
                            ),
                        )
                        seeded_count += 1
                return {"id": kit_id, "status": "created", "seeded_listings": seeded_count}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"No se pudo crear el kit: {exc}")

    @app.put("/api/kits/{kit_id}")
    async def update_kit(kit_id: int, payload: KitIn):
        with db.connect() as conn:
            cur = conn.execute(
                """
                UPDATE kits SET
                    name = ?, grade = ?, scale = ?, mold_year = ?, msrp_jpy = ?,
                    box_tier = ?, queries_jp = ?, queries_en = ?, queries_ar = ?, required_keywords = ?,
                    excluded_keywords = ?, jan_code = ?, target_ars_local = ?, notes = ?,
                    enabled = ?, updated_at = ?
                WHERE id = ?
                """,
                (
                    payload.name.strip(),
                    payload.grade,
                    payload.scale,
                    payload.mold_year,
                    payload.msrp_jpy,
                    payload.box_tier,
                    json.dumps(payload.queries_jp, ensure_ascii=False),
                    json.dumps(payload.queries_en, ensure_ascii=False),
                    json.dumps(payload.queries_ar, ensure_ascii=False),
                    json.dumps(payload.required_keywords, ensure_ascii=False),
                    json.dumps(payload.excluded_keywords, ensure_ascii=False),
                    re.sub(r"[^0-9]", "", str(payload.jan_code or ""))[:13],
                    payload.target_ars_local,
                    payload.notes,
                    int(payload.enabled),
                    utcnow_iso(),
                    kit_id,
                ),
            )
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Kit no encontrado")
        return {"id": kit_id, "status": "updated"}

    @app.delete("/api/kits/{kit_id}")
    async def delete_kit(kit_id: int):
        with db.connect() as conn:
            cur = conn.execute("DELETE FROM kits WHERE id = ?", (kit_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Kit no encontrado")
        return {"status": "deleted"}

    @app.get("/api/kits/{kit_id}/history")
    async def kit_history(kit_id: int):
        with db.connect() as conn:
            kit = conn.execute("SELECT * FROM kits WHERE id = ?", (kit_id,)).fetchone()
            if not kit:
                raise HTTPException(status_code=404, detail="Kit no encontrado")
            listings = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT l.*, s.name AS store_name, s.slug AS store_slug, s.region AS store_region
                    FROM listings l
                    JOIN stores s ON s.id = l.store_id
                    WHERE l.kit_id = ? AND l.is_active = 1 AND s.enabled = 1
                    ORDER BY l.is_valid_match DESC, l.price_ars_landed ASC
                    """,
                    (kit_id,),
                ).fetchall()
            ]
            snapshots = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT p.listing_id, p.captured_at, p.price_ars_base, p.price_ars_landed,
                           p.price_original, p.currency, s.name AS store_name, s.region AS store_region,
                           l.title AS listing_title, l.url AS listing_url
                    FROM price_snapshots p
                    JOIN stores s ON s.id = p.store_id
                    LEFT JOIN listings l ON l.id = p.listing_id
                    WHERE p.kit_id = ?
                    ORDER BY p.captured_at ASC LIMIT 300
                    """,
                    (kit_id,),
                ).fetchall()
            ]
        return {"kit": dict(kit), "listings": listings, "snapshots": snapshots}

    # --- Stores ---
    @app.get("/api/adapters")
    async def list_adapters():
        return AVAILABLE_ADAPTERS

    @app.get("/api/stores")
    async def list_stores():
        with db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM stores ORDER BY region DESC, name ASC").fetchall()]
            sweep_row = conn.execute("SELECT value_json FROM app_settings WHERE key = 'ml_sweep_cache'").fetchone()
            cat_rows = conn.execute(
                "SELECT key, value_json FROM app_settings WHERE key LIKE 'store_catalog_cache_%'"
            ).fetchall()
        sweep_meta = None
        if sweep_row:
            try:
                sc = json.loads(sweep_row["value_json"]) or {}
                if sc.get("fetched_at"):
                    sweep_meta = {
                        "fetched_at": sc.get("fetched_at"),
                        "provider": sc.get("provider"),
                        "queries": sc.get("queries") or [],
                        "items_count": int(sc.get("items_count") or len(sc.get("items") or [])),
                    }
            except Exception:
                sweep_meta = None

        catalog_meta_by_store: dict[int, dict[str, Any]] = {}
        for cr in cat_rows:
            try:
                sid = int(str(cr["key"]).replace("store_catalog_cache_", ""))
                cc = json.loads(cr["value_json"]) or {}
                if cc.get("fetched_at") or cc.get("blocked_until"):
                    catalog_meta_by_store[sid] = {
                        "fetched_at": cc.get("fetched_at") or "",
                        "mode": cc.get("mode") or ("catalog_url" if cc.get("catalog_url") else "global_sweep"),
                        "catalog_url": cc.get("catalog_url") or "",
                        "queries": cc.get("queries") or [],
                        "is_complete": bool(cc.get("is_complete", False)),
                        "blocked_until": cc.get("blocked_until") or "",
                        "pages": int(cc.get("pages") or 0),
                        "items_count": int(cc.get("items_count") or len(cc.get("items") or [])),
                        "in_stock_count": int(cc.get("in_stock_count") or 0),
                    }
            except Exception:
                continue

        for r in rows:
            r["enabled"] = bool(r["enabled"])
            r["official_sellers_only"] = bool(r["official_sellers_only"])
            r["supports_free_shipping"] = bool(r["supports_free_shipping"])
            cfg_obj = json.loads(r["config_json"] or "{}")
            # Enmascarar API keys sensibles al devolver la configuración al navegador
            has_serpapi = bool(str(cfg_obj.get("serpapi_key") or "").strip())
            has_apify = bool(str(cfg_obj.get("apify_token") or "").strip())
            masked_cfg = dict(cfg_obj)
            if "serpapi_key" in masked_cfg:
                masked_cfg["serpapi_key"] = ""
            if "apify_token" in masked_cfg:
                masked_cfg["apify_token"] = ""
            masked_cfg["has_serpapi_key"] = has_serpapi
            masked_cfg["has_apify_token"] = has_apify
            r["config_json"] = masked_cfg
            conn_info = get_connector(r)
            r["default_sweep_queries"] = list(conn_info.DEFAULT_SWEEP_QUERIES)
            r["default_cache_hours"] = float(conn_info.default_cache_hours)
            r["global_sweep_active"] = bool(conn_info.is_global_sweep_enabled())
            if r["slug"] == "mercadolibre_ar":
                r["ml_sweep_status"] = sweep_meta
            if int(r["id"]) in catalog_meta_by_store:
                r["catalog_status"] = catalog_meta_by_store[int(r["id"])]
        return rows

    @app.post("/api/stores", status_code=201)
    async def create_store(payload: StoreIn):
        now = utcnow_iso()
        slug = payload.slug.strip().lower().replace(" ", "_")
        base = payload.base_url.strip().rstrip("/")
        tpl = payload.search_url_template.strip()
        if not tpl:
            if payload.adapter == "tiendanube":
                tpl = f"{base}/search/?q={{query}}"
            elif payload.adapter == "woocommerce":
                tpl = f"{base}/?s={{query}}&post_type=product"
            elif payload.adapter == "shopify":
                tpl = f"{base}/search?q={{query}}"
            else:
                tpl = f"{base}/search?q={{query}}"
        try:
            with db.connect() as conn:
                cur = conn.execute(
                    """
                    INSERT INTO stores (
                        slug, name, region, currency, adapter, base_url, search_url_template,
                        trust_level, supports_free_shipping, official_sellers_only,
                        config_json, enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        slug,
                        payload.name.strip(),
                        payload.region,
                        payload.currency,
                        payload.adapter,
                        base,
                        tpl,
                        payload.trust_level,
                        int(payload.supports_free_shipping),
                        int(payload.official_sellers_only),
                        json.dumps(payload.config_json, ensure_ascii=False),
                        int(payload.enabled),
                        now,
                    ),
                )
                return {"id": cur.lastrowid, "slug": slug, "status": "created"}
        except Exception as exc:
            raise HTTPException(status_code=400, detail=f"No se pudo agregar la tienda: {exc}")

    @app.patch("/api/stores/{store_id}")
    async def patch_store(store_id: int, payload: StorePatch):
        fields: list[str] = []
        values: list[Any] = []
        data = payload.model_dump(exclude_none=True)
        for key, val in data.items():
            if key in ("enabled", "official_sellers_only", "supports_free_shipping"):
                fields.append(f"{key} = ?")
                values.append(int(bool(val)))
            elif key == "config_json":
                with db.connect() as conn:
                    cur_row = conn.execute("SELECT config_json FROM stores WHERE id = ?", (store_id,)).fetchone()
                existing_cfg = json.loads(cur_row["config_json"] or "{}") if cur_row else {}
                merged = dict(existing_cfg)
                incoming = dict(val or {})
                clear_serp = bool(incoming.pop("clear_serpapi_key", False))
                clear_apify = bool(incoming.pop("clear_apify_token", False))
                incoming.pop("has_serpapi_key", None)
                incoming.pop("has_apify_token", None)
                for k_cfg, v_cfg in incoming.items():
                    if k_cfg in ("serpapi_key", "apify_token") and not str(v_cfg or "").strip():
                        continue
                    merged[k_cfg] = v_cfg
                if clear_serp:
                    merged.pop("serpapi_key", None)
                if clear_apify:
                    merged.pop("apify_token", None)
                fields.append("config_json = ?")
                values.append(json.dumps(merged, ensure_ascii=False))
            else:
                fields.append(f"{key} = ?")
                values.append(val)
        if not fields:
            return {"status": "unchanged"}
        values.append(store_id)
        with db.connect() as conn:
            cur = conn.execute(f"UPDATE stores SET {', '.join(fields)} WHERE id = ?", values)
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Tienda no encontrada")
        return {"id": store_id, "status": "updated"}

    @app.delete("/api/stores/{store_id}")
    async def delete_store(store_id: int):
        with db.connect() as conn:
            cur = conn.execute("DELETE FROM stores WHERE id = ?", (store_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Tienda no encontrada")
        return {"status": "deleted"}

    @app.post("/api/stores/probe")
    async def api_probe_store(req: StoreProbeRequest):
        q = (req.query or "").strip()
        queries = (q, "gundam", "bandai") if q else ("gundam", "bandai")
        return await probe_store_url(req.url, test_queries=queries)

    @app.post("/api/stores/ml-parse-url")
    async def api_parse_ml_url(req: StoreProbeRequest):
        from pricehunter.connectors.ar_stores import MercadoLibreARConnector

        parsed = MercadoLibreARConnector.parse_ml_filter_url(req.url)
        if not parsed.get("query") and not parsed.get("serpapi_filters") and not parsed.get("serpapi_sort"):
            raise HTTPException(status_code=400, detail="No se reconocieron filtros ni búsqueda en esa URL de Mercado Libre.")
        return parsed

    @app.post("/api/stores/{store_id}/catalog/refresh")
    async def refresh_store_catalog(store_id: int):
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM stores WHERE id = ?", (store_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Tienda no encontrada")
        store = dict(row)
        landed_cfg = db.get_setting("landed_cost")
        proxy_name = str(landed_cfg.get("proxy_name") or "JPFans")
        async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
            items, err, _, pages = await scanner.get_or_refresh_store_catalog(
                client, store, proxy_name, force_refresh=True
            )
        if err and not items:
            return {"ok": False, "error": err, "items_count": 0, "in_stock_count": 0, "pages": 0, "sample": []}
        meta = scanner._load_store_catalog_cache(store_id)
        return {
            "ok": not bool(err),
            "error": err or "",
            "mode": meta.get("mode") or "global_sweep",
            "is_complete": bool(meta.get("is_complete", False)),
            "items_count": len(items),
            "in_stock_count": sum(1 for i in items if i.in_stock),
            "pages": pages,
            "sample": [i.model_dump() for i in items[:5]],
        }

    @app.post("/api/stores/{store_id}/test")
    async def test_store(
        store_id: int,
        query: str = Query(default="Gundam"),
        sweep: bool = Query(default=False),
    ):
        with db.connect() as conn:
            row = conn.execute("SELECT * FROM stores WHERE id = ?", (store_id,)).fetchone()
        if not row:
            raise HTTPException(status_code=404, detail="Tienda no encontrada")
        store = dict(row)
        landed_cfg = db.get_setting("landed_cost")
        proxy_name = str(landed_cfg.get("proxy_name") or "JPFans")
        connector = get_connector(store, proxy_name=proxy_name)
        try:
            req_timeout = 90.0 if connector.config.get("apify_token") else 35.0
            async with httpx.AsyncClient(timeout=req_timeout) as client:
                if sweep and store["adapter"] == "mercadolibre_ar":
                    items, sweep_err, _ = await scanner.get_or_refresh_ml_sweep(
                        client, store, proxy_name, force_refresh=True
                    )
                    if sweep_err:
                        return {"ok": False, "error": sweep_err, "count": 0, "sample": []}
                else:
                    items = await connector.search(client, query, max_results=5)
                    scanner._mark_store_status(store_id, "ok", "")
                    prev_cat = scanner._load_store_catalog_cache(store_id)
                    if prev_cat.get("blocked_until"):
                        prev_cat["blocked_until"] = ""
                        scanner._save_store_catalog_cache(store_id, prev_cat)
            return {
                "ok": True,
                "count": len(items),
                "sample": [i.model_dump() for i in items[:5]],
            }
        except Exception as exc:
            return {"ok": False, "error": str(exc), "count": 0, "sample": []}

    # --- Notification Channels ---
    CHANNEL_SECRET_KEYS = ("webhook_url", "bot_token", "smtp_password", "token", "secret_value")

    @app.get("/api/channels")
    async def list_channels():
        with db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM notification_channels ORDER BY id ASC").fetchall()]
        for r in rows:
            r["enabled"] = bool(r["enabled"])
            raw_cfg = json.loads(r["config_json"] or "{}")
            masked_cfg = dict(raw_cfg)
            for sk in CHANNEL_SECRET_KEYS:
                has_val = bool(str(raw_cfg.get(sk) or "").strip())
                if sk in masked_cfg:
                    masked_cfg[sk] = ""
                if has_val:
                    masked_cfg[f"has_{sk}"] = True
            r["config_json"] = masked_cfg
            atypes = raw_cfg.get("alert_types")
            r["alert_types"] = list(atypes) if isinstance(atypes, list) else list(ALL_ALERT_TYPES)
        return rows

    @app.post("/api/channels", status_code=201)
    async def create_channel(payload: ChannelIn):
        cfg_data = dict(payload.config_json or {})
        if isinstance(cfg_data.get("alert_types"), list):
            cfg_data["alert_types"] = [t for t in cfg_data["alert_types"] if t in ALL_ALERT_TYPES]
        with db.connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO notification_channels (name, channel_type, enabled, min_severity, config_json, created_at)
                VALUES (?, ?, ?, ?, ?, ?)
                """,
                (
                    payload.name.strip(),
                    payload.channel_type,
                    int(payload.enabled),
                    payload.min_severity,
                    json.dumps(cfg_data, ensure_ascii=False),
                    utcnow_iso(),
                ),
            )
            return {"id": cur.lastrowid, "status": "created"}

    @app.patch("/api/channels/{channel_id}")
    async def update_channel(
        channel_id: int,
        enabled: bool | None = Query(default=None),
        payload: ChannelPatch | None = Body(default=None),
    ):
        with db.connect() as conn:
            cur_row = conn.execute("SELECT * FROM notification_channels WHERE id = ?", (channel_id,)).fetchone()
            if not cur_row:
                raise HTTPException(status_code=404, detail="Canal no encontrado")
            existing = dict(cur_row)

        fields: list[str] = []
        values: list[Any] = []

        eff_enabled = enabled if enabled is not None else (payload.enabled if payload else None)
        if eff_enabled is not None:
            fields.append("enabled = ?")
            values.append(int(bool(eff_enabled)))

        if payload is not None:
            if payload.name is not None:
                fields.append("name = ?")
                values.append(payload.name.strip())
            if payload.min_severity is not None:
                fields.append("min_severity = ?")
                values.append(payload.min_severity)
            if payload.config_json is not None:
                existing_cfg = json.loads(existing["config_json"] or "{}")
                merged = dict(existing_cfg)
                for k_cfg, v_cfg in dict(payload.config_json).items():
                    if k_cfg.startswith("has_"):
                        continue
                    if k_cfg in CHANNEL_SECRET_KEYS and not str(v_cfg or "").strip():
                        continue
                    if k_cfg == "alert_types" and isinstance(v_cfg, list):
                        merged["alert_types"] = [t for t in v_cfg if t in ALL_ALERT_TYPES]
                    else:
                        merged[k_cfg] = v_cfg
                fields.append("config_json = ?")
                values.append(json.dumps(merged, ensure_ascii=False))

        if not fields:
            return {"id": channel_id, "status": "unchanged"}

        values.append(channel_id)
        with db.connect() as conn:
            conn.execute(f"UPDATE notification_channels SET {', '.join(fields)} WHERE id = ?", values)
        return {"id": channel_id, "status": "updated"}

    @app.delete("/api/channels/{channel_id}")
    async def delete_channel(channel_id: int):
        with db.connect() as conn:
            cur = conn.execute("DELETE FROM notification_channels WHERE id = ?", (channel_id,))
            if cur.rowcount == 0:
                raise HTTPException(status_code=404, detail="Canal no encontrado")
        return {"status": "deleted"}

    @app.post("/api/channels/{channel_id}/test")
    async def test_channel(channel_id: int):
        dispatcher = NotificationDispatcher(db)
        ok, msg = await dispatcher.send_test(channel_id)
        return {"ok": ok, "message": msg}

    # --- Scan, Alerts, Runs, FX, Simulator, Settings ---
    @app.post("/api/scan")
    async def trigger_scan(
        background_tasks: BackgroundTasks,
        kit_id: int | None = None,
        store_id: int | None = None,
        sync: bool = False,
        force_refresh: bool = False,
    ):
        if scanner.is_scanning:
            return {"status": "already_running"}
        if sync:
            return await scanner.run_scan(
                trigger="manual", kit_id=kit_id, store_id=store_id, force_refresh=force_refresh
            )
        background_tasks.add_task(
            scanner.run_scan, trigger="manual", kit_id=kit_id, store_id=store_id, force_refresh=force_refresh
        )
        return {"status": "started"}

    @app.get("/api/alerts")
    async def list_alerts(limit: int = Query(default=50, le=200)):
        with db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT a.*, k.name AS kit_name, l.url AS listing_url, l.proxy_url,
                           s.name AS store_name, l.seller_name, l.seller_type
                    FROM alerts a
                    JOIN kits k ON k.id = a.kit_id
                    JOIN listings l ON l.id = a.listing_id
                    JOIN stores s ON s.id = l.store_id
                    ORDER BY a.id DESC LIMIT ?
                    """,
                    (limit,),
                ).fetchall()
            ]
        for r in rows:
            r["dispatched_channels"] = json.loads(r["dispatched_channels"] or "[]")
        return rows

    @app.delete("/api/alerts")
    async def clear_alerts():
        with db.connect() as conn:
            conn.execute("DELETE FROM alerts")
        return {"status": "cleared"}

    @app.get("/api/runs")
    async def list_runs(limit: int = Query(default=20, le=100)):
        with db.connect() as conn:
            rows = [dict(r) for r in conn.execute("SELECT * FROM scrape_runs ORDER BY id DESC LIMIT ?", (limit,)).fetchall()]
        for r in rows:
            r["errors"] = json.loads(r["errors_json"] or "[]")
        return rows

    @app.post("/api/fx/refresh")
    async def refresh_fx():
        fx = await fetch_and_store_fx(db)
        recalculated = _recalculate_active_listings(fx, db.get_setting("landed_cost"))
        return {**fx, "recalculated_listings": recalculated}

    @app.get("/api/backup/db")
    async def download_db_backup():
        """Genera un respaldo consistente en caliente de la base SQLite (WAL-safe)."""
        fd, tmp_path = tempfile.mkstemp(prefix="pricehunter-backup-", suffix=".db")
        os.close(fd)
        src = None
        dst = None
        try:
            src = sqlite3.connect(str(db.db_path), timeout=20.0)
            dst = sqlite3.connect(tmp_path)
            src.backup(dst)
        except Exception as exc:
            raise HTTPException(status_code=500, detail=f"No se pudo generar el backup: {exc}")
        finally:
            if dst is not None:
                dst.close()
            if src is not None:
                src.close()

        try:
            data = Path(tmp_path).read_bytes()
        finally:
            try:
                os.unlink(tmp_path)
            except OSError:
                pass

        filename = f"pricehunter-backup-{date.today().isoformat()}.db"
        return Response(
            content=data,
            media_type="application/x-sqlite3",
            headers={"Content-Disposition": f'attachment; filename="{filename}"'},
        )

    @app.post("/api/msrp/lookup")
    async def api_msrp_lookup(req: MsrpLookupRequest):
        from pricehunter.services.market_index import canonicalize_title

        res = await lookup_official_msrp(req.query)
        if not res:
            return {"found": False, "message": "No se encontró MSRP oficial para esa consulta."}
        ck, _, _, _ = canonicalize_title(res.get("title") or req.query)
        scanner.catalog.enrich_entry(
            canonical_key=ck,
            jan_code=str(res.get("jan_code") or ""),
            msrp_jpy=int(res.get("msrp_jpy") or 0),
        )
        return {"found": True, **res}

    @app.post("/api/ai/optimize-query")
    async def api_optimize_query(req: MsrpLookupRequest):
        from pricehunter.services.market_index import canonicalize_title

        clf = AIClassifier(db, env_api_key=cfg.env_gemini_api_key)
        plan, source = await clf.optimize_search_queries_async(req.query)
        msrp = await lookup_official_msrp(plan.query_en)
        if msrp:
            if not plan.jan_code and msrp.get("jan_code"):
                plan.jan_code = str(msrp["jan_code"])
            ck, _, _, _ = canonicalize_title(plan.official_name or plan.query_en, grade_hint=plan.grade)
            scanner.catalog.enrich_entry(
                canonical_key=ck,
                jan_code=str(msrp.get("jan_code") or plan.jan_code or ""),
                msrp_jpy=int(msrp.get("msrp_jpy") or 0),
            )
        return {
            "plan": plan.model_dump(),
            "source": source,
            "official_msrp": msrp,
            "tokens_used": clf.tokens_used_in_run,
        }

    @app.get("/api/catalog/status")
    async def api_catalog_status():
        return scanner.catalog.get_status()

    @app.get("/api/catalog/search")
    async def api_catalog_search(q: str = Query(default=""), limit: int = Query(default=12, ge=1, le=30)):
        return {"items": scanner.catalog.search(q, limit=limit)}

    @app.post("/api/catalog/sync")
    async def api_catalog_sync():
        res = await scanner.catalog.sync_from_remote()
        recan = scanner.market_index.recanonicalize_all()
        return {**res, "recanonicalized": recan, "status": scanner.catalog.get_status()}

    @app.post("/api/discover")
    async def api_discover(req: DiscoverRequest):
        return await scanner.discover_query(
            req.query,
            box_tier=req.box_tier,
            punctual_fallback=req.punctual_fallback,
        )

    @app.get("/api/market")
    async def api_market_list(
        q: str = Query(default=""),
        region: str = Query(default=""),
        grade: str = Query(default=""),
        only_in_stock: bool = Query(default=True),
        only_drops: bool = Query(default=False),
        limit: int = Query(default=120, ge=1, le=300),
    ):
        return scanner.market_index.list_grouped(
            q=q,
            region=region,
            grade=grade,
            only_in_stock=only_in_stock,
            only_drops=only_drops,
            limit=limit,
        )

    @app.get("/api/market/history")
    async def api_market_history(key: str = Query(..., min_length=1)):
        return scanner.market_index.get_canonical_history(key)

    @app.post("/api/market/backfill")
    async def api_market_backfill():
        if scanner.catalog.count() == 0:
            try:
                await scanner.catalog.sync_from_remote()
            except Exception as exc:
                logger.debug("No se pudo sincronizar catálogo maestro durante backfill: %s", exc)
        res = scanner.market_index.backfill_from_caches()
        clf = AIClassifier(db, env_api_key=cfg.env_gemini_api_key)
        tr = await clf.translate_japanese_market_offers_async(max_batches=12, batch_size=35)
        if tr.get("translated") or tr.get("invalidated"):
            scanner.market_index.recanonicalize_all()
        res.update(tr)
        return res

    @app.post("/api/landed/simulate")
    async def simulate_landed(req: SimulateRequest):
        fx = db.get_latest_fx()
        landed_cfg = db.get_setting("landed_cost")
        if req.shipping_mode:
            landed_cfg["shipping_mode"] = req.shipping_mode
        price_val = req.price_original if req.price_original is not None else (req.price_jpy or 0.0)
        if price_val <= 0:
            raise HTTPException(status_code=400, detail="Ingresá un precio mayor a 0")
        # Si el usuario cargó un envío exacto (USD o JPY), sobreescribir el tier en memoria para esta simulación
        if req.custom_shipping_amount is not None and req.custom_shipping_amount >= 0:
            jpy_per_usd = float(fx.get("jpy_per_usd") or 152.0)
            ship_usd = (
                req.custom_shipping_amount / jpy_per_usd
                if req.custom_shipping_currency.upper() == "JPY"
                else req.custom_shipping_amount
            )
            tier_key = (
                "intl_shipping_usd_individual"
                if landed_cfg.get("shipping_mode") == "individual"
                else "intl_shipping_usd_consolidated"
            )
            landed_cfg[tier_key] = dict(landed_cfg.get(tier_key) or {})
            landed_cfg[tier_key][req.box_tier] = round(ship_usd, 2)

        bd = calculate_landed_cost(
            price_original=price_val,
            currency=req.currency.upper(),
            region="JP",
            box_tier=req.box_tier,
            fx=fx,
            landed_cfg=landed_cfg,
            store_adapter=req.store_adapter,
            supports_free_shipping=req.supports_free_shipping,
        ).to_dict()
        alert_rules = db.get_setting("alert_rules")
        local_margin_pct = float(alert_rules.get("local_beats_import_margin_pct") or 10.0)
        bd["local_margin_pct"] = local_margin_pct
        if req.local_ar_price and req.local_ar_price > 0:
            diff = req.local_ar_price - bd["price_ars_landed"]
            bd["local_ar_price"] = req.local_ar_price
            bd["diff_vs_local_ars"] = round(diff, 2)
            bd["recommendation"] = (
                "Conviene comprar LOCAL en Argentina"
                if req.local_ar_price <= bd["price_ars_landed"] * (1.0 + local_margin_pct / 100.0)
                else "Conviene IMPORTAR desde Japón"
            )
        return bd

    @app.get("/api/settings")
    async def get_settings():
        all_s = db.get_all_settings()
        # No exponer la API key en texto plano al navegador; indicar si está configurada
        ai_s = dict(all_s["ai"])
        has_key = bool(ai_s.get("api_key") or cfg.env_gemini_api_key)
        ai_s["has_api_key"] = has_key
        ai_s["api_key"] = ""
        all_s["ai"] = ai_s
        return all_s

    @app.put("/api/settings/{key}")
    async def put_setting(key: str, payload: dict[str, Any]):
        if key not in ("schedule", "landed_cost", "ai", "alert_rules"):
            raise HTTPException(status_code=400, detail="Clave de configuración no válida")
        if key == "ai" and payload.get("api_key") == "":
            # Conservar API key previa si el usuario no la reescribió
            prev = db.get_setting("ai")
            payload = dict(payload)
            payload["api_key"] = prev.get("api_key", "")
        updated = db.set_setting(key, payload)
        if key == "schedule":
            scanner.reload_schedule()
        if key == "landed_cost":
            # Recalcular inmediatamente price_ars_base y price_ars_landed en listados existentes
            _recalculate_active_listings(db.get_latest_fx(), updated)
        if key == "ai":
            updated = dict(updated)
            updated["has_api_key"] = bool(updated.get("api_key") or cfg.env_gemini_api_key)
            updated["api_key"] = ""
        return updated

    return app
