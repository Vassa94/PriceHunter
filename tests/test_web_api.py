"""Pruebas de integración de la API REST, Dashboard Web y payloads de notificación."""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from pricehunter.config import RuntimeConfig
from pricehunter.services.notifiers import build_discord_payload, build_telegram_text
from pricehunter.web.app import create_app


def _make_client(tmp_path: Path) -> TestClient:
    cfg = RuntimeConfig(
        host="127.0.0.1",
        port=8765,
        data_dir=tmp_path,
        db_path=tmp_path / "web_test.db",
        log_level="WARNING",
        env_gemini_api_key="",
        disable_scheduler=True,
    )
    return TestClient(create_app(cfg))


def test_dashboard_and_seed_endpoints(tmp_path: Path):
    with _make_client(tmp_path) as client:
        r_html = client.get("/")
        assert r_html.status_code == 200
        assert "PriceHunter" in r_html.text

        r_health = client.get("/health")
        assert r_health.status_code == 200
        assert r_health.json()["status"] == "ok"

        r_over = client.get("/api/overview")
        assert r_over.status_code == 200
        data = r_over.json()
        assert data["kpis"]["kits_total"] == 7
        assert data["kpis"]["stores_total"] >= 15


def test_kits_stores_channels_and_simulator_crud(tmp_path: Path):
    with _make_client(tmp_path) as client:
        # 1. Crear y borrar un kit
        r_k = client.post(
            "/api/kits",
            json={
                "name": "RG 1/144 Hi-Nu Gundam",
                "grade": "RG",
                "scale": "1/144",
                "mold_year": 2021,
                "msrp_jpy": 4950,
                "box_tier": "large",
                "queries_jp": ["RG 1/144 Hi-νガンダム"],
                "queries_en": ["RG Hi-Nu Gundam"],
            },
        )
        assert r_k.status_code == 201
        kit_id = r_k.json()["id"]
        assert client.get(f"/api/kits/{kit_id}/history").status_code == 200
        assert client.delete(f"/api/kits/{kit_id}").status_code == 200

        # 2. Agregar una tienda personalizada Tiendanube y destildarla/tildarla
        r_s = client.post(
            "/api/stores",
            json={
                "slug": "mi_tienda_gunpla",
                "name": "Mi Tienda Gunpla AR",
                "region": "AR",
                "currency": "ARS",
                "adapter": "tiendanube",
                "base_url": "https://mitienda.example.com.ar",
            },
        )
        assert r_s.status_code == 201
        store_id = r_s.json()["id"]
        assert client.patch(f"/api/stores/{store_id}", json={"enabled": False}).status_code == 200
        stores = client.get("/api/stores").json()
        created = next(s for s in stores if s["id"] == store_id)
        assert created["enabled"] is False
        assert client.delete(f"/api/stores/{store_id}").status_code == 200

        # 3. Crear canal Discord + comprobar enmascaramiento de API Key de IA
        r_c = client.post(
            "/api/channels",
            json={
                "name": "Discord Ofertas",
                "channel_type": "discord",
                "min_severity": "deal",
                "config_json": {"webhook_url": "https://discord.com/api/webhooks/123/abc"},
            },
        )
        assert r_c.status_code == 201
        assert len(client.get("/api/channels").json()) == 1

        client.put("/api/settings/ai", json={"enabled": True, "api_key": "AIzaSecretTest", "model": "gemini-4-hydrogen"})
        ai_settings = client.get("/api/settings").json()["ai"]
        assert ai_settings["has_api_key"] is True
        assert ai_settings["api_key"] == ""

        # 4. Simulador Landed Cost (caso Sazabi Fukuoka)
        sim = client.post(
            "/api/landed/simulate",
            json={"price_jpy": 9200, "box_tier": "large", "store_adapter": "surugaya_jp", "local_ar_price": 98855},
        ).json()
        assert sim["price_ars_landed"] > sim["price_ars_base"]
        assert "recommendation" in sim


def test_notification_payload_formatters():
    sample = {
        "title": "🔥 Liquidación -47% MSRP: HGCE Immortal Justice",
        "summary": "Suruga-ya vía Mercari JP a ¥1.400",
        "alert_type": "msrp_drop",
        "store_name": "Mercari Japan",
        "seller_name": "Suruga-ya",
        "price_ars_base": 15186,
        "price_ars_landed": 36000,
        "reference_ars": 120000,
        "savings_pct": 70.0,
        "url": "https://jp.mercari.com/shops/product/abc",
        "proxy_url": "https://www.jpfans.com/search?keyword=abc",
    }
    discord = build_discord_payload(sample)
    assert discord["embeds"][0]["title"] == sample["title"]
    assert "Abrir en Proxy" in discord["embeds"][0]["fields"][-1]["value"]

    tg = build_telegram_text(sample)
    assert "<b>🔥 Liquidación" in tg
    assert "Abrir en Proxy" in tg


def test_channel_alert_type_filtering_and_edit_preserves_secret(tmp_path: Path):
    import json
    from pricehunter.db.database import Database, utcnow_iso
    from pricehunter.services.notifiers import NotificationDispatcher

    with _make_client(tmp_path) as client:
        r = client.post(
            "/api/channels",
            json={
                "name": "Capitan Noa",
                "channel_type": "discord",
                "min_severity": "deal",
                "config_json": {
                    "webhook_url": "https://discord.com/api/webhooks/999/secret-token",
                    "alert_types": ["all_time_low", "local_beats_import"],
                },
            },
        )
        assert r.status_code == 201
        ch_id = r.json()["id"]

        # GET enmascara el webhook_url y expone alert_types
        ch = client.get("/api/channels").json()[0]
        assert ch["config_json"]["webhook_url"] == ""
        assert ch["config_json"]["has_webhook_url"] is True
        assert ch["alert_types"] == ["all_time_low", "local_beats_import"]

        # PATCH cambia filtros a solo all_time_low SIN reenviar el webhook_url -> no debe borrarlo
        rp = client.patch(
            f"/api/channels/{ch_id}",
            json={"config_json": {"alert_types": ["all_time_low"], "webhook_url": ""}},
        )
        assert rp.status_code == 200
        ch2 = client.get("/api/channels").json()[0]
        assert ch2["alert_types"] == ["all_time_low"]
        assert ch2["config_json"]["has_webhook_url"] is True

    # Verificar preservación real en SQLite y filtrado en NotificationDispatcher
    db = Database(tmp_path / "web_test.db")
    with db.connect() as conn:
        raw_ch = dict(conn.execute("SELECT * FROM notification_channels WHERE id = ?", (ch_id,)).fetchone())
    saved_cfg = json.loads(raw_ch["config_json"])
    assert saved_cfg["webhook_url"] == "https://discord.com/api/webhooks/999/secret-token"
    assert NotificationDispatcher.channel_accepts_alert(raw_ch, {"alert_type": "all_time_low", "severity": "hot"}) is True
    assert NotificationDispatcher.channel_accepts_alert(raw_ch, {"alert_type": "deal_vs_ar", "severity": "hot"}) is False
    assert NotificationDispatcher.channel_accepts_alert(raw_ch, {"alert_type": "local_beats_import", "severity": "hot"}) is False

    # Formato Discord para all_time_low
    atl_payload = build_discord_payload(
        {
            "title": "📉 Mínimo histórico (-14%): RG 1/144 Gundam Epyon",
            "summary": "Nuevo mejor precio en Amazon Japan",
            "alert_type": "all_time_low",
            "store_name": "Amazon Japan",
            "price_original": 4200,
            "currency": "JPY",
            "price_ars_base": 51000,
            "price_ars_landed": 135000,
            "reference_ars": 157000,
            "savings_pct": 14.0,
        }
    )
    field_names = [f["name"] for f in atl_payload["embeds"][0]["fields"]]
    assert "Mínimo anterior JP" in field_names
    assert "Baja vs récord" in field_names


def test_all_time_low_triggers_when_new_scan_beats_prior_snapshot(tmp_path: Path):
    from pricehunter.db.database import Database, utcnow_iso
    from pricehunter.db.seed import seed_initial_data
    from pricehunter.services.alert_engine import AlertEngine

    db = Database(tmp_path / "atl.db")
    seed_initial_data(db)
    with db.connect() as conn:
        kit_id = int(conn.execute("SELECT id FROM kits WHERE name LIKE '%Epyon%'").fetchone()["id"])
        store_id = int(conn.execute("SELECT id FROM stores WHERE slug = 'amazon_jp'").fetchone()["id"])
        cur = conn.execute(
            """
            INSERT INTO listings (
                kit_id, store_id, external_id, url, title, price_original, currency,
                price_ars_base, price_ars_landed, is_valid_match, is_authentic_bandai,
                condition, in_stock, first_seen_at, last_seen_at, is_active
            ) VALUES (?, ?, 'B0EPYON', 'https://amazon.co.jp/dp/B0EPYON', 'RG 1/144 Gundam Epyon',
                      4200, 'JPY', 51000, 135000, 1, 1, 'new_unbuilt', 1,
                      '2026-12-22T10:00:00+00:00', '2026-12-22T15:00:00+00:00', 1)
            """,
            (kit_id, store_id),
        )
        listing_id = int(cur.lastrowid)
        # Snapshot anterior del historial (antes del escaneo actual) a $157.000
        conn.execute(
            """
            INSERT INTO price_snapshots (
                listing_id, kit_id, store_id, price_original, currency,
                price_ars_base, price_ars_landed, in_stock, captured_at
            ) VALUES (?, ?, ?, 6000, 'JPY', 73000, 157000, 1, '2026-12-22T10:00:00+00:00')
            """,
            (listing_id, kit_id, store_id),
        )
        # Snapshot insertado durante el escaneo actual a $135.000
        conn.execute(
            """
            INSERT INTO price_snapshots (
                listing_id, kit_id, store_id, price_original, currency,
                price_ars_base, price_ars_landed, in_stock, captured_at
            ) VALUES (?, ?, ?, 4200, 'JPY', 51000, 135000, 1, '2026-12-22T15:00:05+00:00')
            """,
            (listing_id, kit_id, store_id),
        )

    engine = AlertEngine(db)
    alerts = engine.evaluate_kit(kit_id, scan_started_at="2026-12-22T15:00:00+00:00")
    atl_alerts = [a for a in alerts if a["alert_type"] == "all_time_low"]
    assert len(atl_alerts) == 1
    assert atl_alerts[0]["reference_ars"] == 157000.0
    assert atl_alerts[0]["savings_pct"] == 14.0

    # Siguiente corrida al mismo precio ($135.000) ya NO debe volver a disparar all_time_low
    alerts_next = engine.evaluate_kit(kit_id, scan_started_at="2026-12-22T16:00:00+00:00")
    assert not any(a["alert_type"] == "all_time_low" for a in alerts_next)


def test_argentina_first_local_all_time_low_and_local_arbitrage(tmp_path: Path):
    from pricehunter.db.database import Database, utcnow_iso
    from pricehunter.db.seed import seed_initial_data
    from pricehunter.services.alert_engine import AlertEngine

    db = Database(tmp_path / "ar_first.db")
    seed_initial_data(db)
    with db.connect() as conn:
        kit_id = int(conn.execute("SELECT id FROM kits WHERE name LIKE '%God Gundam%'").fetchone()["id"])
        conn.execute("UPDATE stores SET enabled = 1 WHERE slug IN ('gundamstore_ar', 'mercadolibre_ar', 'amazon_jp')")
        ar_store1 = int(conn.execute("SELECT id FROM stores WHERE slug = 'gundamstore_ar'").fetchone()["id"])
        ar_store2 = int(conn.execute("SELECT id FROM stores WHERE slug = 'mercadolibre_ar'").fetchone()["id"])
        jp_store = int(conn.execute("SELECT id FROM stores WHERE slug = 'amazon_jp'").fetchone()["id"])

        # Japón más barato ($95k landed) para comprobar que local_all_time_low igual se dispara cuando baja en AR
        conn.execute(
            """
            INSERT INTO listings (
                kit_id, store_id, external_id, url, title, price_original, currency,
                price_ars_base, price_ars_landed, is_valid_match, is_authentic_bandai,
                condition, in_stock, first_seen_at, last_seen_at, is_active
            ) VALUES (?, ?, 'JP1', 'https://amazon.co.jp/dp/JP1', 'RG 1/144 God Gundam',
                      3850, 'JPY', 45000, 95000, 1, 1, 'new_unbuilt', 1,
                      '2026-12-22T10:00:00+00:00', '2026-12-22T15:00:00+00:00', 1)
            """,
            (kit_id, jp_store),
        )
        # Tienda AR 1 baja de $145.000 a $115.000 mientras ML AR pide $175.000
        cur_ar1 = conn.execute(
            """
            INSERT INTO listings (
                kit_id, store_id, external_id, url, title, price_original, currency,
                price_ars_base, price_ars_landed, is_valid_match, is_authentic_bandai,
                condition, in_stock, first_seen_at, last_seen_at, is_active
            ) VALUES (?, ?, 'AR1', 'https://gundamstoreargentina.com/god', 'RG 1/144 God Gundam',
                      115000, 'ARS', 115000, 115000, 1, 1, 'new_unbuilt', 1,
                      '2026-12-22T10:00:00+00:00', '2026-12-22T15:00:00+00:00', 1)
            """,
            (kit_id, ar_store1),
        )
        ar1_id = int(cur_ar1.lastrowid)
        conn.execute(
            """
            INSERT INTO listings (
                kit_id, store_id, external_id, url, title, price_original, currency,
                price_ars_base, price_ars_landed, is_valid_match, is_authentic_bandai,
                condition, in_stock, first_seen_at, last_seen_at, is_active
            ) VALUES (?, ?, 'AR2', 'https://mercadolibre.com.ar/god', 'RG 1/144 God Gundam',
                      175000, 'ARS', 175000, 175000, 1, 1, 'new_unbuilt', 1,
                      '2026-12-22T10:00:00+00:00', '2026-12-22T15:00:00+00:00', 1)
            """,
            (kit_id, ar_store2),
        )
        # Snapshot anterior AR a $145.000 y nuevo snapshot AR a $115.000
        conn.execute(
            """
            INSERT INTO price_snapshots (
                listing_id, kit_id, store_id, price_original, currency,
                price_ars_base, price_ars_landed, in_stock, captured_at
            ) VALUES (?, ?, ?, 145000, 'ARS', 145000, 145000, 1, '2026-12-22T10:00:00+00:00')
            """,
            (ar1_id, kit_id, ar_store1),
        )
        conn.execute(
            """
            INSERT INTO price_snapshots (
                listing_id, kit_id, store_id, price_original, currency,
                price_ars_base, price_ars_landed, in_stock, captured_at
            ) VALUES (?, ?, ?, 115000, 'ARS', 115000, 115000, 1, '2026-12-22T15:00:05+00:00')
            """,
            (ar1_id, kit_id, ar_store1),
        )

    alerts = AlertEngine(db).evaluate_kit(kit_id, scan_started_at="2026-12-22T15:00:00+00:00")
    by_type = {a["alert_type"]: a for a in alerts}
    assert "local_all_time_low" in by_type
    assert by_type["local_all_time_low"]["price_ars_base"] == 115000.0
    assert by_type["local_all_time_low"]["reference_ars"] == 145000.0
    assert "local_arbitrage" in by_type
    assert by_type["local_arbitrage"]["savings_pct"] >= 30.0
    assert "all_time_low" not in by_type


def test_audit_patches_backup_paused_filters_and_deactivate_empty(tmp_path: Path):
    from pricehunter.db.database import Database, utcnow_iso
    from pricehunter.services.scanner import ScanService

    with _make_client(tmp_path) as client:
        # 1. Backup SQLite consistente en caliente
        r_bk = client.get("/api/backup/db")
        assert r_bk.status_code == 200
        assert r_bk.content.startswith(b"SQLite format 3\x00")
        assert "pricehunter-backup-" in r_bk.headers.get("content-disposition", "")

        # 2. Kit pausado no debe aparecer en comparaciones del Radar
        kits = client.get("/api/kits").json()
        first_kit = dict(kits[0])
        first_kit["enabled"] = False
        assert client.put(f"/api/kits/{first_kit['id']}", json=first_kit).status_code == 200
        over = client.get("/api/overview").json()
        assert all(c["kit"]["id"] != first_kit["id"] for c in over["comparisons"])
        assert over["kpis"]["kits_enabled"] == over["kpis"]["kits_total"] - 1

        # 3. Simulador respeta local_beats_import_margin_pct configurado en alert_rules
        client.put("/api/settings/alert_rules", json={"local_beats_import_margin_pct": 15.0})
        sim = client.post(
            "/api/landed/simulate",
            json={"price_jpy": 3000, "box_tier": "medium", "store_adapter": "amazon_jp", "local_ar_price": 100000},
        ).json()
        assert sim["local_margin_pct"] == 15.0

    # 4. _deactivate_missing con lista vacía debe desactivar publicaciones agotadas
    db = Database(tmp_path / "web_test.db")
    with db.connect() as conn:
        k_id = int(conn.execute("SELECT id FROM kits WHERE enabled = 1 LIMIT 1").fetchone()["id"])
        s_id = int(conn.execute("SELECT id FROM stores WHERE enabled = 1 LIMIT 1").fetchone()["id"])
        conn.execute(
            """
            INSERT INTO listings (
                kit_id, store_id, external_id, url, title, price_original, currency,
                price_ars_base, price_ars_landed, is_valid_match, is_authentic_bandai,
                condition, in_stock, first_seen_at, last_seen_at, is_active
            ) VALUES (?, ?, 'SOLD_OUT_1', 'https://example.com/1', 'RG Test',
                      50000, 'ARS', 50000, 50000, 1, 1, 'new_unbuilt', 1,
                      '2026-12-22T10:00:00+00:00', '2026-12-22T10:00:00+00:00', 1)
            """,
            (k_id, s_id),
        )
    ScanService(db)._deactivate_missing(k_id, s_id, [])
    with db.connect() as conn:
        active_cnt = conn.execute(
            "SELECT COUNT(*) FROM listings WHERE kit_id = ? AND store_id = ? AND is_active = 1",
            (k_id, s_id),
        ).fetchone()[0]
    assert active_cnt == 0


def test_create_kit_with_initial_listings_populates_radar_immediately(tmp_path: Path):
    from pricehunter.db.models import RawListing
    from pricehunter.services.ai_classifier import heuristic_evaluate

    with _make_client(tmp_path) as client:
        # 1. Crear kit pasando los resultados ya descubiertos -> aparece poblado al instante sin re-escanear
        r = client.post(
            "/api/kits",
            json={
                "name": "HGAC 1/144 XXXG-01H Gundam Heavyarms",
                "grade": "HG",
                "scale": "1/144",
                "mold_year": 2021,
                "msrp_jpy": 1650,
                "box_tier": "small",
                "queries_jp": ["HGAC 1/144 ガンダムヘビーアームズ"],
                "queries_en": ["HGAC 1/144 Gundam Heavyarms"],
                "queries_ar": ["Gundam Heavyarms HG"],
                "required_keywords": ["heavyarms", "hg"],
                "excluded_keywords": ["mg", "1/100", "custom"],
                "initial_listings": [
                    {
                        "store_slug": "gundamstore_ar",
                        "external_id": "gsa-heavyarms",
                        "title": "1/144 HG Gundam Heavyarms",
                        "url": "https://www.gundamstoreargentina.com/product-page/heavyarms",
                        "price_original": 75000,
                        "currency": "ARS",
                        "price_ars_base": 75000,
                        "price_ars_landed": 75000,
                        "seller_name": "Gundam Store Argentina",
                        "seller_type": "official_shop",
                        "condition": "new_unbuilt",
                        "in_stock": True,
                        "ai_reason": "Match exacto HGAC Heavyarms",
                    }
                ],
            },
        )
        assert r.status_code == 201
        data = r.json()
        assert data["seeded_listings"] == 1
        kit_id = data["id"]

        over = client.get("/api/overview").json()
        comp = next(c for c in over["comparisons"] if c["kit"]["id"] == kit_id)
        assert comp["verdict"] == "solo_ar"
        assert comp["best_ar"]["price_ars_base"] == 75000.0

        hist = client.get(f"/api/kits/{kit_id}/history").json()
        assert len(hist["listings"]) == 1
        assert len(hist["snapshots"]) == 1

    # 2. Ahorro de tokens: Mobile Suit ajeno (Zagan) se rechaza local (>=0.88), pero Epyon sin grado queda ambiguo (0.84)
    kit_heavy = {"name": "HGAC 1/144 XXXG-01H Gundam Heavyarms", "required_keywords": ["heavyarms", "hg"], "excluded_keywords": ["mg"], "queries_jp": []}
    zagan = RawListing(external_id="z1", title="FIGURA GUNDAM ZAGAN HG 1/144 (2794145)", url="https://x/z1", price_original=126000, currency="ARS")
    ev_z = heuristic_evaluate(kit_heavy, zagan, "AR")
    assert ev_z.is_match is False and ev_z.confidence >= 0.88

    kit_epyon = {"name": "RG 1/144 Gundam Epyon", "required_keywords": ["epyon", "rg"], "excluded_keywords": ["mg"], "queries_jp": []}
    epyon_ml = RawListing(external_id="e1", title="Figura Gundam Mobile Suit - Gundam Epyon (2655094) - Bandai", url="https://x/e1", price_original=210600, currency="ARS")
    ev_e = heuristic_evaluate(kit_epyon, epyon_ml, "AR")
    assert ev_e.is_match is False and ev_e.confidence < 0.88


async def test_store_prober_autodetects_prestashop_and_blocks():
    import respx
    import httpx
    from pricehunter.services.store_prober import probe_store_url

    home_html = """
    <html>
      <head><title>Hadouken | TCG y Model Kits en Argentina</title></head>
      <body>
        <form action="//hadouken.com.ar/busqueda" method="get">
          <input type="hidden" name="controller" value="search" />
          <input type="text" name="s" placeholder="Buscar" />
        </form>
      </body>
    </html>
    """
    search_html = """
    <html><body>
      <article class="product-miniature" data-id-product="76894">
        <h3 class="s_title_block"><a href="/model-kit/76894-gundam-aerial.html">Bandai Hg 1/144 Gundam Aerial Model Kit</a></h3>
        <span class="price">$ 64.900</span>
        <img data-src="https://hadouken.com.ar/133326-medium_default/aerial.jpg" />
      </article>
    </body></html>
    """
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://hadouken.com.ar/busqueda", params={"controller": "search", "s": "gundam"}).mock(
            return_value=httpx.Response(200, text=search_html)
        )
        mock.get("https://hadouken.com.ar/").mock(return_value=httpx.Response(200, text=home_html))
        res = await probe_store_url("hadouken.com.ar")
        assert res["ok"] is True
        assert res["compatible"] is True
        assert res["platform"] == "PrestaShop"
        assert res["adapter"] == "generic_jsonld"
        assert res["search_url_template"] == "https://hadouken.com.ar/busqueda?controller=search&s={query}"
        assert res["slug"] == "hadouken_ar"
        assert res["count"] == 1
        assert res["sample"][0]["price_original"] == 64900.0
        assert res["sample"][0]["image_url"].endswith("aerial.jpg")

    # Sitio bloqueado por Cloudflare / 403 -> compatible=False con mensaje claro
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://bloqueada.com.ar").mock(return_value=httpx.Response(403, text="Just a moment... Cloudflare"))
        res_blk = await probe_store_url("https://bloqueada.com.ar")
        assert res_blk["compatible"] is False
        assert "anti-bot" in res_blk["error"].lower() or "cloudflare" in res_blk["error"].lower()


async def test_store_full_catalog_mode_pagination_cache_and_local_matching(tmp_path: Path):
    import json
    import respx
    import httpx
    from pricehunter.connectors.ar_stores import MercadoLibreARConnector, TiendanubeConnector
    from pricehunter.db.database import Database, utcnow_iso
    from pricehunter.db.seed import seed_initial_data
    from pricehunter.services.scanner import ScanService

    db = Database(tmp_path / "cat.db")
    seed_initial_data(db)
    cat_url = "https://www.gemu.com.ar/diy-toys/bandai/gundam/?sort_by=price-ascending&mpage=4"
    with db.connect() as conn:
        conn.execute(
            "UPDATE stores SET config_json = ? WHERE slug = 'gemu_ar'",
            (json.dumps({"catalog_url": cat_url, "catalog_max_pages": 5, "catalog_cache_hours": 4}),),
        )
        gemu = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gemu_ar'").fetchone())

    page1_html = """
    <div class="js-item-product" data-product-id="101">
      <a class="item-link" href="/productos/immortal-justice/">#244 - Immortal Justice Gundam, Bandai Hobby HGCE 1/144</a>
      <span class="js-price-display">$128.000</span>
    </div>
    <div class="js-item-product" data-product-id="102">
      <a class="item-link" href="/productos/gogg/">#8 - MSN-03 Gogg HGUC Sin stock</a>
      <span class="js-price-display">$52.000</span>
    </div>
    """
    page2_html = """
    <div class="js-item-product" data-product-id="103">
      <a class="item-link" href="/productos/rg-god/">RG 1/144 God Gundam Bandai</a>
      <span class="js-price-display">$139.000</span>
    </div>
    """

    scanner = ScanService(db)
    with respx.mock(assert_all_called=False) as mock:
        mock.get(
            "https://www.gemu.com.ar/diy-toys/bandai/gundam/",
            params={"sort_by": "price-ascending", "page": "3", "results_only": "true"},
        ).mock(return_value=httpx.Response(200, text="<html></html>"))
        r_p2 = mock.get(
            "https://www.gemu.com.ar/diy-toys/bandai/gundam/",
            params={"sort_by": "price-ascending", "page": "2", "results_only": "true"},
        ).mock(return_value=httpx.Response(200, text=page2_html))
        r_p1 = mock.get("https://www.gemu.com.ar/diy-toys/bandai/gundam/", params={"sort_by": "price-ascending"}).mock(
            return_value=httpx.Response(200, text=page1_html)
        )

        async with httpx.AsyncClient() as client:
            items1, err1, from_cache1, pages1 = await scanner.get_or_refresh_store_catalog(client, gemu, "JPFans")
            items2, err2, from_cache2, pages2 = await scanner.get_or_refresh_store_catalog(client, gemu, "JPFans")

    assert err1 is None and err2 is None
    assert len(items1) == 3 and len(items2) == 3
    assert from_cache1 is False and pages1 == 3
    assert from_cache2 is True and pages2 == 0
    assert r_p1.call_count == 1 and r_p2.call_count == 1

    # Cruce local: encuentra HGCE Immortal Justice (en stock), descarta Gogg (sin stock) y matchea RG God
    kit_ij = {"name": "HGCE 1/144 Immortal Justice Gundam", "grade": "HG", "required_keywords": ["immortal", "justice"]}
    hits_ij = MercadoLibreARConnector.match_catalog_for_kit(items1, kit_ij, query_ar="Immortal Justice")
    assert len(hits_ij) == 1 and hits_ij[0].external_id == "101"

    kit_gogg = {"name": "HGUC 1/144 MSN-03 Gogg", "grade": "HG", "required_keywords": ["gogg"]}
    assert MercadoLibreARConnector.match_catalog_for_kit(items1, kit_gogg, query_ar="Gogg") == []


async def test_ml_filter_url_parser_and_serpapi_pagination(tmp_path: Path):
    import json
    import respx
    import httpx
    from pricehunter.connectors.ar_stores import MercadoLibreARConnector

    user_url = (
        "https://listado.mercadolibre.com.ar/juegos-juguetes/nuevo/"
        "gundam_OrderId_PRICE_PriceRange_40000ARS-0ARS_NoIndex_True_SHIPPING*ORIGIN_10215068"
        "?sb=all_mercadolibre#applied_filter_id%3DITEM_CONDITION"
    )
    parsed = MercadoLibreARConnector.parse_ml_filter_url(user_url)
    assert parsed["query"] == "gundam"
    assert parsed["serpapi_sort"] == "price_asc"
    flts = set(parsed["serpapi_filters"].split(","))
    assert flts == {
        "category:MLA1132",
        "ITEM_CONDITION:2230284",
        "PriceRange:40000ARS-0ARS",
        "SHIPPING_ORIGIN:10215068",
    }

    # También verificar vía endpoint REST /api/stores/ml-parse-url
    with _make_client(tmp_path) as client:
        r = client.post("/api/stores/ml-parse-url", json={"url": user_url})
        assert r.status_code == 200
        assert r.json()["serpapi_sort"] == "price_asc"

    # Verificar que sweep_catalog con sweep_pages=2 envía filters + start=48 en página 2
    ml = MercadoLibreARConnector(
        {
            "slug": "mercadolibre_ar",
            "name": "ML AR",
            "region": "AR",
            "currency": "ARS",
            "base_url": "https://www.mercadolibre.com.ar",
            "config_json": json.dumps(
                {
                    "provider": "serpapi",
                    "serpapi_key": "fake-key",
                    "sweep_mode": True,
                    "sweep_queries": ["gundam"],
                    "sweep_pages": 2,
                    "serpapi_sort": "price_asc",
                    "serpapi_filters": parsed["serpapi_filters"],
                }
            ),
        }
    )
    p1_items = [
        {"product_id": f"MLA{i}", "title": f"Bandai Gunpla {i}", "link": f"https://ml/MLA{i}", "price": {"extracted": 45000 + i * 100}}
        for i in range(40)
    ]
    p2_items = [
        {"product_id": "MLA999", "title": "Bandai RG Gundam Epyon", "link": "https://ml/MLA999", "price": {"extracted": 145000}}
    ]
    with respx.mock(assert_all_called=False) as mock:
        r2 = mock.get("https://serpapi.com/search.json", params={"start": "48"}).mock(
            return_value=httpx.Response(200, json={"organic_results": p2_items})
        )
        r1 = mock.get("https://serpapi.com/search.json").mock(
            return_value=httpx.Response(200, json={"organic_results": p1_items})
        )
        async with httpx.AsyncClient() as client:
            combined = await ml.sweep_catalog(client)
    assert len(combined) == 41
    assert r1.call_count == 1 and r2.call_count == 1
    assert "PriceRange%3A40000ARS-0ARS" in str(r1.calls[0].request.url) or "PriceRange:40000ARS-0ARS" in str(r1.calls[0].request.url)


async def test_global_sweep_default_bilingual_matching_cooldown_and_punctual_disambiguation(tmp_path: Path):
    import json
    import httpx
    import respx
    from pricehunter.connectors.ar_stores import MercadoLibreARConnector
    from pricehunter.db.database import Database, utcnow_iso
    from pricehunter.db.models import RawListing
    from pricehunter.db.seed import seed_initial_data
    from pricehunter.services.scanner import ScanService

    # 1. Matching bilingüe (JP katakana/kanji) en caché global
    jp_catalog = [
        RawListing(
            external_id="m_tall",
            title="RG 1/144 トールギス EW 未組立 バンダイ",
            url="https://jp.mercari.com/item/m_tall",
            price_original=3080,
            currency="JPY",
            in_stock=True,
        ),
        RawListing(
            external_id="m_ij",
            title="HGCE 1/144 イモータルジャスティスガンダム 新品",
            url="https://jp.mercari.com/item/m_ij",
            price_original=1800,
            currency="JPY",
            in_stock=True,
        ),
    ]
    tall_kit = {
        "name": "RG 1/144 Tallgeese EW",
        "grade": "RG",
        "queries_jp": ["RG 1/144 トールギス EW"],
        "required_keywords": ["tallgeese", "rg"],
    }
    hits_jp = MercadoLibreARConnector.match_catalog_for_kit(jp_catalog, tall_kit, query_ar="RG Tallgeese")
    assert len(hits_jp) == 1 and hits_jp[0].external_id == "m_tall"

    # 2. Barrido global por defecto en WooCommerce (1 sola llamada JSON para toda la Watchlist) + 0 HTTP en 2da corrida
    db = Database(tmp_path / "global_sweep.db")
    seed_initial_data(db)
    with db.connect() as conn:
        conn.execute("UPDATE stores SET enabled = 0")
        conn.execute("UPDATE stores SET enabled = 1 WHERE slug IN ('gunpla_ar', 'amazon_jp')")
        gunpla_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gunpla_ar'").fetchone())
        amazon_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'amazon_jp'").fetchone())

    wc_payload = [
        {
            "id": 501,
            "name": "RG 1/144 Gundam Epyon Bandai",
            "permalink": "https://gunpla.com.ar/producto/rg-epyon/",
            "prices": {"price": "15500000", "currency_minor_unit": 2},
            "is_in_stock": True,
            "images": [],
        },
        {
            "id": 502,
            "name": "RG 1/144 God Gundam Bandai",
            "permalink": "https://gunpla.com.ar/producto/rg-god/",
            "prices": {"price": "12500000", "currency_minor_unit": 2},
            "is_in_stock": True,
            "images": [],
        },
    ]

    scanner = ScanService(db)
    # Sembrar 1 ítem previo en caché de Amazon JP para comprobar stale-while-error ante HTTP 503
    scanner._save_store_catalog_cache(
        int(amazon_store["id"]),
        {
            "fetched_at": "2025-01-01T00:00:00+00:00",
            "mode": "global_sweep",
            "catalog_url": "",
            "queries": ["BANDAI SPIRITS RG 1/144", "BANDAI SPIRITS HG 1/144"],
            "is_complete": False,
            "items_count": 1,
            "in_stock_count": 1,
            "items": [
                RawListing(
                    external_id="B0EPYON",
                    title="BANDAI SPIRITS RG 1/144 Gundam Epyon",
                    url="https://www.amazon.co.jp/dp/B0EPYON",
                    price_original=4620,
                    currency="JPY",
                    in_stock=True,
                ).model_dump()
            ],
        },
    )

    with respx.mock(assert_all_called=False) as mock:
        r_wc = mock.get("https://gunpla.com.ar/wp-json/wc/store/v1/products").mock(
            return_value=httpx.Response(200, json=wc_payload)
        )
        r_amz = mock.get(url__regex=r"https://www\.amazon\.co\.jp/.*").mock(
            return_value=httpx.Response(503, text="Service Unavailable")
        )
        # Mockear FX para evitar red real
        mock.get(url__regex=r"https://(open\.er-api\.com|dolarapi\.com)/.*").mock(
            return_value=httpx.Response(500)
        )

        # Reducir delay en test unitario
        from pricehunter.connectors.jp_stores import AmazonJPConnector

        prev_delay = AmazonJPConnector.rate_limit_delay
        AmazonJPConnector.rate_limit_delay = 0.0
        try:
            res1 = await scanner.run_scan(trigger="manual")
            # 2da corrida: Gunpla AR usa caché vigente (0 HTTP) y Amazon JP respeta cooldown 503 (0 HTTP)
            res2 = await scanner.run_scan(trigger="manual")
        finally:
            AmazonJPConnector.rate_limit_delay = prev_delay

    assert r_wc.call_count == 1  # 1 sola llamada global para TODOS los kits (no 7!)
    assert r_amz.call_count == 1  # Se detuvo al primer 503 y entró en enfriamiento 2h (no 7 reintentos!)
    assert res1["stores_queried"] == 1
    assert res2["stores_queried"] == 0

    # El ítem previo en caché de Amazon JP se preservó pese al 503 (stale-while-error)
    amz_cache = scanner._load_store_catalog_cache(int(amazon_store["id"]))
    assert amz_cache.get("blocked_until")
    assert len(amz_cache.get("items") or []) == 1

    # 3. Desambiguación puntual bajo demanda en discover_query:
    # Desactivar cooldown de Amazon JP y limpiar su caché para probar punctual_fallback=False vs True
    with db.connect() as conn:
        conn.execute("UPDATE stores SET enabled = 0")
        conn.execute("UPDATE stores SET enabled = 1 WHERE slug = 'amazon_jp'")
    scanner._save_store_catalog_cache(
        int(amazon_store["id"]),
        {
            "fetched_at": utcnow_iso(),
            "mode": "global_sweep",
            "catalog_url": "",
            "queries": ["BANDAI SPIRITS RG 1/144", "BANDAI SPIRITS HG 1/144"],
            "is_complete": False,
            "blocked_until": "",
            "items_count": 1,
            "in_stock_count": 1,
            "items": [
                RawListing(
                    external_id="B0OTHER",
                    title="BANDAI SPIRITS RG 1/144 Sazabi",
                    url="https://www.amazon.co.jp/dp/B0OTHER",
                    price_original=4950,
                    currency="JPY",
                    in_stock=True,
                ).model_dump()
            ],
        },
    )

    amz_punctual_html = """
    <div data-component-type="s-search-result" data-asin="B0GURREN">
      <h2><a href="/dp/B0GURREN">PLAIOBOT Tengen Toppa Gurren Lagann Model Kit</a></h2>
      <span class="a-price"><span class="a-offscreen">¥5,500</span></span>
    </div>
    """
    with respx.mock(assert_all_called=False) as mock:
        mock.get(url__regex=r"https://(bandai-hobby\.net|global\.bandai-hobby\.net)/.*").mock(
            return_value=httpx.Response(404)
        )
        r_punctual = mock.get(url__regex=r"https://www\.amazon\.co\.jp/.*").mock(
            return_value=httpx.Response(200, text=amz_punctual_html)
        )
        prev_delay = AmazonJPConnector.rate_limit_delay
        AmazonJPConnector.rate_limit_delay = 0.0
        try:
            d_cache_only = await scanner.discover_query("PLAIOBOT Gurren Lagann", punctual_fallback=False)
            assert d_cache_only["punctual_queries_made"] == 0
            assert d_cache_only["can_punctual_disambiguate"] is True
            assert r_punctual.call_count == 0

            d_punctual = await scanner.discover_query("PLAIOBOT Gurren Lagann", punctual_fallback=True)
            assert d_punctual["punctual_queries_made"] == 1
            assert r_punctual.call_count == 1
            assert len(d_punctual["results"]) == 1
            assert d_punctual["results"][0]["external_id"] == "B0GURREN"

            # Re-buscar el mismo kit ahora sale DIRECTO del caché global fusionado (0 HTTP extra!)
            d_cached_after = await scanner.discover_query("PLAIOBOT Gurren Lagann", punctual_fallback=False)
            assert d_cached_after["punctual_queries_made"] == 0
            assert r_punctual.call_count == 1
            assert len(d_cached_after["results"]) == 1
            assert d_cached_after["results"][0]["external_id"] == "B0GURREN"

            # Si una desambiguación puntual devuelve 0 resultados, también se cachea para no reconsultar
            r_empty = mock.get(url__regex=r"https://www\.amazon\.co\.jp/.*").mock(
                return_value=httpx.Response(200, text="<html></html>")
            )
            calls_before_cal = r_empty.call_count
            d_cal1 = await scanner.discover_query("HG 1/144 Gundam Calibarn", punctual_fallback=True)
            assert d_cal1["punctual_queries_made"] == 1
            assert r_empty.call_count == calls_before_cal + 1

            d_cal2 = await scanner.discover_query("HG 1/144 Gundam Calibarn", punctual_fallback=True)
            assert d_cal2["punctual_queries_made"] == 0
            assert d_cal2["can_punctual_disambiguate"] is False
            assert r_empty.call_count == calls_before_cal + 1
        finally:
            AmazonJPConnector.rate_limit_delay = prev_delay


async def test_woocommerce_path_pagination_and_dynamic_next_link():
    import httpx
    import respx
    from pricehunter.connectors.ar_stores import WooCommerceConnector

    conn = WooCommerceConnector(
        {
            "slug": "gunpla_ar",
            "name": "Gunpla AR",
            "region": "AR",
            "currency": "ARS",
            "base_url": "https://gunpla.com.ar",
            "config_json": "{}",
        }
    )
    conn.rate_limit_delay = 0.0

    # Incluso si el usuario pega la URL de la página 2, normaliza a página 1 y preserva query params
    pasted = "https://gunpla.com.ar/product-category/gunpla/page/2/?orderby=price&product_tag=disponible&disponibles=1"
    assert (
        conn.build_path_paginated_url(pasted, 1)
        == "https://gunpla.com.ar/product-category/gunpla/?orderby=price&product_tag=disponible&disponibles=1"
    )
    assert (
        conn.build_path_paginated_url(pasted, 3)
        == "https://gunpla.com.ar/product-category/gunpla/page/3/?orderby=price&product_tag=disponible&disponibles=1"
    )

    p1_html = """
    <ul>
      <li class="product">
        <a class="woocommerce-LoopProduct-link" href="/producto/hg-aerial/">
          <h2 class="woocommerce-loop-product__title">HG 1/144 Gundam Aerial</h2>
        </a>
        <span class="price"><span class="amount">$62.000</span></span>
      </li>
    </ul>
    <nav class="woocommerce-pagination">
      <a class="next page-numbers" href="https://gunpla.com.ar/product-category/gunpla/page/2/?orderby=price&amp;product_tag=disponible&amp;disponibles=1">→</a>
    </nav>
    """
    p2_html = """
    <ul>
      <li class="product">
        <a class="woocommerce-LoopProduct-link" href="/producto/rg-epyon/">
          <h2 class="woocommerce-loop-product__title">RG 1/144 Gundam Epyon</h2>
        </a>
        <span class="price"><span class="amount">$148.000</span></span>
      </li>
    </ul>
    <nav class="woocommerce-pagination">
      <a class="next page-numbers" href="https://gunpla.com.ar/product-category/gunpla/page/3/?orderby=price&amp;product_tag=disponible&amp;disponibles=1">→</a>
    </nav>
    """
    p3_html = """
    <ul>
      <li class="product">
        <a class="woocommerce-LoopProduct-link" href="/producto/rg-sazabi/">
          <h2 class="woocommerce-loop-product__title">RG 1/144 MSN-04 Sazabi</h2>
        </a>
        <span class="price"><span class="amount">$165.000</span></span>
      </li>
    </ul>
    <nav class="woocommerce-pagination">
      <span class="page-numbers current">3</span>
    </nav>
    """

    with respx.mock(assert_all_called=False) as mock:
        r3 = mock.get(
            "https://gunpla.com.ar/product-category/gunpla/page/3/",
            params={"orderby": "price", "product_tag": "disponible", "disponibles": "1"},
        ).mock(return_value=httpx.Response(200, text=p3_html))
        r2 = mock.get(
            "https://gunpla.com.ar/product-category/gunpla/page/2/",
            params={"orderby": "price", "product_tag": "disponible", "disponibles": "1"},
        ).mock(return_value=httpx.Response(200, text=p2_html))
        r1 = mock.get(
            "https://gunpla.com.ar/product-category/gunpla/",
            params={"orderby": "price", "product_tag": "disponible", "disponibles": "1"},
        ).mock(return_value=httpx.Response(200, text=p1_html))

        async with httpx.AsyncClient() as client:
            items, pages = await conn.fetch_catalog(client, catalog_url=pasted, max_pages=6)

    assert pages == 3
    assert len(items) == 3
    assert r1.call_count == 1 and r2.call_count == 1 and r3.call_count == 1
    assert [it.title for it in items] == [
        "HG 1/144 Gundam Aerial",
        "RG 1/144 Gundam Epyon",
        "RG 1/144 MSN-04 Sazabi",
    ]


def test_market_index_canonical_dedup_relink_and_delta_history(tmp_path: Path):
    from pricehunter.db.database import Database, utcnow_iso
    from pricehunter.db.models import RawListing
    from pricehunter.db.seed import seed_initial_data
    from pricehunter.services.market_index import MarketIndexService, canonicalize_title

    # 1. Mismos kits nombrados distinto -> misma clave canónica
    k1, _, _, _ = canonicalize_title("Bandai RG 1/144 OZ-13MS Gundam Epyon Original")
    k2, _, _, _ = canonicalize_title("Gundam Epyon RG #38 1/144 Model Kit (2655094)")
    assert k1 == k2 == "rg|epyon"

    s1, _, _, _ = canonicalize_title("RG 1/144 MSN-04 Sazabi Bandai Spirits")
    s2, _, _, _ = canonicalize_title("1/144 RG Sazabi Nuevo")
    s_ff, _, _, _ = canonicalize_title("RG 1/144 MSN-04FF Sazabi (Fukuoka Side-F)")
    assert s1 == s2 == "rg|sazabi"
    assert s_ff != s1 and "msn-04ff" in s_ff

    a1, _, _, _ = canonicalize_title("HG 1/144 XVX-016 Gundam Aerial (The Witch from Mercury)")
    a2, _, _, _ = canonicalize_title("Bandai HG Gundam Aerial 1/144")
    a_reb, _, _, _ = canonicalize_title("HG 1/144 Gundam Aerial Rebuild")
    assert a1 == a2 == "hg|aerial"
    assert a_reb != a1 and "rebuild" in a_reb

    t1, _, _, _ = canonicalize_title("RG 1/144 Tallgeese EW")
    t2, _, _, _ = canonicalize_title("Bandai RG Tallgeese Endless Waltz 1/144")
    t3, _, _, _ = canonicalize_title("RG 1/144 Tallgeese III")
    assert t1 == t2 == "rg|ew|tallgeese"
    assert t3 != t1

    # Grados distintos nunca se mezclan
    assert canonicalize_title("RG 1/144 Gundam Epyon")[0] != canonicalize_title("MG 1/100 Gundam Epyon")[0]

    # 2. Ingesta multi-tienda + delta-snapshots + auto-fusión al identificar una publi ambigua con Visión
    with _make_client(tmp_path) as client:
        app_db = client.app.state.db
        mkt = MarketIndexService(app_db)
        with app_db.connect() as conn:
            conn.execute("UPDATE stores SET enabled = 1 WHERE slug IN ('gemu_ar', 'gunpla_ar', 'mercadolibre_ar')")
            gemu = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gemu_ar'").fetchone())
            gunpla = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gunpla_ar'").fetchone())
            ml = dict(conn.execute("SELECT * FROM stores WHERE slug = 'mercadolibre_ar'").fetchone())

        r_gemu = mkt.ingest_store_items(
            gemu,
            [
                RawListing(
                    external_id="g1",
                    title="Bandai RG 1/144 Gundam Epyon Original",
                    url="https://gemu.com.ar/epyon",
                    price_original=160000,
                    currency="ARS",
                    in_stock=True,
                ),
                RawListing(
                    external_id="g_decal",
                    title="Water Slide Decal RG Epyon",
                    url="https://gemu.com.ar/decal",
                    price_original=12000,
                    currency="ARS",
                    in_stock=True,
                ),
            ],
        )
        assert r_gemu["upserted"] == 2 and r_gemu["snapshots"] == 2

        # Misma corrida al mismo precio -> 0 snapshots duplicados (delta storage)
        r_gemu_same = mkt.ingest_store_items(
            gemu,
            [
                RawListing(
                    external_id="g1",
                    title="Bandai RG 1/144 Gundam Epyon Original",
                    url="https://gemu.com.ar/epyon",
                    price_original=160000,
                    currency="ARS",
                    in_stock=True,
                ),
            ],
        )
        assert r_gemu_same["snapshots"] == 0

        # Baja de precio en Gemu ($160k -> $136k, -15%) -> genera 1 snapshot nuevo y guarda prev_price_ars
        r_gemu_drop = mkt.ingest_store_items(
            gemu,
            [
                RawListing(
                    external_id="g1",
                    title="Bandai RG 1/144 Gundam Epyon Original",
                    url="https://gemu.com.ar/epyon",
                    price_original=136000,
                    currency="ARS",
                    in_stock=True,
                ),
            ],
        )
        assert r_gemu_drop["snapshots"] == 1

        # Gunpla AR lo nombra distinto ("Gundam Epyon RG #38") -> se agrupa en el MISMO modelo canónico
        mkt.ingest_store_items(
            gunpla,
            [
                RawListing(
                    external_id="gp1",
                    title="Gundam Epyon RG #38 1/144",
                    url="https://gunpla.com.ar/epyon",
                    price_original=145000,
                    currency="ARS",
                    in_stock=True,
                ),
            ],
        )

        # ML tiene una publicación ambigua sin grado -> inicialmente queda en otra clave, pero relink_identity la FUSIONA
        mkt.ingest_store_items(
            ml,
            [
                RawListing(
                    external_id="MLA_EPY",
                    title="Figura Gundam Mobile Suit - Gundam Epyon (2655094) - Bandai",
                    url="https://ml/MLA_EPY",
                    price_original=210000,
                    currency="ARS",
                    in_stock=True,
                ),
            ],
        )
        relinked = mkt.relink_identity(
            "mercadolibre_ar",
            "MLA_EPY",
            identified_name="RG 1/144 Gundam Epyon",
            identified_grade="RG",
            is_valid=True,
        )
        assert relinked == 1

        # Verificar API /api/market: los 3 locales (Gemu, Gunpla AR, ML) aparecen UNIFICADOS en 1 solo modelo (y el decal filtrado)
        res_mkt = client.get("/api/market", params={"q": "epyon"})
        assert res_mkt.status_code == 200
        body = res_mkt.json()
        assert body["filtered_models"] == 1
        epyon_group = body["items"][0]
        assert epyon_group["canonical_key"] == "rg|epyon"
        assert epyon_group["stores_count"] == 3
        assert epyon_group["best_ar"]["price_ars_base"] == 136000.0
        assert epyon_group["best_drop_pct"] == 15.0

        # Verificar historial delta en /api/market/history
        res_h = client.get("/api/market/history", params={"key": "rg|epyon"})
        assert res_h.status_code == 200
        hdata = res_h.json()
        assert len(hdata["offers"]) == 3
        assert len(hdata["history"]) == 4  # 2 de Gemu (alta + baja), 1 de Gunpla, 1 de ML
