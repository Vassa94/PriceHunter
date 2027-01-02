"""Capa SQLite (WAL) para PriceHunter con helpers de lectura/escritura seguros."""

from __future__ import annotations

import json
import sqlite3
from contextlib import contextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterator

DEFAULT_SETTINGS: dict[str, Any] = {
    "schedule": {
        "enabled": True,
        "hours": ["08:00", "14:00", "20:00"],
        "timezone": "America/Argentina/Buenos_Aires",
    },
    "landed_cost": {
        "fx_mode": "mep",  # mep | card | official
        "payment_spread_pct": 5.0,  # Recargo real pago USD/proxy (ej. Brubank MEP + top-up JPFans ~4-5%)
        "proxy_name": "JPFans",
        "proxy_fee_jpy": 300,
        "jp_domestic_shipping_jpy": 500,
        "shipping_mode": "consolidated",  # consolidated | individual
        "intl_shipping_usd_consolidated": {
            "small": 18.0,
            "medium": 25.0,
            "large": 36.0,
            "xl": 52.0,
        },
        "intl_shipping_usd_individual": {
            "small": 38.0,
            "medium": 48.0,
            "large": 65.0,
            "xl": 90.0,
        },
        "customs_regime": "puerta_a_puerta",  # puerta_a_puerta | courier_privado | custom
        "customs_tax_pct": 50.0,
        "customs_exempt_usd": 50.0,
        "customs_handling_ars": 9500.0,
        "consolidated_kits_per_parcel": 2,
        "annual_quota_exhausted": False,
        "mandarake_small_order_fee_jpy": 500.0,
        "use_official_fx_for_customs": True,
        "safety_buffer_pct": 5.0,
        "round_up_ars_step": 1000,
        "ar_local_shipping_ars": 0.0,
        "manual_fx_override": False,
        "manual_jpy_per_usd": 152.0,
        "manual_ars_per_usd": 1875.0,
    },
    "ai": {
        "enabled": True,
        "provider": "google_ai_studio",
        "api_key": "",
        "model": "gemini-3.5-flash-lite",
        "batch_size": 25,
        "daily_call_limit": 200,
        "only_ambiguous_to_ai": True,
        "calls_today": 0,
        "tokens_today": 0,
        "calls_today_date": "",
    },
    "alert_rules": {
        "local_beats_import_margin_pct": 10.0,
        "ar_arbitrage_discount_pct": 20.0,
        "msrp_max_ratio": 0.72,
        "jp_arbitrage_discount_pct": 22.0,
        "deal_vs_ar_discount_pct": 22.0,
        "cooldown_hours": 24,
        "min_drop_retrigger_pct": 5.0,
        "only_unbuilt": True,
        "only_authentic": True,
    },
}

SCHEMA_SQL = """
PRAGMA journal_mode = WAL;
PRAGMA foreign_keys = ON;

CREATE TABLE IF NOT EXISTS kits (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL UNIQUE,
    grade TEXT NOT NULL DEFAULT 'RG',
    scale TEXT NOT NULL DEFAULT '1/144',
    mold_year INTEGER,
    msrp_jpy INTEGER NOT NULL DEFAULT 3000,
    box_tier TEXT NOT NULL DEFAULT 'medium',
    queries_jp TEXT NOT NULL DEFAULT '[]',
    queries_en TEXT NOT NULL DEFAULT '[]',
    queries_ar TEXT NOT NULL DEFAULT '[]',
    required_keywords TEXT NOT NULL DEFAULT '[]',
    excluded_keywords TEXT NOT NULL DEFAULT '[]',
    jan_code TEXT NOT NULL DEFAULT '',
    target_ars_local REAL,
    notes TEXT NOT NULL DEFAULT '',
    enabled INTEGER NOT NULL DEFAULT 1,
    created_at TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS stores (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    slug TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL,
    region TEXT NOT NULL,
    currency TEXT NOT NULL,
    adapter TEXT NOT NULL,
    base_url TEXT NOT NULL,
    search_url_template TEXT NOT NULL DEFAULT '',
    trust_level TEXT NOT NULL DEFAULT 'specialized',
    supports_free_shipping INTEGER NOT NULL DEFAULT 0,
    official_sellers_only INTEGER NOT NULL DEFAULT 0,
    config_json TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    last_status TEXT NOT NULL DEFAULT 'idle',
    last_error TEXT NOT NULL DEFAULT '',
    last_checked_at TEXT,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listings (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kit_id INTEGER NOT NULL REFERENCES kits(id) ON DELETE CASCADE,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    external_id TEXT NOT NULL,
    url TEXT NOT NULL,
    proxy_url TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    seller_name TEXT NOT NULL DEFAULT '',
    seller_type TEXT NOT NULL DEFAULT 'unknown',
    condition TEXT NOT NULL DEFAULT 'unknown',
    in_stock INTEGER NOT NULL DEFAULT 1,
    image_url TEXT NOT NULL DEFAULT '',
    price_original REAL NOT NULL,
    currency TEXT NOT NULL,
    price_ars_base REAL NOT NULL,
    price_ars_landed REAL NOT NULL,
    is_valid_match INTEGER NOT NULL DEFAULT 1,
    is_authentic_bandai INTEGER NOT NULL DEFAULT 1,
    ai_confidence REAL NOT NULL DEFAULT 0.0,
    ai_reason TEXT NOT NULL DEFAULT '',
    ai_hash TEXT NOT NULL DEFAULT '',
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    is_active INTEGER NOT NULL DEFAULT 1,
    UNIQUE(kit_id, store_id, external_id)
);

CREATE INDEX IF NOT EXISTS idx_listings_kit_active ON listings(kit_id, is_active, is_valid_match);
CREATE INDEX IF NOT EXISTS idx_listings_store ON listings(store_id);

CREATE TABLE IF NOT EXISTS ai_cache (
    cache_hash TEXT PRIMARY KEY,
    kit_id INTEGER NOT NULL,
    is_match INTEGER NOT NULL,
    is_authentic_bandai INTEGER NOT NULL,
    condition TEXT NOT NULL,
    seller_type TEXT NOT NULL,
    confidence REAL NOT NULL,
    reason TEXT NOT NULL,
    model_used TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS ai_query_cache (
    query_key TEXT PRIMARY KEY,
    result_json TEXT NOT NULL,
    model_used TEXT NOT NULL,
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS listing_identities (
    listing_key TEXT PRIMARY KEY,
    store_slug TEXT NOT NULL,
    external_id TEXT NOT NULL,
    raw_title TEXT NOT NULL,
    identified_name TEXT NOT NULL DEFAULT '',
    identified_grade TEXT NOT NULL DEFAULT '',
    is_authentic_official INTEGER NOT NULL DEFAULT 1,
    condition TEXT NOT NULL DEFAULT 'unknown',
    seller_type TEXT NOT NULL DEFAULT 'unknown',
    source TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_identities_store_ext ON listing_identities(store_slug, external_id);

CREATE TABLE IF NOT EXISTS market_offers (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    external_id TEXT NOT NULL,
    canonical_key TEXT NOT NULL,
    canonical_name TEXT NOT NULL,
    grade TEXT NOT NULL DEFAULT '',
    scale TEXT NOT NULL DEFAULT '',
    title TEXT NOT NULL,
    url TEXT NOT NULL,
    proxy_url TEXT NOT NULL DEFAULT '',
    image_url TEXT NOT NULL DEFAULT '',
    seller_name TEXT NOT NULL DEFAULT '',
    price_original REAL NOT NULL,
    currency TEXT NOT NULL,
    price_ars_base REAL NOT NULL,
    prev_price_ars REAL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    is_valid INTEGER NOT NULL DEFAULT 1,
    first_seen_at TEXT NOT NULL,
    last_seen_at TEXT NOT NULL,
    last_price_change_at TEXT,
    UNIQUE(store_id, external_id)
);

CREATE INDEX IF NOT EXISTS idx_market_offers_canonical ON market_offers(canonical_key, is_valid, in_stock);
CREATE INDEX IF NOT EXISTS idx_market_offers_store ON market_offers(store_id);

CREATE TABLE IF NOT EXISTS market_price_history (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    offer_id INTEGER NOT NULL REFERENCES market_offers(id) ON DELETE CASCADE,
    canonical_key TEXT NOT NULL,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    price_original REAL NOT NULL,
    currency TEXT NOT NULL,
    price_ars_base REAL NOT NULL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    captured_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_market_hist_canonical ON market_price_history(canonical_key, captured_at);
CREATE INDEX IF NOT EXISTS idx_market_hist_offer ON market_price_history(offer_id, captured_at);

CREATE TABLE IF NOT EXISTS price_snapshots (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    kit_id INTEGER NOT NULL REFERENCES kits(id) ON DELETE CASCADE,
    store_id INTEGER NOT NULL REFERENCES stores(id) ON DELETE CASCADE,
    price_original REAL NOT NULL,
    currency TEXT NOT NULL,
    price_ars_base REAL NOT NULL,
    price_ars_landed REAL NOT NULL,
    in_stock INTEGER NOT NULL DEFAULT 1,
    captured_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_snapshots_kit_time ON price_snapshots(kit_id, captured_at);

CREATE TABLE IF NOT EXISTS fx_rates (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    jpy_per_usd REAL NOT NULL,
    ars_per_usd_official REAL NOT NULL,
    ars_per_usd_mep REAL NOT NULL,
    ars_per_usd_card REAL NOT NULL,
    ars_per_jpy_mep REAL NOT NULL,
    source TEXT NOT NULL,
    captured_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification_channels (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    name TEXT NOT NULL,
    channel_type TEXT NOT NULL,
    enabled INTEGER NOT NULL DEFAULT 1,
    min_severity TEXT NOT NULL DEFAULT 'deal',
    config_json TEXT NOT NULL DEFAULT '{}',
    last_sent_at TEXT,
    last_error TEXT NOT NULL DEFAULT '',
    created_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    kit_id INTEGER NOT NULL REFERENCES kits(id) ON DELETE CASCADE,
    listing_id INTEGER NOT NULL REFERENCES listings(id) ON DELETE CASCADE,
    alert_type TEXT NOT NULL,
    severity TEXT NOT NULL,
    title TEXT NOT NULL,
    summary TEXT NOT NULL,
    price_ars_base REAL NOT NULL,
    price_ars_landed REAL NOT NULL,
    reference_ars REAL NOT NULL DEFAULT 0,
    savings_pct REAL NOT NULL DEFAULT 0,
    dedup_key TEXT NOT NULL,
    dispatched_channels TEXT NOT NULL DEFAULT '[]',
    created_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_alerts_dedup ON alerts(dedup_key, created_at);

CREATE TABLE IF NOT EXISTS scrape_runs (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    trigger TEXT NOT NULL,
    status TEXT NOT NULL,
    kits_scanned INTEGER NOT NULL DEFAULT 0,
    stores_queried INTEGER NOT NULL DEFAULT 0,
    listings_found INTEGER NOT NULL DEFAULT 0,
    new_alerts INTEGER NOT NULL DEFAULT 0,
    ai_calls INTEGER NOT NULL DEFAULT 0,
    errors_json TEXT NOT NULL DEFAULT '[]',
    started_at TEXT NOT NULL,
    finished_at TEXT
);

CREATE TABLE IF NOT EXISTS app_settings (
    key TEXT PRIMARY KEY,
    value_json TEXT NOT NULL,
    updated_at TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS gunpla_catalog (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_id TEXT NOT NULL UNIQUE,
    part_no TEXT NOT NULL DEFAULT '',
    jan_code TEXT NOT NULL DEFAULT '',
    canonical_key TEXT NOT NULL DEFAULT '',
    name_en TEXT NOT NULL,
    name_jp TEXT NOT NULL DEFAULT '',
    grade TEXT NOT NULL DEFAULT 'OTHER',
    scale TEXT NOT NULL DEFAULT 'N/A',
    mold_year INTEGER,
    msrp_jpy INTEGER NOT NULL DEFAULT 0,
    series TEXT NOT NULL DEFAULT '',
    release_date TEXT NOT NULL DEFAULT '',
    updated_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_catalog_part_no ON gunpla_catalog(part_no);
CREATE INDEX IF NOT EXISTS idx_catalog_jan ON gunpla_catalog(jan_code);
CREATE INDEX IF NOT EXISTS idx_catalog_canonical ON gunpla_catalog(canonical_key);
CREATE INDEX IF NOT EXISTS idx_catalog_name_jp ON gunpla_catalog(name_jp);
"""


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


class Database:
    """Wrapper liviano sobre SQLite con inicialización, settings y helpers JSON."""

    def __init__(self, db_path: Path | str) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.init_schema()

    @contextmanager
    def connect(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=30.0, check_same_thread=False)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA foreign_keys = ON;")
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    def init_schema(self) -> None:
        with self.connect() as conn:
            conn.executescript(SCHEMA_SQL)
            # Migración segura para bases existentes sin columna queries_ar / jan_code
            cols = {row["name"] for row in conn.execute("PRAGMA table_info(kits)").fetchall()}
            if "queries_ar" not in cols:
                conn.execute("ALTER TABLE kits ADD COLUMN queries_ar TEXT NOT NULL DEFAULT '[]'")
            if "jan_code" not in cols:
                conn.execute("ALTER TABLE kits ADD COLUMN jan_code TEXT NOT NULL DEFAULT ''")
            mo_cols = {row["name"] for row in conn.execute("PRAGMA table_info(market_offers)").fetchall()}
            if "jan_code" not in mo_cols:
                conn.execute("ALTER TABLE market_offers ADD COLUMN jan_code TEXT NOT NULL DEFAULT ''")
            now = utcnow_iso()
            for key, default_val in DEFAULT_SETTINGS.items():
                conn.execute(
                    """
                    INSERT OR IGNORE INTO app_settings (key, value_json, updated_at)
                    VALUES (?, ?, ?)
                    """,
                    (key, json.dumps(default_val, ensure_ascii=False), now),
                )

            # Auto-higiene idempotente en cada arranque:
            # 1) Purgar snapshots huérfanos heredados
            conn.execute("DELETE FROM price_snapshots WHERE listing_id NOT IN (SELECT id FROM listings)")
            # 2) Desbloquear identidades envenenadas por visión borrosa/inconcluyente y caché heurístico obsoleto
            conn.execute(
                "DELETE FROM listing_identities WHERE is_authentic_official = 0 AND condition = 'unknown' AND source LIKE '%:vision'"
            )
            conn.execute(
                """
                DELETE FROM ai_cache
                WHERE model_used = 'heuristic'
                   OR lower(reason) LIKE '%no existe%'
                   OR lower(reason) LIKE '%no tiene lanzamiento%'
                   OR lower(reason) LIKE '%no fue lanzado%'
                   OR lower(reason) LIKE '%does not exist%'
                   OR lower(reason) LIKE '%not released%'
                   OR (is_authentic_bandai = 0 AND (lower(reason) LIKE '%borros%' OR lower(reason) LIKE '%sin caja visible%'))
                """
            )
            # 3) Desactivar bundles múltiples viejos ((x2), 2個セット) y sets de efectos/figuras HCM Pro que se hayan colado en kits estándar
            conn.execute(
                """
                UPDATE listings
                SET is_valid_match = 0, ai_reason = 'Pack múltiple / lote — no es unidad individual'
                WHERE is_valid_match = 1 AND (lower(title) LIKE '%(x2)%' OR title LIKE '%2個セット%')
                """
            )
            conn.execute(
                """
                UPDATE listings
                SET is_valid_match = 0, ai_reason = 'Variante/set de efectos o figura no-plamo — no es kit estándar'
                WHERE is_valid_match = 1
                  AND (lower(title) LIKE '%effect set%' OR lower(title) LIKE '%expansion parts%' OR lower(title) LIKE '%hcm pro%')
                  AND kit_id IN (SELECT id FROM kits WHERE lower(name) NOT LIKE '%effect%' AND lower(name) NOT LIKE '%expansion%')
                """
            )
            # 4) Corregir Kinderland AR si seguía con adapter 'tiendanube' (el sitio real corre sobre Shopify)
            kinder = conn.execute("SELECT id, adapter, config_json FROM stores WHERE slug = 'kinderland_ar'").fetchone()
            if kinder and kinder["adapter"] == "tiendanube":
                try:
                    k_cfg = json.loads(kinder["config_json"] or "{}")
                except Exception:
                    k_cfg = {}
                # Quitar catalog_url vieja de búsqueda HTML para que Shopify use su API/barrido nativo
                if "search?q=" in str(k_cfg.get("catalog_url") or ""):
                    k_cfg["catalog_url"] = ""
                conn.execute(
                    "UPDATE stores SET adapter = 'shopify', search_url_template = 'https://www.kinderland.com.ar/search?q={query}', config_json = ?, last_error = '' WHERE id = ?",
                    (json.dumps(k_cfg, ensure_ascii=False), int(kinder["id"])),
                )
                conn.execute("DELETE FROM app_settings WHERE key = ?", (f"store_catalog_cache_{int(kinder['id'])}",))

    def get_setting(self, key: str) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT value_json FROM app_settings WHERE key = ?", (key,)).fetchone()
        base = json.loads(json.dumps(DEFAULT_SETTINGS.get(key, {})))
        if row:
            stored = json.loads(row["value_json"])
            if isinstance(base, dict) and isinstance(stored, dict):
                base.update(stored)
                return base
            return stored
        return base

    def set_setting(self, key: str, value: dict[str, Any]) -> dict[str, Any]:
        merged = self.get_setting(key)
        merged.update(value)
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES (?, ?, ?)
                ON CONFLICT(key) DO UPDATE SET
                    value_json = excluded.value_json,
                    updated_at = excluded.updated_at
                """,
                (key, json.dumps(merged, ensure_ascii=False), utcnow_iso()),
            )
        return merged

    def get_all_settings(self) -> dict[str, Any]:
        return {k: self.get_setting(k) for k in DEFAULT_SETTINGS}

    def get_latest_fx(self) -> dict[str, Any]:
        with self.connect() as conn:
            row = conn.execute("SELECT * FROM fx_rates ORDER BY id DESC LIMIT 1").fetchone()
        if row:
            return dict(row)
        # Fallback razonable si aún no corrió el primer fetch de FX
        return {
            "jpy_per_usd": 152.0,
            "ars_per_usd_official": 1080.0,
            "ars_per_usd_mep": 1180.0,
            "ars_per_usd_card": 1404.0,
            "ars_per_jpy_mep": round(1180.0 / 152.0, 4),
            "source": "default_seed",
            "captured_at": utcnow_iso(),
        }

    def save_fx(
        self,
        jpy_per_usd: float,
        ars_per_usd_official: float,
        ars_per_usd_mep: float,
        ars_per_usd_card: float,
        source: str,
    ) -> dict[str, Any]:
        ars_per_jpy_mep = round(ars_per_usd_mep / jpy_per_usd, 6)
        now = utcnow_iso()
        with self.connect() as conn:
            conn.execute(
                """
                INSERT INTO fx_rates (
                    jpy_per_usd, ars_per_usd_official, ars_per_usd_mep,
                    ars_per_usd_card, ars_per_jpy_mep, source, captured_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    jpy_per_usd,
                    ars_per_usd_official,
                    ars_per_usd_mep,
                    ars_per_usd_card,
                    ars_per_jpy_mep,
                    source,
                    now,
                ),
            )
        return self.get_latest_fx()
