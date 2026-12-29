"""Motor de reglas de arbitraje y alertas con deduplicación y cooldown."""

from __future__ import annotations

import json
import statistics
from datetime import datetime, timedelta, timezone
from typing import Any

from pricehunter.db.database import Database, utcnow_iso


def _fmt_ars(val: float) -> str:
    return f"${val:,.0f}".replace(",", ".") + " ARS"


def _fmt_jpy(val: float) -> str:
    return f"¥{val:,.0f}".replace(",", ".")


def _seller_label(store_name: str, seller_name: str) -> str:
    store = (store_name or "").strip()
    seller = (seller_name or "").strip()
    if not seller or seller.lower() == store.lower() or seller.lower() in store.lower():
        return store
    return f"{store} ({seller})"


class AlertEngine:
    """Evalúa los listados activos de cada kit y genera alertas no duplicadas."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def evaluate_kit(self, kit_id: int, *, scan_started_at: str | None = None) -> list[dict[str, Any]]:
        rules = self.db.get_setting("alert_rules")
        with self.db.connect() as conn:
            kit = conn.execute("SELECT * FROM kits WHERE id = ?", (kit_id,)).fetchone()
            if not kit:
                return []
            kit_d = dict(kit)
            rows = conn.execute(
                """
                SELECT l.*, s.slug AS store_slug, s.name AS store_name,
                       s.region AS store_region, s.trust_level AS store_trust
                FROM listings l
                JOIN stores s ON s.id = l.store_id
                WHERE l.kit_id = ? AND l.is_active = 1 AND l.in_stock = 1 AND l.is_valid_match = 1
                  AND s.enabled = 1
                ORDER BY l.price_ars_landed ASC
                """,
                (kit_id,),
            ).fetchall()

        valid_listings = []
        for r in rows:
            item = dict(r)
            if rules.get("only_authentic", True) and not item["is_authentic_bandai"]:
                continue
            if rules.get("only_unbuilt", True) and item["condition"] in ("built", "junk_parts", "accessory_only"):
                continue
            valid_listings.append(item)

        if not valid_listings:
            return []

        jp_items = [x for x in valid_listings if x["store_region"] == "JP"]
        ar_items = [x for x in valid_listings if x["store_region"] == "AR"]

        ar_median = statistics.median([x["price_ars_base"] for x in ar_items]) if ar_items else 0.0
        best_jp_landed = min([x["price_ars_landed"] for x in jp_items]) if jp_items else 0.0

        created_alerts: list[dict[str, Any]] = []

        # --- Regla 1: Liquidación vs MSRP oficial Bandai (JP) — solo mejor precio (o empate) ---
        msrp_jpy = int(kit_d.get("msrp_jpy") or 0)
        msrp_max_ratio = float(rules.get("msrp_max_ratio") or 0.72)
        if msrp_jpy > 0:
            msrp_candidates = [
                item for item in jp_items
                if item["currency"] == "JPY" and item["price_original"] <= msrp_jpy * msrp_max_ratio
            ]
            if msrp_candidates:
                msrp_candidates.sort(key=lambda x: x["price_ars_landed"])
                best_price = msrp_candidates[0]["price_ars_landed"]
                seen_stores: set[int] = set()
                for item in [x for x in msrp_candidates if x["price_ars_landed"] <= best_price * 1.005]:
                    st_id = int(item["store_id"])
                    if st_id in seen_stores:
                        continue
                    seen_stores.add(st_id)
                    disc_pct = round((1.0 - item["price_original"] / msrp_jpy) * 100.0, 1)
                    ref_ars = item["price_ars_base"] * (msrp_jpy / item["price_original"])
                    summary = (
                        f"{_seller_label(item['store_name'], item['seller_name'])} a {_fmt_jpy(item['price_original'])} "
                        f"({disc_pct:.0f}% debajo del MSRP oficial de {_fmt_jpy(msrp_jpy)}). "
                        f"Base: {_fmt_ars(item['price_ars_base'])} · Landed: {_fmt_ars(item['price_ars_landed'])}"
                    )
                    if ar_median > 0:
                        summary += f" · Mediana AR: {_fmt_ars(ar_median)}"
                    alert = self._maybe_create_alert(
                        kit=kit_d,
                        item=item,
                        alert_type="msrp_drop",
                        severity="hot" if disc_pct >= 35.0 else "deal",
                        title=f"🔥 Liquidación -{disc_pct:.0f}% MSRP: {kit_d['name']}",
                        summary=summary,
                        reference_ars=ref_ars,
                        savings_pct=disc_pct,
                        rules=rules,
                        dedup_key_override=f"msrp_drop:{kit_d['id']}:{st_id}",
                    )
                    if alert:
                        created_alerts.append(alert)

        # --- Regla 2: Arbitraje entre plataformas JP — solo mejor precio (o empate) ---
        jp_arb_pct = float(rules.get("jp_arbitrage_discount_pct") or 22.0)
        if len(jp_items) >= 2:
            arb_candidates: list[tuple[dict[str, Any], float, float]] = []
            for item in jp_items:
                other_jp = [x["price_original"] for x in jp_items if x["store_id"] != item["store_id"] and x["currency"] == "JPY"]
                if not other_jp or item["currency"] != "JPY":
                    continue
                other_med = statistics.median(other_jp)
                if other_med <= 0:
                    continue
                disc_pct = round((1.0 - item["price_original"] / other_med) * 100.0, 1)
                if disc_pct >= jp_arb_pct:
                    arb_candidates.append((item, other_med, disc_pct))
            if arb_candidates:
                arb_candidates.sort(key=lambda t: t[0]["price_ars_landed"])
                best_price = arb_candidates[0][0]["price_ars_landed"]
                seen_arb_stores: set[int] = set()
                for item, other_med, disc_pct in [t for t in arb_candidates if t[0]["price_ars_landed"] <= best_price * 1.005]:
                    st_id = int(item["store_id"])
                    if st_id in seen_arb_stores:
                        continue
                    seen_arb_stores.add(st_id)
                    ref_ars = item["price_ars_base"] * (other_med / item["price_original"])
                    summary = (
                        f"Arbitraje JP en {_seller_label(item['store_name'], item['seller_name'])}: "
                        f"{_fmt_jpy(item['price_original'])} vs mediana de otras plataformas JP ({_fmt_jpy(other_med)}, -{disc_pct:.0f}%). "
                        f"Base: {_fmt_ars(item['price_ars_base'])} · Landed: {_fmt_ars(item['price_ars_landed'])}"
                    )
                    alert = self._maybe_create_alert(
                        kit=kit_d,
                        item=item,
                        alert_type="jp_arbitrage",
                        severity="hot" if disc_pct >= 32.0 else "deal",
                        title=f"⚡ Arbitraje JP (-{disc_pct:.0f}%): {kit_d['name']}",
                        summary=summary,
                        reference_ars=ref_ars,
                        savings_pct=disc_pct,
                        rules=rules,
                        dedup_key_override=f"jp_arbitrage:{kit_d['id']}:{st_id}",
                    )
                    if alert:
                        created_alerts.append(alert)

        # --- Regla 3: Conviene comprar LOCAL en Argentina vs importar — solo 1 alerta por kit (mencionando empates) ---
        local_margin = float(rules.get("local_beats_import_margin_pct") or 10.0)
        if ar_items and best_jp_landed > 0:
            threshold = best_jp_landed * (1.0 + local_margin / 100.0)
            local_candidates = [item for item in ar_items if item["price_ars_landed"] <= threshold]
            if local_candidates:
                local_candidates.sort(key=lambda x: x["price_ars_landed"])
                best_local_price = local_candidates[0]["price_ars_landed"]
                tied = [x for x in local_candidates if x["price_ars_landed"] <= best_local_price * 1.005]
                item = tied[0]
                ar_eff = item["price_ars_landed"]
                savings_pct = round((1.0 - ar_eff / best_jp_landed) * 100.0, 1)
                ship_note = (
                    f" (incl. envío local {_fmt_ars(ar_eff - item['price_ars_base'])})"
                    if ar_eff > item["price_ars_base"] + 1
                    else ""
                )
                extra_stores = list(dict.fromkeys(x["store_name"] for x in tied[1:] if x["store_name"] != item["store_name"]))
                tie_note = f" (también al mismo precio en {', '.join(extra_stores[:2])})" if extra_stores else ""
                summary = (
                    f"¡Conviene local! {item['store_name']} lo tiene a {_fmt_ars(ar_eff)}{ship_note}{tie_note} "
                    f"frente al mejor importado puesto en AR ({_fmt_ars(best_jp_landed)}). "
                    f"Sin espera de aduana ni riesgo de envío internacional."
                )
                alert = self._maybe_create_alert(
                    kit=kit_d,
                    item=item,
                    alert_type="local_beats_import",
                    severity="hot" if ar_eff <= best_jp_landed else "deal",
                    title=f"🇦🇷 Conviene Local: {kit_d['name']} ({_fmt_ars(ar_eff)})",
                    summary=summary,
                    reference_ars=best_jp_landed,
                    savings_pct=savings_pct,
                    rules=rules,
                    dedup_key_override=f"local_beats_import:{kit_d['id']}",
                )
                if alert:
                    created_alerts.append(alert)

        # --- Regla 4: Gran brecha JP Landed vs Mercado Argentino ---
        deal_ar_pct = float(rules.get("deal_vs_ar_discount_pct") or 35.0)
        if jp_items and ar_median > 0:
            best_jp = jp_items[0]
            savings_pct = round((1.0 - best_jp["price_ars_landed"] / ar_median) * 100.0, 1)
            if savings_pct >= deal_ar_pct:
                shop_tag = " [Tienda Oficial]" if best_jp["seller_type"] == "official_shop" else ""
                summary = (
                    f"{_seller_label(best_jp['store_name'], best_jp['seller_name'])}{shop_tag} a {_fmt_jpy(best_jp['price_original'])} "
                    f"(Base {_fmt_ars(best_jp['price_ars_base'])} · Landed {_fmt_ars(best_jp['price_ars_landed'])}) "
                    f"vs mediana Argentina {_fmt_ars(ar_median)} (-{savings_pct:.0f}%)."
                )
                alert = self._maybe_create_alert(
                    kit=kit_d,
                    item=best_jp,
                    alert_type="deal_vs_ar",
                    severity="hot" if savings_pct >= 50.0 else "deal",
                    title=f"💎 Oportunidad JP -{savings_pct:.0f}% vs AR: {kit_d['name']}",
                    summary=summary,
                    reference_ars=ar_median,
                    savings_pct=savings_pct,
                    rules=rules,
                )
                if alert:
                    created_alerts.append(alert)

        # --- Regla AR-1: Mínimo histórico LOCAL en Argentina (foco principal) ---
        min_drop_pct = float(rules.get("min_drop_retrigger_pct") or 5.0)
        if ar_items:
            best_ar = min(ar_items, key=lambda x: x["price_ars_base"])
            prev_ar_min = self._get_previous_all_time_low(kit_id, region="AR", before_iso=scan_started_at)
            if prev_ar_min is not None and best_ar["price_ars_base"] < prev_ar_min * (1.0 - min_drop_pct / 100.0):
                drop_pct = round((1.0 - best_ar["price_ars_base"] / prev_ar_min) * 100.0, 1)
                seller_txt = _seller_label(best_ar["store_name"], best_ar["seller_name"])
                summary = (
                    f"Nuevo mínimo histórico en Argentina ({seller_txt}): "
                    f"{_fmt_ars(best_ar['price_ars_base'])} vs récord local anterior {_fmt_ars(prev_ar_min)} (-{drop_pct:.1f}%)."
                )
                if best_jp_landed > 0:
                    summary += f" · Mejor importado JP: {_fmt_ars(best_jp_landed)}."
                alert = self._maybe_create_alert(
                    kit=kit_d,
                    item=best_ar,
                    alert_type="local_all_time_low",
                    severity="hot",
                    title=f"🇦🇷📉 Mínimo histórico AR (-{drop_pct:.0f}%): {kit_d['name']}",
                    summary=summary,
                    reference_ars=prev_ar_min,
                    savings_pct=drop_pct,
                    rules=rules,
                    dedup_key_override=f"local_all_time_low:{kit_d['id']}",
                )
                if alert:
                    created_alerts.append(alert)

        # --- Regla AR-2: Oferta / Arbitraje entre tiendas de Argentina (o precio objetivo local) ---
        ar_arb_pct = float(rules.get("ar_arbitrage_discount_pct") or 20.0)
        target_local = float(kit_d.get("target_ars_local") or 0.0)
        if ar_items:
            ar_candidates: list[tuple[dict[str, Any], float, float, str]] = []
            for item in ar_items:
                other_ar = [x["price_ars_base"] for x in ar_items if x["store_id"] != item["store_id"]]
                if other_ar:
                    other_med = statistics.median(other_ar)
                    if other_med > 0:
                        disc_pct = round((1.0 - item["price_ars_base"] / other_med) * 100.0, 1)
                        if disc_pct >= ar_arb_pct:
                            ar_candidates.append((item, other_med, disc_pct, "arbitraje"))
                            continue
                if target_local > 0 and item["price_ars_base"] <= target_local:
                    disc_pct = round((1.0 - item["price_ars_base"] / target_local) * 100.0, 1)
                    ar_candidates.append((item, target_local, max(0.0, disc_pct), "objetivo"))
            if ar_candidates:
                ar_candidates.sort(key=lambda t: t[0]["price_ars_base"])
                best_local = ar_candidates[0][0]["price_ars_base"]
                for item, ref_ars, disc_pct, mode in [t for t in ar_candidates if t[0]["price_ars_base"] <= best_local * 1.005]:
                    seller_txt = _seller_label(item["store_name"], item["seller_name"])
                    if mode == "arbitraje":
                        title = f"🏷️ Oferta AR (-{disc_pct:.0f}%): {kit_d['name']} ({_fmt_ars(item['price_ars_base'])})"
                        summary = (
                            f"Precio destacado en Argentina ({seller_txt}): {_fmt_ars(item['price_ars_base'])} "
                            f"vs mediana de otras tiendas AR ({_fmt_ars(ref_ars)}, -{disc_pct:.0f}%)."
                        )
                    else:
                        title = f"🎯 Objetivo AR alcanzado: {kit_d['name']} ({_fmt_ars(item['price_ars_base'])})"
                        summary = (
                            f"{seller_txt} lo tiene a {_fmt_ars(item['price_ars_base'])} "
                            f"(por debajo de tu objetivo local de {_fmt_ars(ref_ars)})."
                        )
                    alert = self._maybe_create_alert(
                        kit=kit_d,
                        item=item,
                        alert_type="local_arbitrage",
                        severity="hot" if disc_pct >= 30.0 or mode == "objetivo" else "deal",
                        title=title,
                        summary=summary,
                        reference_ars=ref_ars,
                        savings_pct=disc_pct,
                        rules=rules,
                    )
                    if alert:
                        created_alerts.append(alert)

        # --- Regla JP-5: Mínimo histórico en Japón (Landed) — casos excepcionales de importación ---
        if jp_items:
            best_jp = jp_items[0]
            prev_jp_min = self._get_previous_all_time_low(kit_id, region="JP", before_iso=scan_started_at)
            if prev_jp_min is not None and best_jp["price_ars_landed"] < prev_jp_min * (1.0 - min_drop_pct / 100.0):
                drop_pct = round((1.0 - best_jp["price_ars_landed"] / prev_jp_min) * 100.0, 1)
                seller_txt = _seller_label(best_jp["store_name"], best_jp["seller_name"])
                alert = self._maybe_create_alert(
                    kit=kit_d,
                    item=best_jp,
                    alert_type="all_time_low",
                    severity="hot",
                    title=f"✈️📉 Mínimo histórico JP (-{drop_pct:.0f}%): {kit_d['name']}",
                    summary=(
                        f"Nuevo récord de importación en {seller_txt}: "
                        f"Landed {_fmt_ars(best_jp['price_ars_landed'])} (Base {_fmt_ars(best_jp['price_ars_base'])}) "
                        f"vs récord JP anterior {_fmt_ars(prev_jp_min)} (-{drop_pct:.1f}%)."
                    ),
                    reference_ars=prev_jp_min,
                    savings_pct=drop_pct,
                    rules=rules,
                    dedup_key_override=f"all_time_low:{kit_d['id']}",
                )
                if alert:
                    created_alerts.append(alert)

        return created_alerts

    def _get_previous_all_time_low(
        self,
        kit_id: int,
        *,
        region: str | None = None,
        before_iso: str | None = None,
    ) -> float | None:
        price_col = "ps.price_ars_base" if region == "AR" else "ps.price_ars_landed"
        where = ["ps.kit_id = ?", "ps.in_stock = 1"]
        params: list[Any] = [kit_id]
        if region:
            where.append("s.region = ?")
            params.append(region)
        if before_iso:
            where.append("ps.captured_at < ?")
            params.append(before_iso)
        sql = f"""
            SELECT COUNT(*) AS cnt, MIN({price_col}) AS min_prev
            FROM price_snapshots ps
            JOIN stores s ON s.id = ps.store_id
            WHERE {' AND '.join(where)}
        """
        with self.db.connect() as conn:
            row = conn.execute(sql, params).fetchone()
        if not row or int(row["cnt"]) < 1 or row["min_prev"] is None:
            return None
        return float(row["min_prev"])

    def _maybe_create_alert(
        self,
        *,
        kit: dict[str, Any],
        item: dict[str, Any],
        alert_type: str,
        severity: str,
        title: str,
        summary: str,
        reference_ars: float,
        savings_pct: float,
        rules: dict[str, Any],
        dedup_key_override: str | None = None,
    ) -> dict[str, Any] | None:
        # Deduplicar por tienda (evita 3 alertas idénticas cuando Mandarake/ML tienen varias publicaciones al mismo precio)
        dedup_key = dedup_key_override or f"{alert_type}:{kit['id']}:store:{item['store_id']}"
        cooldown_h = int(rules.get("cooldown_hours") or 24)
        min_drop = float(rules.get("min_drop_retrigger_pct") or 5.0)
        cutoff = (datetime.now(timezone.utc) - timedelta(hours=cooldown_h)).replace(microsecond=0).isoformat()

        with self.db.connect() as conn:
            prev = conn.execute(
                """
                SELECT price_ars_landed, created_at FROM alerts
                WHERE dedup_key = ? AND created_at >= ?
                ORDER BY id DESC LIMIT 1
                """,
                (dedup_key, cutoff),
            ).fetchone()
            if prev:
                prev_price = float(prev["price_ars_landed"])
                if item["price_ars_landed"] > prev_price * (1.0 - min_drop / 100.0):
                    return None

            now = utcnow_iso()
            cur = conn.execute(
                """
                INSERT INTO alerts (
                    kit_id, listing_id, alert_type, severity, title, summary,
                    price_ars_base, price_ars_landed, reference_ars, savings_pct,
                    dedup_key, dispatched_channels, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, '[]', ?)
                """,
                (
                    kit["id"],
                    item["id"],
                    alert_type,
                    severity,
                    title,
                    summary,
                    item["price_ars_base"],
                    item["price_ars_landed"],
                    round(reference_ars, 2),
                    round(savings_pct, 1),
                    dedup_key,
                    now,
                ),
            )
            alert_id = cur.lastrowid

        image_url = str(item.get("image_url") or "").strip()
        if not image_url:
            with self.db.connect() as conn:
                img_row = conn.execute(
                    """
                    SELECT image_url FROM listings
                    WHERE kit_id = ? AND is_valid_match = 1 AND image_url != ''
                    ORDER BY id DESC LIMIT 1
                    """,
                    (kit["id"],),
                ).fetchone()
                if img_row:
                    image_url = str(img_row["image_url"] or "")

        return {
            "id": alert_id,
            "kit_id": kit["id"],
            "kit_name": kit["name"],
            "listing_id": item["id"],
            "store_name": item["store_name"],
            "seller_name": item["seller_name"],
            "seller_type": item["seller_type"],
            "url": item["url"],
            "proxy_url": item.get("proxy_url") or "",
            "image_url": image_url,
            "alert_type": alert_type,
            "severity": severity,
            "title": title,
            "summary": summary,
            "price_original": item["price_original"],
            "currency": item["currency"],
            "price_ars_base": item["price_ars_base"],
            "price_ars_landed": item["price_ars_landed"],
            "reference_ars": round(reference_ars, 2),
            "savings_pct": round(savings_pct, 1),
            "created_at": now,
        }
