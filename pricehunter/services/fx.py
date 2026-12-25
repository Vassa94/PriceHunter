"""Servicio de cotizaciones FX: JPY/USD (Frankfurter/ER-API) y USD/ARS (DolarApi)."""

from __future__ import annotations

import logging
from typing import Any

import httpx

from pricehunter.db.database import Database

logger = logging.getLogger(__name__)


async def fetch_and_store_fx(db: Database, client: httpx.AsyncClient | None = None) -> dict[str, Any]:
    """Actualiza las cotizaciones JPY/USD y USD/ARS (Oficial, MEP, Tarjeta) en SQLite."""
    owns_client = client is None
    http = client or httpx.AsyncClient(timeout=12.0, follow_redirects=True)
    prev = db.get_latest_fx()

    jpy_per_usd = float(prev["jpy_per_usd"])
    ars_official = float(prev["ars_per_usd_official"])
    ars_mep = float(prev["ars_per_usd_mep"])
    ars_card = float(prev["ars_per_usd_card"])
    sources: list[str] = []

    try:
        # 1. JPY por USD (Frankfurter v1 con follow_redirects; si no responde 200 o falla, cae a open.er-api.com)
        jpy_updated = False
        try:
            r_jpy = await http.get("https://api.frankfurter.dev/v1/latest?base=USD&symbols=JPY", follow_redirects=True)
            if r_jpy.status_code == 200:
                rate = float(r_jpy.json()["rates"]["JPY"])
                if rate > 50:
                    jpy_per_usd = rate
                    sources.append("frankfurter")
                    jpy_updated = True
        except Exception as exc:
            logger.warning("Fallo Frankfurter JPY/USD, intentando respaldo: %s", exc)

        if not jpy_updated:
            try:
                r_alt = await http.get("https://open.er-api.com/v6/latest/USD", follow_redirects=True)
                if r_alt.status_code == 200:
                    rate = float(r_alt.json()["rates"]["JPY"])
                    if rate > 50:
                        jpy_per_usd = rate
                        sources.append("er-api")
            except Exception as exc2:
                logger.warning("Fallo respaldo JPY/USD: %s", exc2)

        # 2. USD/ARS (Oficial, MEP/Bolsa, Tarjeta) desde DolarApi Argentina
        try:
            r_ars = await http.get("https://dolarapi.com/v1/dolares")
            if r_ars.status_code == 200:
                items = r_ars.json()
                for row in items:
                    casa = str(row.get("casa") or "").lower()
                    venta = float(row.get("venta") or 0)
                    if venta <= 100:
                        continue
                    if casa == "oficial":
                        ars_official = venta
                    elif casa == "bolsa":
                        ars_mep = venta
                    elif casa == "tarjeta":
                        ars_card = venta
                sources.append("dolarapi")
        except Exception as exc:
            logger.warning("Fallo DolarApi USD/ARS: %s", exc)

        if sources:
            return db.save_fx(
                jpy_per_usd=jpy_per_usd,
                ars_per_usd_official=ars_official,
                ars_per_usd_mep=ars_mep,
                ars_per_usd_card=ars_card,
                source="+".join(sources),
            )
        return prev
    finally:
        if owns_client:
            await http.aclose()


def get_effective_fx(fx: dict[str, Any], landed_cfg: dict[str, Any]) -> tuple[float, float, float]:
    """Devuelve (jpy_per_usd, ars_per_usd, ars_per_jpy) respetando override manual y modo FX."""
    if landed_cfg.get("manual_fx_override"):
        jpy_per_usd = max(1.0, float(landed_cfg.get("manual_jpy_per_usd") or 152.0))
        ars_per_usd = max(1.0, float(landed_cfg.get("manual_ars_per_usd") or 1180.0))
        return jpy_per_usd, ars_per_usd, ars_per_usd / jpy_per_usd

    jpy_per_usd = max(1.0, float(fx.get("jpy_per_usd") or 152.0))
    mode = str(landed_cfg.get("fx_mode") or "mep").lower()
    if mode == "card":
        ars_per_usd = float(fx.get("ars_per_usd_card") or fx.get("ars_per_usd_mep") or 1404.0)
    elif mode == "official":
        ars_per_usd = float(fx.get("ars_per_usd_official") or 1080.0)
    else:
        ars_per_usd = float(fx.get("ars_per_usd_mep") or 1180.0)
    return jpy_per_usd, ars_per_usd, ars_per_usd / jpy_per_usd
