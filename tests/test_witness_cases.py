"""Pruebas de los 7 casos testigo reales de arbitraje Gunpla JP <-> AR y deduplicación de alertas."""

from __future__ import annotations

from pathlib import Path

from pricehunter.db.database import Database, utcnow_iso
from pricehunter.db.seed import seed_initial_data
from pricehunter.services.alert_engine import AlertEngine
from pricehunter.services.landed_cost import calculate_landed_cost


def _setup_db(tmp_path: Path) -> tuple[Database, dict]:
    db = Database(tmp_path / "test_witness.db")
    seed_initial_data(db)
    # Cotización aproximada a la del relevamiento manual del usuario (¥1 ≈ $10.847 ARS)
    fx = db.save_fx(
        jpy_per_usd=150.0,
        ars_per_usd_official=1500.0,
        ars_per_usd_mep=1627.05,
        ars_per_usd_card=1950.0,
        source="test_witness",
    )
    return db, fx


def _insert_listing(
    db: Database,
    fx: dict,
    *,
    kit_name_part: str,
    store_slug: str,
    external_id: str,
    title: str,
    price: float,
    seller_name: str,
    seller_type: str = "official_shop",
) -> tuple[int, int]:
    landed_cfg = db.get_setting("landed_cost")
    with db.connect() as conn:
        kit = dict(conn.execute("SELECT * FROM kits WHERE name LIKE ?", (f"%{kit_name_part}%",)).fetchone())
        conn.execute("UPDATE stores SET enabled = 1 WHERE slug = ?", (store_slug,))
        store = dict(conn.execute("SELECT * FROM stores WHERE slug = ?", (store_slug,)).fetchone())
        bd = calculate_landed_cost(
            price_original=price,
            currency=store["currency"],
            region=store["region"],
            box_tier=kit["box_tier"],
            fx=fx,
            landed_cfg=landed_cfg,
            store_adapter=store["adapter"],
            supports_free_shipping=bool(store["supports_free_shipping"]),
        )
        now = utcnow_iso()
        cur = conn.execute(
            """
            INSERT INTO listings (
                kit_id, store_id, external_id, url, proxy_url, title,
                seller_name, seller_type, condition, in_stock, image_url,
                price_original, currency, price_ars_base, price_ars_landed,
                is_valid_match, is_authentic_bandai, ai_confidence, ai_reason,
                ai_hash, first_seen_at, last_seen_at, is_active
            ) VALUES (?, ?, ?, ?, '', ?, ?, ?, 'new_unbuilt', 1, '', ?, ?, ?, ?, 1, 1, 0.95, 'test', ?, ?, ?, 1)
            """,
            (
                kit["id"],
                store["id"],
                external_id,
                f"https://example.com/{external_id}",
                title,
                seller_name,
                seller_type,
                price,
                store["currency"],
                bd.price_ars_base,
                bd.price_ars_landed,
                external_id,
                now,
                now,
            ),
        )
        return int(kit["id"]), int(cur.lastrowid)


def test_case_1_sazabi_fukuoka_local_beats_import(tmp_path: Path):
    """RG MSN-04FF Sazabi Fukuoka: ¥9.200 en Suruga-ya JP vs $98.855 en tienda AR -> Conviene Local."""
    db, fx = _setup_db(tmp_path)
    kit_id, _ = _insert_listing(
        db, fx,
        kit_name_part="MSN-04FF",
        store_slug="surugaya_jp",
        external_id="sazabi_ff_jp",
        title="RG 1/144 MSN-04FF サザビー",
        price=9200,
        seller_name="Suruga-ya JP",
    )
    _insert_listing(
        db, fx,
        kit_name_part="MSN-04FF",
        store_slug="gunpla_ar",
        external_id="sazabi_ff_ar",
        title="RG 1/144 MSN-04FF Sazabi Fukuoka",
        price=98855,
        seller_name="Gunpla Argentina",
    )
    _insert_listing(
        db, fx,
        kit_name_part="MSN-04FF",
        store_slug="toyz_ar",
        external_id="sazabi_ff_ar_caro",
        title="RG 1/144 MSN-04FF Sazabi Fukuoka",
        price=125000,
        seller_name="Toyz AR",
    )
    _insert_listing(
        db, fx,
        kit_name_part="MSN-04FF",
        store_slug="mercadolibre_ar",
        external_id="sazabi_ff_ml",
        title="RG MSN-04FF Sazabi",
        price=255000,
        seller_name="Revendedor ML",
        seller_type="private_reseller",
    )

    alerts = AlertEngine(db).evaluate_kit(kit_id)
    local_alerts = [a for a in alerts if a["alert_type"] == "local_beats_import"]
    # Solo debe alertar la tienda local más barata ($98.855), no la más cara ($125.000)
    assert len(local_alerts) == 1
    assert local_alerts[0]["severity"] == "hot"
    assert local_alerts[0]["price_ars_base"] == 98855


def test_case_2_tallgeese_official_shop_vs_ar(tmp_path: Path):
    """RG Tallgeese EW: Mandarake dentro de Mercari JP a ¥3.080 vs AR $135k-$225k."""
    db, fx = _setup_db(tmp_path)
    kit_id, _ = _insert_listing(
        db, fx,
        kit_name_part="Tallgeese",
        store_slug="mercari_jp",
        external_id="tall_mercari_mandarake",
        title="RG 1/144 トールギス EW 未組立",
        price=3080,
        seller_name="まんだらけ Mandarake",
        seller_type="official_shop",
    )
    _insert_listing(
        db, fx,
        kit_name_part="Tallgeese",
        store_slug="gunpla_ar",
        external_id="tall_ar1",
        title="RG Tallgeese EW",
        price=135000,
        seller_name="Tienda AR",
    )
    _insert_listing(
        db, fx,
        kit_name_part="Tallgeese",
        store_slug="mercadolibre_ar",
        external_id="tall_ml",
        title="RG Tallgeese EW",
        price=225000,
        seller_name="Vendedor ML",
        seller_type="private_reseller",
    )

    alerts = AlertEngine(db).evaluate_kit(kit_id)
    types = {a["alert_type"] for a in alerts}
    assert "deal_vs_ar" in types
    deal = next(a for a in alerts if a["alert_type"] == "deal_vs_ar")
    assert deal["seller_type"] == "official_shop"
    assert deal["savings_pct"] >= 35.0


def test_case_3_immortal_justice_msrp_liquidation(tmp_path: Path):
    """HGCE Immortal Justice: ¥1.400 vs MSRP ¥2.640 (-47%) -> liquidación MSRP hot + ahorro neto vs AR."""
    db, fx = _setup_db(tmp_path)
    kit_id, _ = _insert_listing(
        db, fx,
        kit_name_part="Immortal Justice",
        store_slug="mercari_jp",
        external_id="ij_surugaya_mercari",
        title="HG 1/144 イモータルジャスティスガンダム 未組立",
        price=1400,
        seller_name="駿河屋 Mercari Shops",
        seller_type="official_shop",
    )
    _insert_listing(
        db, fx,
        kit_name_part="Immortal Justice",
        store_slug="mercadolibre_ar",
        external_id="ij_ar",
        title="HGCE Immortal Justice Gundam",
        price=120000,
        seller_name="ML AR",
    )

    alerts = AlertEngine(db).evaluate_kit(kit_id)
    types = {a["alert_type"] for a in alerts}
    assert "msrp_drop" in types
    assert "deal_vs_ar" in types
    msrp_alert = next(a for a in alerts if a["alert_type"] == "msrp_drop")
    assert msrp_alert["severity"] == "hot"
    assert msrp_alert["savings_pct"] >= 45.0


def test_case_4_sinanju_stein_amazon_jp_vs_ar(tmp_path: Path):
    """HGUC Sinanju Stein Narrative: Amazon JP ¥2.133 vs AR $120k (con envío real incluido)."""
    db, fx = _setup_db(tmp_path)
    kit_id, _ = _insert_listing(
        db, fx,
        kit_name_part="Sinanju Stein",
        store_slug="amazon_jp",
        external_id="B07FT613X6",
        title="HGUC 1/144 Sinanju Stein Narrative Ver.",
        price=2133,
        seller_name="Amazon.co.jp",
        seller_type="retail_store",
    )
    _insert_listing(
        db, fx,
        kit_name_part="Sinanju Stein",
        store_slug="gunpla_ar",
        external_id="sinanju_ar",
        title="HGUC Sinanju Stein Narrative",
        price=125000,
        seller_name="Tienda AR",
    )

    alerts = AlertEngine(db).evaluate_kit(kit_id)
    assert any(a["alert_type"] == "deal_vs_ar" for a in alerts)


def test_case_5_and_6_epyon_and_sazabi_jp_arbitrage(tmp_path: Path):
    """RG Epyon (JDirect ¥3.460 vs Mercari ¥5.680) y RG Sazabi (Suruga-ya ¥6.600 vs Mercari ¥10.100)."""
    db, fx = _setup_db(tmp_path)
    epyon_id, _ = _insert_listing(
        db, fx,
        kit_name_part="Epyon",
        store_slug="jdirect_shopping",
        external_id="epyon_jd",
        title="RG 1/144 ガンダムエピオン",
        price=3460,
        seller_name="Hobby Shop JP",
        seller_type="retail_store",
    )
    _insert_listing(
        db, fx,
        kit_name_part="Epyon",
        store_slug="mercari_jp",
        external_id="epyon_mc",
        title="RG 1/144 ガンダムエピオン",
        price=5680,
        seller_name="Revendedor JP",
        seller_type="private_reseller",
    )
    epyon_alerts = AlertEngine(db).evaluate_kit(epyon_id)
    assert any(a["alert_type"] == "jp_arbitrage" for a in epyon_alerts)

    sazabi_id, _ = _insert_listing(
        db, fx,
        kit_name_part="Estándar",
        store_slug="surugaya_jp",
        external_id="saz_sg",
        title="RG 1/144 サザビー",
        price=6600,
        seller_name="Suruga-ya JP",
    )
    _insert_listing(
        db, fx,
        kit_name_part="Estándar",
        store_slug="mercari_jp",
        external_id="saz_mc",
        title="RG 1/144 サザビー",
        price=10100,
        seller_name="Revendedor Mercari",
        seller_type="private_reseller",
    )
    saz_alerts = AlertEngine(db).evaluate_kit(sazabi_id)
    assert any(a["alert_type"] == "jp_arbitrage" for a in saz_alerts)


def test_case_7_god_gundam_and_alert_deduplication(tmp_path: Path):
    """RG God Gundam: con envío/aduana real vs AR + verificación de cooldown antispam y re-alerta al bajar."""
    db, fx = _setup_db(tmp_path)
    kit_id, jp_listing_id = _insert_listing(
        db, fx,
        kit_name_part="God Gundam",
        store_slug="surugaya_jp",
        external_id="god_sg",
        title="RG 1/144 ゴッドガンダム",
        price=4500,
        seller_name="Suruga-ya Outlet",
    )
    _insert_listing(
        db, fx,
        kit_name_part="God Gundam",
        store_slug="gunpla_ar",
        external_id="god_ar",
        title="RG 1/144 God Gundam",
        price=140000,
        seller_name="Gunpla Argentina",
    )

    engine = AlertEngine(db)
    first = engine.evaluate_kit(kit_id)
    # Con costos reales de envío/aduana, $140k AR compite con importar ¥4500 -> dispara local_beats_import
    assert any(a["alert_type"] == "local_beats_import" for a in first)

    # Segunda evaluación inmediata con el mismo precio -> 0 alertas duplicadas
    second = engine.evaluate_kit(kit_id)
    assert second == []

    # Si Japón liquida a ¥2.500 (fuerte baja debajo de MSRP y vs AR) -> vuelve a alertar
    with db.connect() as conn:
        conn.execute(
            "UPDATE listings SET price_ars_landed = 85000, price_original = 2500 WHERE id = ?",
            (jp_listing_id,),
        )
    third = engine.evaluate_kit(kit_id)
    assert any(a["alert_type"] in ("msrp_drop", "deal_vs_ar") for a in third)


def test_case_8_mandarake_multiple_branches_same_price_emits_single_alert(tmp_path: Path):
    """3 sucursales de Mandarake con Sinanju Stein a ¥2.000 emiten 1 sola alerta msrp_drop (no 3 duplicadas)."""
    db, fx = _setup_db(tmp_path)
    kit_id = 0
    for branch_id, branch_name in (("md_nakano", "Mandarake Nakano"), ("md_sahra", "Mandarake Sahra"), ("md_kokura", "Mandarake Kokura")):
        kit_id, _ = _insert_listing(
            db,
            fx,
            kit_name_part="Sinanju Stein",
            store_slug="mandarake",
            external_id=branch_id,
            title="HGUC 1/144 Sinanju Stein (Narrative Ver.)",
            price=2000,
            seller_name=branch_name,
        )

    engine = AlertEngine(db)
    alerts = engine.evaluate_kit(kit_id)
    msrp_alerts = [a for a in alerts if a["alert_type"] == "msrp_drop"]
    assert len(msrp_alerts) == 1

