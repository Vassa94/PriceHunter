"""Carga inicial (seed) de tiendas JP/AR y los 7 kits testigo reales del usuario."""

from __future__ import annotations

import json
from pricehunter.db.database import Database, utcnow_iso

INITIAL_STORES: list[dict] = [
    # --- Japón / Internacional ---
    {
        "slug": "hlj",
        "name": "HobbyLink Japan (HLJ · Private Warehouse)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "hlj",
        "base_url": "https://www.hlj.com",
        "search_url_template": "https://www.hlj.com/search/?Word={query}&StockLevel=In+Stock",
        "trust_level": "official",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "amazon_jp",
        "name": "Amazon Japan",
        "region": "JP",
        "currency": "JPY",
        "adapter": "amazon_jp",
        "base_url": "https://www.amazon.co.jp",
        "search_url_template": "https://www.amazon.co.jp/-/en/s?k={query}",
        "trust_level": "marketplace",
        "supports_free_shipping": 0,
        "official_sellers_only": 0,
        "enabled": 1,
    },
    {
        "slug": "solaris_jp",
        "name": "Solaris Japan (Directo · Nuevo y Usado)",
        "region": "JP",
        "currency": "USD",
        "adapter": "shopify",
        "base_url": "https://solarisjapan.com",
        "search_url_template": "https://solarisjapan.com/search?q={query}",
        "trust_level": "official",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "mandarake",
        "name": "Mandarake Japan (Directo)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "mandarake",
        "base_url": "https://order.mandarake.co.jp",
        "search_url_template": "https://order.mandarake.co.jp/order/listPage/list?soldOut=1&keyword={query}&lang=en",
        "trust_level": "official",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "mercari_jp",
        "name": "Mercari Japan (Shops oficiales y particulares)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "mercari_jp",
        "base_url": "https://jp.mercari.com",
        "search_url_template": "https://jp.mercari.com/search?keyword={query}&status=on_sale",
        "trust_level": "marketplace",
        "supports_free_shipping": 0,
        "official_sellers_only": 0,
        "config_json": {
            "official_shop_keywords": ["駿河屋", "suruga-ya", "まんだらけ", "mandarake", "ブックオフ", "bookoff", "あみあみ", "amiami", "イエローサブマリン", "ホビーオフ"]
        },
        "enabled": 1,
    },
    {
        "slug": "surugaya_jp",
        "name": "Suruga-ya Japón (suele bloquear bots)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "surugaya_jp",
        "base_url": "https://www.suruga-ya.jp",
        "search_url_template": "https://www.suruga-ya.jp/search?category=5&search_word={query}&inStock=Off",
        "trust_level": "official",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 0,
    },
    {
        "slug": "surugaya_en",
        "name": "Suruga-ya Internacional EN (suele bloquear bots)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "surugaya_en",
        "base_url": "https://www.suruga-ya.com",
        "search_url_template": "https://www.suruga-ya.com/en/products?keyword={query}&btn_search=",
        "trust_level": "official",
        "supports_free_shipping": 1,
        "official_sellers_only": 1,
        "enabled": 0,
    },
    {
        "slug": "jdirect_shopping",
        "name": "JDirectItems Shopping (ex Yahoo! Shopping JP)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "jdirect_shopping",
        "base_url": "https://shopping.yahoo.co.jp",
        "search_url_template": "https://shopping.yahoo.co.jp/search?p={query}&X=2",
        "trust_level": "marketplace",
        "supports_free_shipping": 0,
        "official_sellers_only": 0,
        "enabled": 0,
    },
    # --- Argentina (Nacional) ---
    {
        "slug": "mercadolibre_ar",
        "name": "Mercado Libre Argentina",
        "region": "AR",
        "currency": "ARS",
        "adapter": "mercadolibre_ar",
        "base_url": "https://www.mercadolibre.com.ar",
        "search_url_template": "https://listado.mercadolibre.com.ar/{query}_ITEM*CONDITION_2230284",
        "trust_level": "marketplace",
        "supports_free_shipping": 0,
        "official_sellers_only": 0,
        "enabled": 0,  # Desactivada por defecto (ML requiere OAuth/app pública); usar enlace directo ML en Radar
    },
    {
        "slug": "gunpla_ar",
        "name": "Gunpla Argentina (gunpla.com.ar)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "woocommerce",
        "base_url": "https://gunpla.com.ar",
        "search_url_template": "https://gunpla.com.ar/?s={query}&post_type=product",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "gundamstore_ar",
        "name": "Gundam Store Argentina",
        "region": "AR",
        "currency": "ARS",
        "adapter": "generic_jsonld",
        "base_url": "https://www.gundamstoreargentina.com",
        "search_url_template": "https://www.gundamstoreargentina.com/search?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "toyz_ar",
        "name": "Toyz Company (Tiendanube AR)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "tiendanube",
        "base_url": "https://www.toyz.com.ar",
        "search_url_template": "https://www.toyz.com.ar/search/?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "gemu_ar",
        "name": "Gemu (Tiendanube AR)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "tiendanube",
        "base_url": "https://www.gemu.com.ar",
        "search_url_template": "https://www.gemu.com.ar/search/?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "blinktrashh_ar",
        "name": "Blinktrashh (Tiendanube AR)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "tiendanube",
        "base_url": "https://www.blinktrashh.com.ar",
        "search_url_template": "https://www.blinktrashh.com.ar/search/?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    {
        "slug": "kinderland_ar",
        "name": "Kinderland (AR)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "shopify",
        "base_url": "https://www.kinderland.com.ar",
        "search_url_template": "https://www.kinderland.com.ar/search?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 0,  # Desactivada por defecto, activable en 1 clic desde la web
    },
    {
        "slug": "crossover_ar",
        "name": "Crossover Comics (AR)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "tiendanube",
        "base_url": "https://www.crossover-comics.com",
        "search_url_template": "https://www.crossover-comics.com/search/?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "enabled": 1,
    },
    # --- Tiendas verificadas 2026-12-26 (JP + AR) ---
    {
        "slug": "amiami",
        "name": "AmiAmi Japan (Nuevo y Pre-owned · Directo)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "amiami",
        "base_url": "https://www.amiami.com",
        "search_url_template": "https://www.amiami.com/eng/search/list/?s_keywords={query}",
        "trust_level": "official",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "config_json": {"global_sweep": True, "catalog_cache_hours": 6},
        "enabled": 1,
    },
    {
        "slug": "plaza_japan",
        "name": "Plaza Japan (Directo · Osaka)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "plaza_japan",
        "base_url": "https://www.plazajapan.com",
        "search_url_template": "https://www.plazajapan.com/search.php?search_query={query}",
        "trust_level": "official",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "config_json": {"global_sweep": True, "catalog_cache_hours": 6},
        "enabled": 1,
    },
    {
        "slug": "yahoo_auctions_jp",
        "name": "Yahoo! Auctions / JDirect JP (Compra Ya · Proxy)",
        "region": "JP",
        "currency": "JPY",
        "adapter": "yahoo_auctions_jp",
        "base_url": "https://auctions.yahoo.co.jp",
        "search_url_template": "https://auctions.yahoo.co.jp/search/search?p={query}&fixed=1&istatus=1,3",
        "trust_level": "marketplace",
        "supports_free_shipping": 0,
        "official_sellers_only": 0,
        "config_json": {"global_sweep": True, "catalog_cache_hours": 6},
        "enabled": 1,
    },
    {
        "slug": "hobbiesmoron_ar",
        "name": "Hobbies Morón (AR)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "tiendanube",
        "base_url": "https://www.hobbiesmoron.com.ar",
        "search_url_template": "https://www.hobbiesmoron.com.ar/search/?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "config_json": {
            "global_sweep": True,
            "sweep_queries": ["gundam", "bandai"],
            "catalog_cache_hours": 6,
        },
        "enabled": 1,
    },
    {
        "slug": "shibuya_ar",
        "name": "Shibuya Comic Store (AR)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "tiendanube",
        "base_url": "https://www.shibuyacomicstore.com.ar",
        "search_url_template": "https://www.shibuyacomicstore.com.ar/search/?q={query}",
        "trust_level": "specialized",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "config_json": {
            "global_sweep": True,
            "sweep_queries": ["gundam", "model kit"],
            "catalog_cache_hours": 6,
        },
        "enabled": 1,
    },
    {
        "slug": "geekon_ar",
        "name": "GeekOn! / Surex (AR · Oficial Bandai)",
        "region": "AR",
        "currency": "ARS",
        "adapter": "woocommerce",
        "base_url": "https://geekon.com.ar",
        "search_url_template": "https://geekon.com.ar/?s={query}&post_type=product",
        "trust_level": "official",
        "supports_free_shipping": 0,
        "official_sellers_only": 1,
        "config_json": {
            "catalog_url": "https://geekon.com.ar/marca/bandai/bandai-hobby/",
            "catalog_max_pages": 4,
            "catalog_cache_hours": 6,
            "global_sweep": True,
        },
        "enabled": 1,
    },
]

INITIAL_KITS: list[dict] = [
    {
        "name": "RG 1/144 MSN-04FF Sazabi (Fukuoka Side-F)",
        "grade": "RG",
        "scale": "1/144",
        "mold_year": 2023,
        "msrp_jpy": 8580,
        "box_tier": "large",
        "queries_jp": ["RG 1/144 MSN-04FF サザビー"],
        "queries_en": ["RG MSN-04FF Sazabi", "RG Sazabi Fukuoka"],
        "required_keywords": ["04ff", "sazabi"],
        "excluded_keywords": ["decal", "水転写", "metal", "エッチング", "bb戦士", "chogokin", "超合金", "robot魂"],
        "target_ars_local": None,
        "notes": "",
    },
    {
        "name": "RG 1/144 Tallgeese EW",
        "grade": "RG",
        "scale": "1/144",
        "mold_year": 2018,
        "msrp_jpy": 2750,
        "box_tier": "small",
        "queries_jp": ["RG 1/144 トールギス EW"],
        "queries_en": ["RG Tallgeese EW", "RG 1/144 Tallgeese"],
        "required_keywords": ["tallgeese", "rg"],
        "excluded_keywords": ["tallgeese ii", "tallgeese iii", "トールギスii", "トールギスiii", "トールギス2", "トールギス3", "titanium", "チタニウム", "mg"],
        "target_ars_local": None,
        "notes": "",
    },
    {
        "name": "HGCE 1/144 Immortal Justice Gundam",
        "grade": "HG",
        "scale": "1/144",
        "mold_year": 2024,
        "msrp_jpy": 2640,
        "box_tier": "small",
        "queries_jp": ["HG 1/144 イモータルジャスティスガンダム"],
        "queries_en": ["HGCE Immortal Justice", "HG Immortal Justice Gundam"],
        "required_keywords": ["immortal justice"],
        "excluded_keywords": ["decal", "クリアカラー", "clear color", "metal robot"],
        "target_ars_local": None,
        "notes": "",
    },
    {
        "name": "HGUC 1/144 Sinanju Stein (Narrative Ver.)",
        "grade": "HG",
        "scale": "1/144",
        "mold_year": 2018,
        "msrp_jpy": 2860,
        "box_tier": "medium",
        "queries_jp": ["HGUC 1/144 シナンジュ・スタイン ナラティブ"],
        "queries_en": ["HGUC Sinanju Stein Narrative", "HG Sinanju Stein Narrative"],
        "required_keywords": ["sinanju", "stein"],
        "excluded_keywords": ["mg", "1/100", "ver.ka", "ver ka", "clear", "クリア"],
        "target_ars_local": None,
        "notes": "",
    },
    {
        "name": "RG 1/144 Gundam Epyon",
        "grade": "RG",
        "scale": "1/144",
        "mold_year": 2023,
        "msrp_jpy": 4620,
        "box_tier": "medium",
        "queries_jp": ["RG 1/144 ガンダムエピオン"],
        "queries_en": ["RG Gundam Epyon", "RG 1/144 Epyon"],
        "required_keywords": ["epyon", "rg"],
        "excluded_keywords": ["mg", "1/100", "decal", "スペシャルコーティング", "special coating", "metal"],
        "target_ars_local": None,
        "notes": "",
    },
    {
        "name": "RG 1/144 MSN-04 Sazabi (Estándar)",
        "grade": "RG",
        "scale": "1/144",
        "mold_year": 2018,
        "msrp_jpy": 4950,
        "box_tier": "large",
        "queries_jp": ["RG 1/144 サザビー"],
        "queries_en": ["RG MSN-04 Sazabi", "RG 1/144 Sazabi"],
        "required_keywords": ["sazabi", "rg"],
        "excluded_keywords": ["04ff", "fukuoka", "福岡", "special coating", "スペシャルコーティング", "mechanical core", "クリア", "clear", "mg", "ver.ka", "decal"],
        "target_ars_local": None,
        "notes": "",
    },
    {
        "name": "RG 1/144 God Gundam",
        "grade": "RG",
        "scale": "1/144",
        "mold_year": 2022,
        "msrp_jpy": 3850,
        "box_tier": "medium",
        "queries_jp": ["RG 1/144 ゴッドガンダム"],
        "queries_en": ["RG God Gundam", "RG 1/144 God Gundam"],
        "required_keywords": ["god gundam", "rg"],
        "excluded_keywords": ["拡張セット", "expansion", "ハイパーモード", "hyper mode", "mg", "decal", "fuunsaiki"],
        "target_ars_local": None,
        "notes": "",
    },
]


def seed_initial_data(db: Database) -> dict[str, int]:
    """Inserta tiendas y kits testigo si no existen (idempotente)."""
    now = utcnow_iso()
    stores_added = 0
    kits_added = 0

    with db.connect() as conn:
        existing_stores = conn.execute("SELECT COUNT(*) FROM stores").fetchone()[0]
        if existing_stores == 0:
            for s in INITIAL_STORES:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO stores (
                        slug, name, region, currency, adapter, base_url, search_url_template,
                        trust_level, supports_free_shipping, official_sellers_only,
                        config_json, enabled, created_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    """,
                    (
                        s["slug"],
                        s["name"],
                        s["region"],
                        s["currency"],
                        s["adapter"],
                        s["base_url"],
                        s["search_url_template"],
                        s["trust_level"],
                        s["supports_free_shipping"],
                        s["official_sellers_only"],
                        json.dumps(s.get("config_json", {}), ensure_ascii=False),
                        s["enabled"],
                        now,
                    ),
                )
                if cur.rowcount:
                    stores_added += 1
            for mk in ("migration_stores_20261226_v1", "migration_stores_20261226_v2"):
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (mk, json.dumps({"done": True}), now),
                )
        else:
            # Migración única idempotente v1: agrega las 5 tiendas verificadas sin restaurar tiendas borradas previas
            mig_key = "migration_stores_20261226_v1"
            done = conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (mig_key,)).fetchone()
            if not done:
                new_slugs = {"amiami", "plaza_japan", "hobbiesmoron_ar", "shibuya_ar", "geekon_ar"}
                for s in INITIAL_STORES:
                    if s["slug"] not in new_slugs:
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO stores (
                            slug, name, region, currency, adapter, base_url, search_url_template,
                            trust_level, supports_free_shipping, official_sellers_only,
                            config_json, enabled, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            s["slug"],
                            s["name"],
                            s["region"],
                            s["currency"],
                            s["adapter"],
                            s["base_url"],
                            s["search_url_template"],
                            s["trust_level"],
                            s["supports_free_shipping"],
                            s["official_sellers_only"],
                            json.dumps(s.get("config_json", {}), ensure_ascii=False),
                            s["enabled"],
                            now,
                        ),
                    )
                    if cur.rowcount:
                        stores_added += 1
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (mig_key, json.dumps({"done": True}), now),
                )

            # Migración única idempotente v2: agrega Yahoo! Auctions JP (Compra Ya) y limpia tiendas JP con bloqueo permanente desactivadas
            mig_v2 = "migration_stores_20261226_v2"
            done_v2 = conn.execute("SELECT 1 FROM app_settings WHERE key = ?", (mig_v2,)).fetchone()
            if not done_v2:
                for s in INITIAL_STORES:
                    if s["slug"] != "yahoo_auctions_jp":
                        continue
                    cur = conn.execute(
                        """
                        INSERT OR IGNORE INTO stores (
                            slug, name, region, currency, adapter, base_url, search_url_template,
                            trust_level, supports_free_shipping, official_sellers_only,
                            config_json, enabled, created_at
                        ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            s["slug"],
                            s["name"],
                            s["region"],
                            s["currency"],
                            s["adapter"],
                            s["base_url"],
                            s["search_url_template"],
                            s["trust_level"],
                            s["supports_free_shipping"],
                            s["official_sellers_only"],
                            json.dumps(s.get("config_json", {}), ensure_ascii=False),
                            s["enabled"],
                            now,
                        ),
                    )
                    if cur.rowcount:
                        stores_added += 1
                dead_rows = conn.execute(
                    "SELECT id FROM stores WHERE enabled = 0 AND slug IN ('surugaya_jp', 'surugaya_en', 'mercari_jp', 'jdirect_shopping', 'amazon_jp')"
                ).fetchall()
                for dr in dead_rows:
                    did = int(dr["id"])
                    conn.execute("DELETE FROM app_settings WHERE key = ?", (f"store_catalog_cache_{did}",))
                    conn.execute("DELETE FROM stores WHERE id = ?", (did,))
                conn.execute(
                    "INSERT OR REPLACE INTO app_settings (key, value_json, updated_at) VALUES (?, ?, ?)",
                    (mig_v2, json.dumps({"done": True}), now),
                )

        existing_kits = conn.execute("SELECT COUNT(*) FROM kits").fetchone()[0]
        if existing_kits == 0:
            for k in INITIAL_KITS:
                cur = conn.execute(
                    """
                    INSERT OR IGNORE INTO kits (
                        name, grade, scale, mold_year, msrp_jpy, box_tier,
                        queries_jp, queries_en, required_keywords, excluded_keywords,
                        target_ars_local, notes, enabled, created_at, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                    """,
                    (
                        k["name"],
                        k["grade"],
                        k["scale"],
                        k["mold_year"],
                        k["msrp_jpy"],
                        k["box_tier"],
                        json.dumps(k["queries_jp"], ensure_ascii=False),
                        json.dumps(k["queries_en"], ensure_ascii=False),
                        json.dumps(k["required_keywords"], ensure_ascii=False),
                        json.dumps(k["excluded_keywords"], ensure_ascii=False),
                        k["target_ars_local"],
                        k["notes"],
                        now,
                        now,
                    ),
                )
                if cur.rowcount:
                    kits_added += 1

    return {"stores_added": stores_added, "kits_added": kits_added}
