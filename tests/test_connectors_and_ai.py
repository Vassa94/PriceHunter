"""Pruebas de conectores JP/AR, parseo de precios, anti-bot, heurística y caché de IA."""

from __future__ import annotations

import json
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest

from pricehunter.connectors.ar_stores import (
    GenericJsonLdConnector,
    MercadoLibreARConnector,
    ShopifyConnector,
    TiendanubeConnector,
    WooCommerceConnector,
)
from pricehunter.connectors.base import (
    ConnectorBlockedError,
    build_proxy_url,
    check_not_blocked,
    parse_ars_price,
    parse_jpy_price,
)
from pricehunter.connectors.jp_stores import (
    AmazonJPConnector,
    JDirectShoppingConnector,
    MandarakeConnector,
    MercariJPConnector,
    SurugayaJPConnector,
)
from pricehunter.db.database import Database
from pricehunter.db.models import ListingEvaluation, RawListing
from pricehunter.db.seed import seed_initial_data
from pricehunter.services.ai_classifier import AIClassifier, heuristic_evaluate


def test_price_parsers():
    assert parse_jpy_price("¥9,200") == 9200.0
    assert parse_jpy_price("3,080円 (税込)") == 3080.0
    assert parse_jpy_price("JPY 2133") == 2133.0
    assert parse_ars_price("$ 98.855") == 98855.0
    assert parse_ars_price("$135.000,50") == 135000.5
    assert parse_ars_price("250000") == 250000.0


def test_proxy_url_and_antibot():
    assert "jpfans.com" in build_proxy_url("https://jp.mercari.com/item/m123", "JPFans")
    assert "buyee.jp" in build_proxy_url("https://jp.mercari.com/item/m123", "Buyee")
    with pytest.raises(ConnectorBlockedError):
        check_not_blocked("<html>Robot Check - Enter the characters</html>", 200)
    with pytest.raises(ConnectorBlockedError):
        check_not_blocked("ok", 429)


def test_jp_connectors_html_parsing():
    # Suruga-ya JP
    sg = SurugayaJPConnector({"slug": "surugaya_jp", "name": "Suruga-ya", "region": "JP", "currency": "JPY", "base_url": "https://www.suruga-ya.jp"})
    sg_html = """
    <div class="item_box">
      <p class="title"><a href="/product/detail/603099999">RG 1/144 サザビー 未組立</a></p>
      <div class="price_teika"><strong>￥6,600</strong></div>
      <img src="/img/sazabi.jpg" />
    </div>
    """
    sg_items = sg.parse_html(sg_html)
    assert len(sg_items) == 1
    assert sg_items[0].price_original == 6600.0
    assert sg_items[0].seller_type == "official_shop"
    assert "jpfans.com" in sg_items[0].proxy_url

    # Mercari JP (__NEXT_DATA__ con Mandarake oficial + particular + filtro official_sellers_only)
    mc_payload = {
        "props": {
            "items": [
                {"id": "shops_abc1", "name": "RG 1/144 トールギス EW 未組立", "price": 3080, "shopName": "まんだらけ Mandarake", "status": "on_sale"},
                {"id": "m9999", "name": "RG 1/144 トールギス EW", "price": 6800, "sellerName": "taro123", "status": "on_sale"},
            ]
        }
    }
    mc_html = f'<script id="__NEXT_DATA__" type="application/json">{json.dumps(mc_payload)}</script>'
    mc_all = MercariJPConnector({"slug": "mercari_jp", "name": "Mercari", "region": "JP", "currency": "JPY", "base_url": "https://jp.mercari.com", "official_sellers_only": 0})
    items_all = mc_all.parse_html(mc_html)
    assert len(items_all) == 2
    assert items_all[0].seller_type == "official_shop"
    assert items_all[1].seller_type == "private_reseller"

    mc_only = MercariJPConnector({"slug": "mercari_jp", "name": "Mercari", "region": "JP", "currency": "JPY", "base_url": "https://jp.mercari.com", "official_sellers_only": 1})
    items_only = mc_only.parse_html(mc_html)
    assert len(items_only) == 1
    assert items_only[0].price_original == 3080.0

    # JDirectItems Shopping
    jd = JDirectShoppingConnector({"slug": "jdirect_shopping", "name": "JDirect", "region": "JP", "currency": "JPY", "base_url": "https://shopping.yahoo.co.jp"})
    jd_items = jd.parse_html('<li class="LoopList__item"><a href="https://store.shopping.yahoo.co.jp/shop/epyon.html">RG 1/144 ガンダムエピオン</a><span class="elPriceValue">3,460円</span></li>')
    assert len(jd_items) == 1 and jd_items[0].price_original == 3460.0

    # Amazon JP
    az = AmazonJPConnector({"slug": "amazon_jp", "name": "Amazon JP", "region": "JP", "currency": "JPY", "base_url": "https://www.amazon.co.jp"})
    az_items = az.parse_html('<div data-component-type="s-search-result" data-asin="B07FT613X6"><h2><a href="/dp/B07FT613X6">HGUC 1/144 Sinanju Stein Narrative</a></h2><span class="a-price"><span class="a-offscreen">¥2,133</span></span></div>')
    assert len(az_items) == 1 and az_items[0].external_id == "B07FT613X6" and az_items[0].price_original == 2133.0

    # Mandarake
    md = MandarakeConnector({"slug": "mandarake", "name": "Mandarake", "region": "JP", "currency": "JPY", "base_url": "https://order.mandarake.co.jp"})
    md_items = md.parse_html('<div class="block"><div class="title"><a href="/order/detailPage/item?itemCode=1">RG God Gundam</a></div><div class="price"><p>4,500 yen</p></div><div class="shop">Nakano</div></div>')
    assert len(md_items) == 1 and md_items[0].price_original == 4500.0

    # HLJ stock real vs Backorder (HLJ devuelve is_in_stock=True incluso en backorder)
    from pricehunter.connectors.jp_stores import HLJConnector
    assert HLJConnector.is_live_item_in_stock({
        "is_in_stock": True,
        "virtual_inventory": "0",
        "availability": "Backordered",
        "stockStatusCode": "backorder",
        "delivery_explanation_text": "Temporarily out of stock.",
    }) is False
    assert HLJConnector.is_live_item_in_stock({
        "is_in_stock": True,
        "virtual_inventory": "5",
        "availability": "In Stock",
        "stockStatusCode": "instock",
        "delivery_explanation_text": "Usually ships within 1-2 business days.",
    }) is True


def test_ar_connectors_parsing():
    # Mercado Libre API JSON + Apify karamelo JSON
    ml = MercadoLibreARConnector({"slug": "mercadolibre_ar", "name": "ML AR", "region": "AR", "currency": "ARS", "base_url": "https://www.mercadolibre.com.ar"})
    ml_items = ml.parse_api_json({"results": [{"id": "MLA123", "title": "RG MSN-04FF Sazabi", "price": 250000, "currency_id": "ARS", "permalink": "https://articulo.mercadolibre.com.ar/MLA123", "condition": "new"}]})
    assert len(ml_items) == 1 and ml_items[0].price_original == 250000.0
    apify_items = ml.parse_apify_items([
        {
            "idPublicacion": "MLA3650354750",
            "articuloTitulo": "RG 1/144 RX-78-2 Ver. 2.0 Bandai",
            "nuevoPrecio": "165000",
            "Moneda": "ARS",
            "zProductoLink": "https://articulo.mercadolibre.com.ar/MLA-3650354750",
            "Vendedor": "BANDAI por Joincon Tienda oficial",
            "esTiendaOficial": True,
            "enStock": True,
            "esCompraInternacional": False,
            "imgDireccion": "https://http2.mlstatic.com/img.webp",
        },
        {
            "idPublicacion": "MLA999999",
            "articuloTitulo": "RG 1/144 RX-78-2 Internacional",
            "nuevoPrecio": "120000",
            "Moneda": "ARS",
            "esCompraInternacional": True,
            "enStock": True,
        },
    ])
    assert len(apify_items) == 1 and apify_items[0].price_original == 165000.0 and apify_items[0].seller_type == "official_shop" and apify_items[0].image_url.startswith("https://")

    # Tiendanube HTML
    tn = TiendanubeConnector({"slug": "toyz_ar", "name": "Toyz AR", "region": "AR", "currency": "ARS", "base_url": "https://www.toyz.com.ar"})
    tn_items = tn.parse_html('<div class="js-item-product" data-product-id="42"><a class="item-link" href="/productos/rg-god-gundam/">RG 1/144 God Gundam</a><span class="js-price-display">$115.000</span></div>')
    assert len(tn_items) == 1 and tn_items[0].price_original == 115000.0

    # WooCommerce Store API JSON
    wc = WooCommerceConnector({"slug": "gunpla_ar", "name": "Gunpla AR", "region": "AR", "currency": "ARS", "base_url": "https://gunpla.com.ar"})
    wc_items = wc.parse_store_api([{"id": 7, "name": "RG 1/144 MSN-04FF Sazabi", "permalink": "https://gunpla.com.ar/producto/sazabi-ff/", "prices": {"price": "9885500", "currency_minor_unit": 2}, "is_in_stock": True}])
    assert len(wc_items) == 1 and wc_items[0].price_original == 98855.0

    # Shopify JSON
    sh = ShopifyConnector({"slug": "shop_ar", "name": "Shop AR", "region": "AR", "currency": "ARS", "base_url": "https://shop.example.com.ar"})
    sh_items = sh.parse_suggest_json({"resources": {"results": {"products": [{"id": 9, "title": "RG Epyon", "price": "140000.00", "url": "/products/rg-epyon", "available": True}]}}})
    assert len(sh_items) == 1 and sh_items[0].price_original == 140000.0

    # Generic JSON-LD
    gj = GenericJsonLdConnector({"slug": "gundamstore_ar", "name": "Gundam Store AR", "region": "AR", "currency": "ARS", "base_url": "https://www.gundamstoreargentina.com"})
    gj_html = '<script type="application/ld+json">{"@type":"Product","name":"RG 1/144 God Gundam","url":"/p/god","offers":{"price":"118000","availability":"https://schema.org/InStock"}}</script>'
    gj_items = gj.parse_html(gj_html)
    assert len(gj_items) == 1 and gj_items[0].price_original == 118000.0


def test_ai_classifier_heuristics_cache_and_mock_gemini(tmp_path: Path):
    db = Database(tmp_path / "ai.db")
    seed_initial_data(db)
    with db.connect() as conn:
        kit_sazabi = dict(conn.execute("SELECT * FROM kits WHERE name LIKE '%Estándar%'").fetchone())

    # 1. Heurística rechaza variante Fukuoka, bootleg Daban, kit armado y decals
    bad_listings = [
        RawListing(external_id="1", title="RG 1/144 MSN-04FF Sazabi Fukuoka", url="https://x/1", price_original=9200, currency="JPY"),
        RawListing(external_id="2", title="Daban RG 1/144 Sazabi Bootleg", url="https://x/2", price_original=2500, currency="JPY"),
        RawListing(external_id="3", title="RG 1/144 サザビー 組立済 完成品", url="https://x/3", price_original=3000, currency="JPY"),
        RawListing(external_id="4", title="RG 1/144 サザビー 水転写デカール", url="https://x/4", price_original=500, currency="JPY"),
    ]
    for bad in bad_listings:
        ev = heuristic_evaluate(kit_sazabi, bad, "JP")
        assert ev.is_match is False

    good = RawListing(external_id="5", title="RG 1/144 サザビー 未組立", url="https://x/5", price_original=6600, currency="JPY", seller_name="駿河屋")
    ev_good = heuristic_evaluate(kit_sazabi, good, "JP")
    assert ev_good.is_match is True and ev_good.is_authentic_bandai is True

    # 2. Gemini batch compacto mockeado + verificación de caché SQLite (segunda llamada no consume cuota)
    db.set_setting("ai", {"enabled": True, "api_key": "fake-key-for-test", "model": "gemini-4-hydrogen"})
    fake_interaction = MagicMock()
    fake_interaction.usage = MagicMock(total_tokens=140)
    fake_interaction.output_text = json.dumps(
        {
            "v": [
                {
                    "i": 0,
                    "m": True,
                    "b": True,
                    "c": "new_unbuilt",
                    "s": "official_shop",
                    "r": "RG Sazabi Bandai original sin armar",
                }
            ]
        }
    )
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = fake_interaction

    classifier = AIClassifier(db)
    with patch("google.genai.Client", return_value=fake_client):
        res1 = classifier.evaluate_batch(kit_sazabi, "surugaya_jp", "JP", [good])
        assert len(res1) == 1 and res1[0][1].confidence == 0.95
        assert classifier.calls_made_in_run == 1
        assert classifier.tokens_used_in_run == 140

        # Segunda ejecución con el mismo listado: debe resolver desde ai_cache sin volver a llamar a Gemini
        res2 = classifier.evaluate_batch(kit_sazabi, "surugaya_jp", "JP", [good])
        assert len(res2) == 1 and res2[0][1].confidence == 0.95
        assert fake_client.interactions.create.call_count == 1


def test_query_optimizer_cache_and_cross_store_token_savings(tmp_path: Path):
    db = Database(tmp_path / "opt.db")
    seed_initial_data(db)
    db.set_setting("ai", {"enabled": True, "api_key": "fake-key", "model": "gemini-4-hydrogen", "only_ambiguous_to_ai": True})

    fake_plan_resp = MagicMock()
    fake_plan_resp.usage = MagicMock(total_tokens=110)
    fake_plan_resp.output_text = json.dumps(
        {
            "official_name": "RG 1/144 Hi-Nu Gundam",
            "mold_year": 2021,
            "selection_reason": "Molde RG moderno más recomendado por la comunidad",
            "query_jp": "RG 1/144 Hi-νガンダム",
            "query_en": "RG 1/144 Hi-Nu Gundam",
            "query_ar": "RG Hi-Nu Gundam",
            "grade": "RG",
            "scale": "1/144",
            "box_tier": "large",
            "required_keywords": ["hi-nu", "rg"],
            "excluded_keywords": ["mg", "decal", "hyper mega"],
        }
    )
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = fake_plan_resp

    clf = AIClassifier(db)
    with patch("google.genai.Client", return_value=fake_client):
        p1, src1 = clf.optimize_search_queries("RG Hi-Nu Gundam")
        p2, src2 = clf.optimize_search_queries("  rg hi-nu gundam ")
    assert p1.query_jp == "RG 1/144 Hi-νガンダム"
    assert p1.query_ar == "RG Hi-Nu Gundam"
    assert src2.startswith("cache:")
    assert fake_client.interactions.create.call_count == 1

    # Verificar ahorro de tokens: rechazos obvios y variantes distintas (ej. Zaku GQ vs HGUC Revive) -> 0 llamadas a IA
    kit_zaku = {"id": 2, "name": "HGUC 1/144 MS-06S Zaku II (Revive)", "required_keywords": ["hg", "zaku"], "excluded_keywords": ["mg"], "queries_jp": []}
    trusted_store = {"slug": "toyz_ar", "region": "AR", "trust_level": "specialized"}
    zaku_gq = RawListing(external_id="gq1", title="Char's Zaku II MS-06S GQ HG 1/144 Bandai Gunpla Model Kit", url="https://toyz.com.ar/gq1", price_original=110000, currency="ARS", seller_type="official_shop")
    fake_client2 = MagicMock()
    with patch("google.genai.Client", return_value=fake_client2):
        out = clf.evaluate_kit_cross_store(kit_zaku, [(trusted_store, zaku_gq)])
    assert out[0][2].is_match is False
    assert "gq" in out[0][2].reason.lower()
    assert fake_client2.interactions.create.call_count == 0


def test_bandai_msrp_html_parser_and_ai_503_circuit_breaker(tmp_path: Path):
    from pricehunter.services.bandai_msrp import parse_bandai_item_html

    html = "<html><title>RG 1/144 Hi-νガンダム｜バンダイ ホビーサイト</title><body><h1>RG 1/144 Hi-νガンダム</h1><p>4,950円(税10%込) 2021年09月発売</p></body></html>"
    parsed = parse_bandai_item_html(html, url="https://bandai-hobby.net/item/01_3581/")
    assert parsed is not None
    assert parsed["msrp_jpy"] == 4950
    assert parsed["mold_year"] == 2021

    # Verificar que si todos los modelos devuelven 503, se abre el circuit breaker sin colgar
    db = Database(tmp_path / "ai_503.db")
    seed_initial_data(db)
    db.set_setting("ai", {"enabled": True, "api_key": "fake-key", "model": "gemini-4-hydrogen"})
    with db.connect() as conn:
        kit = dict(conn.execute("SELECT * FROM kits LIMIT 1").fetchone())

    failing_client = MagicMock()
    failing_client.interactions.create.side_effect = RuntimeError("503 Service Unavailable")
    clf = AIClassifier(db)
    item = RawListing(external_id="99", title="RG 1/144 MSN-04FF Sazabi", url="https://x/99", price_original=8580, currency="JPY")
    with patch("google.genai.Client", return_value=failing_client):
        out = clf.evaluate_batch(kit, "hlj", "JP", [item])
    assert len(out) == 1
    assert clf.circuit_open is True


async def test_mercadolibre_serpapi_parser_and_catalog_sweep_cache(tmp_path: Path):
    import httpx
    from pricehunter.services.scanner import ScanService

    ml = MercadoLibreARConnector(
        {
            "slug": "mercadolibre_ar",
            "name": "Mercado Libre AR",
            "region": "AR",
            "currency": "ARS",
            "base_url": "https://www.mercadolibre.com.ar",
            "config_json": json.dumps(
                {
                    "provider": "serpapi",
                    "serpapi_key": "fake-serp-key",
                    "sweep_mode": True,
                    "sweep_queries": ["bandai gunpla", "gundam model kit"],
                    "sweep_interval_hours": 12,
                }
            ),
        }
    )
    assert ml.get_provider() == "serpapi"
    assert ml.is_sweep_enabled() is True

    serp_payload = {
        "organic_results": [
            {
                "position": 1,
                "product_id": "MLA111222",
                "title": "Model Kit Bandai RG 1/144 God Gundam Gunpla Original",
                "link": "https://articulo.mercadolibre.com.ar/MLA-111222-rg-god-gundam",
                "thumbnail": "https://http2.mlstatic.com/god.webp",
                "price": {"current": 138500, "currency": "$"},
                "seller": {"name": "Tienda Oficial Hobby", "official": True},
                "shipping": {"free": True, "text": "Envío gratis"},
            },
            {
                "position": 2,
                "product_id": "MLA222333",
                "title": "MG 1/100 God Gundam Bandai",
                "link": "https://articulo.mercadolibre.com.ar/MLA-222333-mg-god-gundam",
                "price": {"current": 195000, "currency": "$"},
                "seller": {"name": "Particular"},
            },
            {
                "position": 3,
                "product_id": "MLA333444",
                "title": "RG 1/144 Tallgeese EW Bandai Compra Internacional",
                "link": "https://articulo.mercadolibre.com.ar/MLA-333444-tallgeese",
                "price": {"current": 95000, "currency": "$"},
                "shipping": {"text": "Envío internacional"},
            },
            {
                "position": 4,
                "product_id": "MLA444555",
                "title": "Bandai HGCE 1/144 Immortal Justice Gundam Nuevo",
                "link": "https://articulo.mercadolibre.com.ar/MLA-444555-immortal",
                "price": {"current": 89000, "currency": "$"},
                "seller": {"name": "Vendedor AR"},
            },
        ]
    }
    parsed = ml.parse_serpapi_items(serp_payload)
    # Excluye Compra Internacional -> quedan 3 items
    assert len(parsed) == 3
    assert parsed[0].price_original == 138500.0
    assert parsed[0].seller_type == "official_shop"
    assert parsed[0].image_url == "https://http2.mlstatic.com/god.webp"

    # Cruce local contra kits específicos (0 llamadas extra) y exclusión de grado MG al buscar RG
    kit_god = {"name": "RG 1/144 God Gundam", "grade": "RG", "required_keywords": ["god", "rg"]}
    hits_god = MercadoLibreARConnector.match_catalog_for_kit(parsed, kit_god, query_ar="God Gundam")
    assert len(hits_god) == 1
    assert hits_god[0].external_id == "MLA111222"

    kit_ij = {"name": "HGCE 1/144 Immortal Justice Gundam", "grade": "HG", "required_keywords": ["immortal", "justice"]}
    hits_ij = MercadoLibreARConnector.match_catalog_for_kit(parsed, kit_ij, query_ar="Immortal Justice")
    assert len(hits_ij) == 1
    assert hits_ij[0].external_id == "MLA444555"

    # Verificar caché SQLite en ScanService: 1ra pasada hace el barrido, 2da pasada reutiliza caché (0 llamadas HTTP)
    db = Database(tmp_path / "ml_sweep.db")
    seed_initial_data(db)
    with db.connect() as conn:
        conn.execute(
            "UPDATE stores SET enabled = 1, config_json = ? WHERE slug = 'mercadolibre_ar'",
            (
                json.dumps(
                    {
                        "provider": "serpapi",
                        "serpapi_key": "fake-serp-key",
                        "sweep_mode": True,
                        "sweep_queries": ["bandai gunpla", "gundam model kit"],
                        "sweep_interval_hours": 12,
                    }
                ),
            ),
        )
        ml_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'mercadolibre_ar'").fetchone())

    scanner = ScanService(db)
    call_counter = {"n": 0}

    async def _fake_sweep(self, client, sweep_queries=None, max_per_query=48):
        call_counter["n"] += 1
        return parsed

    with patch.object(MercadoLibreARConnector, "sweep_catalog", new=_fake_sweep):
        async with httpx.AsyncClient() as client:
            cat1, err1, from_cache1 = await scanner.get_or_refresh_ml_sweep(client, ml_store, "JPFans")
            cat2, err2, from_cache2 = await scanner.get_or_refresh_ml_sweep(client, ml_store, "JPFans")

    assert err1 is None and err2 is None
    assert len(cat1) == 3 and len(cat2) == 3
    assert from_cache1 is False
    assert from_cache2 is True
    assert call_counter["n"] == 1


def test_ai_classifier_multimodal_box_vision_tiebreaker(tmp_path: Path):
    """Cuando un título AR/ML omite RG/HG/escala (ej. 'Figura Gundam ... (2655094)'), Gemini Vision valida la caja."""
    db = Database(tmp_path / "vision.db")
    seed_initial_data(db)
    db.set_setting("ai", {"enabled": True, "api_key": "fake-key", "model": "gemini-4-hydrogen"})
    with db.connect() as conn:
        kit_epyon = dict(conn.execute("SELECT * FROM kits WHERE name LIKE '%Epyon%'").fetchone())

    ambiguous_ml = RawListing(
        external_id="MLA1956558894",
        title="Figura Gundam Mobile Suit - Gundam Epyon (2655094) - Bandai",
        url="https://www.mercadolibre.com.ar/figura-gundam-mobile-suit-gundam-epyon-2655094-bandai/p/MLA36924400",
        price_original=210600,
        currency="ARS",
        seller_name="CROSSOVER COMICS",
        image_url="https://http2.mlstatic.com/D_NQ_NP_epyon_box.jpg",
    )

    text_resp = MagicMock()
    text_resp.usage = MagicMock(total_tokens=95)
    text_resp.output_text = json.dumps(
        {
            "v": [
                {
                    "i": 0,
                    "m": False,
                    "b": True,
                    "c": "new_unbuilt",
                    "s": "retail_store",
                    "r": "No especifica grado RG ni escala 1/144",
                    "img": True,
                }
            ]
        }
    )
    vision_resp = MagicMock()
    vision_resp.usage = MagicMock(total_tokens=210)
    vision_resp.output_text = json.dumps(
        {
            "m": True,
            "b": True,
            "c": "new_unbuilt",
            "r": "Caja RG 1/144 Gundam Epyon Bandai Namco original",
        }
    )

    fake_client = MagicMock()
    fake_client.interactions.create.side_effect = [text_resp, vision_resp]

    fake_img_resp = MagicMock()
    fake_img_resp.status_code = 200
    fake_img_resp.content = b"\xff\xd8\xff\xe0fake-jpeg-bytes"
    fake_img_resp.headers = {"content-type": "image/jpeg"}

    clf = AIClassifier(db)
    with patch("google.genai.Client", return_value=fake_client), patch(
        "pricehunter.services.ai_classifier.httpx.get", return_value=fake_img_resp
    ) as mock_img_get:
        out = clf.evaluate_batch(kit_epyon, "mercadolibre_ar", "AR", [ambiguous_ml])
        assert len(out) == 1
        ev = out[0][1]
        assert ev.is_match is True
        assert ev.is_authentic_bandai is True
        assert "[Visión caja]" in ev.reason
        assert mock_img_get.call_count == 1
        assert fake_client.interactions.create.call_count == 2
        # Confirmar que la 2da llamada envió input multimodal con bloque image + text
        second_input = fake_client.interactions.create.call_args_list[1].kwargs["input"]
        assert isinstance(second_input, list)
        assert second_input[0]["type"] == "image"
        assert second_input[0]["mime_type"] == "image/jpeg"
        assert second_input[1]["type"] == "text"

        # Segunda ejecución debe salir directo de ai_cache (0 llamadas extra)
        out2 = clf.evaluate_batch(kit_epyon, "mercadolibre_ar", "AR", [ambiguous_ml])
        assert out2[0][1].is_match is True
        assert fake_client.interactions.create.call_count == 2


def test_non_bandai_official_plamo_kit_passes_heuristics_and_v2_query_cache(tmp_path: Path):
    """Kits oficiales de otras marcas (Sentinel PLAIOBOT, MODEROID, Kotobukiya) son aceptados y no fuerzan Bandai."""
    kit_gl = {
        "id": 99,
        "name": "PLAIOBOT Tengen Toppa Gurren Lagann",
        "grade": "OTHER",
        "scale": "N/A",
        "required_keywords": ["plaiobot", "gurren", "lagann"],
        "excluded_keywords": ["riobot", "figma"],
        "queries_jp": ["PLAIOBOT 天元突破グレンラガン"],
    }
    sentinel_listing = RawListing(
        external_id="sentinel-gl",
        title="Sentinel PLAIOBOT Tengen Toppa Gurren Lagann Model Kit",
        url="https://solarisjapan.com/products/plaiobot-gurren-lagann",
        price_original=48.0,
        currency="USD",
        seller_name="Solaris Japan",
        seller_type="official_shop",
    )
    ev = heuristic_evaluate(kit_gl, sentinel_listing, "JP")
    assert ev.is_match is True
    assert ev.is_authentic_bandai is True

    # Verificar que una entrada vieja sin prefijo v2: en ai_query_cache NO devuelve nombres alucinados viejos
    db = Database(tmp_path / "v2cache.db")
    with db.connect() as conn:
        conn.execute(
            "INSERT INTO ai_query_cache (query_key, result_json, model_used, created_at) VALUES (?, ?, ?, ?)",
            (
                "gurren lagann",
                json.dumps({"official_name": "PLAHO-LUCK 03 Gurren Lagann", "selection_reason": "old", "query_jp": "x", "query_en": "x", "query_ar": "x"}),
                "old",
                "2026-12-22T00:00:00+00:00",
            ),
        )
    clf = AIClassifier(db)
    plan, src = clf.optimize_search_queries("gurren lagann")
    assert src == "heuristic"
    assert "PLAHO-LUCK" not in plan.official_name


def test_listing_identity_memory_reuses_disambiguated_other_kit_across_searches(tmp_path: Path):
    """Si buscando Barbatos la IA identifica que una publi ambigua era RG Tallgeese EW (o un bootleg),
    al buscar Tallgeese después se incorpora y valida con 0 llamadas IA y 0 visión."""
    from unittest.mock import MagicMock, patch
    from pricehunter.services.scanner import ScanService

    db = Database(tmp_path / "identity_mem.db")
    db.set_setting("ai", {**db.get_setting("ai"), "enabled": True, "api_key": "fake-key", "only_ambiguous_to_ai": False})

    # Publicaciones ambiguas (el título no menciona Tallgeese ni RG)
    vague_tallgeese = RawListing(
        external_id="MLA_TALL_99",
        title="Figura Gundam Bandai (2544123)",
        url="https://articulo.mercadolibre.com.ar/MLA-TALL-99",
        price_original=92000,
        currency="ARS",
        seller_name="Hobby AR",
        seller_type="retail_store",
    )
    bootleg_item = RawListing(
        external_id="MLA_KO_77",
        title="Model Kit Gundam Barbatos 1/100",
        url="https://articulo.mercadolibre.com.ar/MLA-KO-77",
        price_original=55000,
        currency="ARS",
        seller_name="Revendedor",
        seller_type="private_reseller",
    )

    kit_barbatos = {
        "id": 10,
        "name": "MG 1/100 Gundam Barbatos",
        "grade": "MG",
        "scale": "1/100",
        "required_keywords": ["barbatos"],
        "excluded_keywords": ["hg", "1/144"],
    }
    kit_tallgeese = {
        "id": 20,
        "name": "RG 1/144 Tallgeese EW",
        "grade": "RG",
        "scale": "1/144",
        "required_keywords": ["tallgeese", "rg"],
        "excluded_keywords": ["mg", "1/100"],
    }
    kit_epyon = {
        "id": 30,
        "name": "RG 1/144 Gundam Epyon",
        "grade": "RG",
        "scale": "1/144",
        "required_keywords": ["epyon", "rg"],
        "excluded_keywords": ["mg"],
    }

    fake_resp = MagicMock()
    fake_resp.output_text = json.dumps(
        {
            "v": [
                {
                    "i": 0,
                    "m": False,
                    "b": True,
                    "c": "new_unbuilt",
                    "s": "retail_store",
                    "r": "No es Barbatos, es RG Tallgeese EW",
                    "img": False,
                    "k": "RG 1/144 Tallgeese EW",
                    "g": "RG",
                },
                {
                    "i": 1,
                    "m": False,
                    "b": False,
                    "c": "new_unbuilt",
                    "s": "private_reseller",
                    "r": "Copia bootleg no oficial",
                    "img": False,
                    "k": "",
                    "g": "",
                },
            ]
        }
    )
    fake_resp.usage = MagicMock(total_tokens=180)
    fake_client = MagicMock()
    fake_client.interactions.create.return_value = fake_resp

    with patch("google.genai.Client", return_value=fake_client):
        clf = AIClassifier(db)
        # 1) Buscando Barbatos (forzando pasar a IA con kit sin términos obligatorios estrictos en heurística)
        kit_broad = {**kit_barbatos, "required_keywords": ["gundam"]}
        out_barb = clf.evaluate_batch(kit_broad, "mercadolibre_ar", "AR", [vague_tallgeese, bootleg_item])
        assert out_barb[0][1].is_match is False
        assert out_barb[1][1].is_authentic_bandai is False
        assert fake_client.interactions.create.call_count == 1

        # 2) El cruce local del catálogo ahora ENCUENTRA vague_tallgeese al buscar Tallgeese usando listing_identities
        scanner = ScanService(db)
        ident_map = scanner._get_store_identities_map("mercadolibre_ar")
        assert ident_map["MLA_TALL_99"]["name"] == "RG 1/144 Tallgeese EW"
        assert ident_map["MLA_KO_77"]["valid"] is False

        hits_tall = MercadoLibreARConnector.match_catalog_for_kit(
            [vague_tallgeese, bootleg_item],
            kit_tallgeese,
            query_ar="RG Tallgeese",
            identities=ident_map,
        )
        assert len(hits_tall) == 1
        assert hits_tall[0].external_id == "MLA_TALL_99"

        # 3) Al validar Tallgeese con AIClassifier: se aprueba DIRECTO desde listing_identities (0 llamadas IA extra!)
        out_tall = clf.evaluate_batch(kit_tallgeese, "mercadolibre_ar", "AR", [vague_tallgeese, bootleg_item])
        assert out_tall[0][1].is_match is True
        assert out_tall[0][1].is_authentic_bandai is True
        assert "Identidad recordada" in out_tall[0][1].reason
        assert out_tall[1][1].is_match is False
        assert out_tall[1][1].is_authentic_bandai is False
        assert fake_client.interactions.create.call_count == 1

        # 4) Al validar Epyon contra las mismas publicaciones: ambas se descartan directo desde memoria (0 llamadas IA!)
        out_epyon = clf.evaluate_batch(kit_epyon, "mercadolibre_ar", "AR", [vague_tallgeese, bootleg_item])
        assert out_epyon[0][1].is_match is False
        assert "Tallgeese" in out_epyon[0][1].reason
        assert out_epyon[1][1].is_match is False
        assert fake_client.interactions.create.call_count == 1


async def test_jan_code_greek_nu_hinu_guard_and_amazon_official_filter():
    import httpx
    import respx
    from pricehunter.connectors.jp_stores import AmazonJPConnector

    # 1. Griego ν -> nu + exclusión estricta de Hi-Nu / Hi-ν / ハイニュー
    catalog = [
        RawListing(
            external_id="nu_greek",
            title="RG 1/144 RX-93 ν Gundam Bandai",
            url="https://suruga-ya.jp/item/1",
            price_original=4620,
            currency="JPY",
        ),
        RawListing(
            external_id="hinu_trap",
            title="RG 1/144 RX-93-v2 Hi-Nu Gundam Bandai",
            url="https://ml/hinu",
            price_original=180000,
            currency="ARS",
        ),
        RawListing(
            external_id="hinu_jp",
            title="RG 1/144 Hi-νガンダム ハイニュー",
            url="https://mercari/hinu",
            price_original=5500,
            currency="JPY",
        ),
        RawListing(
            external_id="shiva_jan",
            title="HG Black Nytos code Shiva (JAN 4573102662958)",
            url="https://suruga-ya.com/en/product/5066295",
            price_original=2970,
            currency="JPY",
        ),
        RawListing(
            external_id="rudro_ml",
            title="Bandai Gundam 1/144 Hg Black Knight Squad Rud-ro.a (griffin)",
            url="https://ml/rudro",
            price_original=135000,
            currency="ARS",
        ),
    ]

    kit_nu = {"name": "RG 1/144 RX-93 Nu Gundam", "grade": "RG", "required_keywords": ["nu", "rg"]}
    hits_nu = MercadoLibreARConnector.match_catalog_for_kit(catalog, kit_nu, query_ar="RG Nu Gundam")
    assert [h.external_id for h in hits_nu] == ["nu_greek"]

    kit_shiva = {
        "name": "HG 1/144 Black Knight Squad Shi-ve.A",
        "grade": "HG",
        "jan_code": "4573102662958",
        "required_keywords": ["shi-ve.a"],
    }
    hits_shiva = MercadoLibreARConnector.match_catalog_for_kit(catalog, kit_shiva, query_ar="Shi-ve.A")
    assert [h.external_id for h in hits_shiva] == ["shiva_jan"]

    kit_rudro = {
        "name": "HG 1/144 Black Knight Squad Rud-ro.A",
        "grade": "HG",
        "required_keywords": ["rud-ro.a"],
    }
    hits_rudro = MercadoLibreARConnector.match_catalog_for_kit(catalog, kit_rudro, query_ar="Rud-ro.A")
    assert [h.external_id for h in hits_rudro] == ["rudro_ml"]

    # 2. Amazon JP con official_sellers_only=1 agrega filtro emi=AN1VRQENFRJN5 (vendido por Amazon.co.jp)
    amz = AmazonJPConnector(
        {
            "slug": "amazon_jp",
            "name": "Amazon Japan",
            "region": "JP",
            "currency": "JPY",
            "base_url": "https://www.amazon.co.jp",
            "search_url_template": "https://www.amazon.co.jp/-/en/s?k={query}",
            "official_sellers_only": 1,
            "config_json": "{}",
        }
    )
    amz.rate_limit_delay = 0.0
    with respx.mock(assert_all_called=False) as mock:
        route = mock.get(url__regex=r"https://www\.amazon\.co\.jp/.*").mock(
            return_value=httpx.Response(200, text="<html></html>")
        )
        async with httpx.AsyncClient() as client:
            await amz.search(client, "RG Gundam Epyon")
    assert route.call_count == 1
    assert "emi=AN1VRQENFRJN5" in str(route.calls[0].request.url)


async def test_mandarake_dom_fix_eg_rx78_isolation_and_ml_bootleg_floor(tmp_path: Path):
    import httpx
    import respx
    from pricehunter.connectors.jp_stores import MandarakeConnector
    from pricehunter.services.market_index import MarketIndexService

    # 1. Mandarake: 1ra respuesta splash 9.8KB sin cookie -> reintenta y parsea .title a (ignorando <div class="pic"><a><img></a></div>)
    splash_html = "<html><title>MANDARAKE</title><body>MANDARAKE splash</body></html>"
    real_html = """
    <div class="thumlarge">
      <div class="block" data-itemidx="1255685677">
        <div class="basic"><p class="shop">Kokura</p></div>
        <div class="pic"><div class="thum"><a href="/order/detailPage/item?itemCode=1255685677&lang=en"><img src="https://img.mandarake.co.jp/x.jpg"/></a></div></div>
        <div class="title"><p><a href="/order/detailPage/item?itemCode=1255685677&lang=en">Bandai RG 1/144 RX-93 Nu Gundam</a></p></div>
        <div class="price"><p>4,500 yen</p></div>
      </div>
    </div>
    """
    mc = MandarakeConnector(
        {
            "slug": "mandarake",
            "name": "Mandarake",
            "region": "JP",
            "currency": "JPY",
            "base_url": "https://order.mandarake.co.jp",
            "config_json": "{}",
        }
    )
    mc.rate_limit_delay = 0.0
    with respx.mock(assert_all_called=False) as mock:
        r_m = mock.get(url__regex=r"https://order\.mandarake\.co\.jp/.*").mock(
            side_effect=[httpx.Response(200, text=splash_html), httpx.Response(200, text=real_html)]
        )
        async with httpx.AsyncClient() as cl:
            items = await mc.search(cl, "RG 1/144 Gundam")
    assert r_m.call_count == 2
    assert len(items) == 1
    assert items[0].external_id == "1255685677"
    assert items[0].price_original == 4500.0
    assert items[0].seller_name == "Mandarake Kokura"

    # 2. EG 1/144 RX-78-2 ($40k) y RG RX-78-2 viejo NO se mezclan con RG 1/144 RX-78-2 Ver. 2.0
    kit_v2 = {
        "name": "RG 1/144 RX-78-2 Gundam Ver. 2.0",
        "grade": "RG",
        "msrp_jpy": 3500,
        "required_keywords": ["rx-78-2", "2.0", "rg"],
    }
    eg_rx = RawListing(
        external_id="eg1",
        title="EG 1/144 RX-78-2 Gundam Entry Grade",
        url="https://gunpla.com.ar/eg-rx78",
        price_original=40000,
        currency="ARS",
    )
    rg_old = RawListing(
        external_id="rg1",
        title="RG 1/144 RX-78-2 Gundam Bandai",
        url="https://gunpla.com.ar/rg-rx78",
        price_original=95000,
        currency="ARS",
    )
    rg_v2 = RawListing(
        external_id="rg2",
        title="RG 1/144 RX-78-2 Gundam Ver. 2.0 Bandai",
        url="https://gunpla.com.ar/rg-rx78-v2",
        price_original=140000,
        currency="ARS",
    )
    hits_v2 = MercadoLibreARConnector.match_catalog_for_kit([eg_rx, rg_old, rg_v2], kit_v2, query_ar="RX-78-2 Ver 2.0")
    assert [h.external_id for h in hits_v2] == ["rg2"]

    # 3. En MarketIndexService, un RG Ver. 2.0 sospechoso a $44.989 en ML AR queda filtrado por piso anti-bootleg
    db = Database(tmp_path / "bootleg_floor.db")
    seed_initial_data(db)
    with db.connect() as conn:
        conn.execute("UPDATE stores SET enabled = 1 WHERE slug IN ('mercadolibre_ar', 'gunpla_ar')")
        ml_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'mercadolibre_ar'").fetchone())
        gp_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gunpla_ar'").fetchone())
    mkt = MarketIndexService(db)
    mkt.ingest_store_items(gp_store, [eg_rx, rg_v2])
    mkt.ingest_store_items(
        ml_store,
        [
            RawListing(
                external_id="MLA_FAKE",
                title="RG 1/144 RX-78-2 Gundam Ver. 2.0",
                url="https://ml/fake",
                price_original=44989,
                currency="ARS",
            )
        ],
    )
    grouped = mkt.list_grouped(q="rx-78-2")
    by_key = {g["canonical_key"]: g for g in grouped["items"]}
    assert "rg|rx-78-2|ver20" in by_key
    assert "eg|rx-78-2" in by_key
    # El precio en rg|rx-78-2|ver20 es $140.000 (Gunpla AR), NO el EG de $40k ni el bootleg de ML de $44.989
    assert by_key["rg|rx-78-2|ver20"]["best_ar"]["price_ars_base"] == 140000.0
    assert by_key["eg|rx-78-2"]["best_ar"]["price_ars_base"] == 40000.0


@pytest.mark.asyncio
async def test_ml_punctual_search_omits_sweep_price_asc_sort():
    """La búsqueda puntual de 1 kit en SerpApi ML ordena por relevancia (no price_asc del barrido general)."""
    captured_params: list[dict] = []

    class FakeResp:
        status_code = 200

        def raise_for_status(self):
            return None

        def json(self):
            return {"organic_results": []}

    class FakeClient:
        async def get(self, url, params=None, timeout=None):
            captured_params.append(dict(params or {}))
            return FakeResp()

    conn = MercadoLibreARConnector(
        {
            "slug": "mercadolibre_ar",
            "name": "Mercado Libre AR",
            "region": "AR",
            "currency": "ARS",
            "base_url": "https://www.mercadolibre.com.ar",
            "adapter": "mercadolibre_ar",
            "config_json": json.dumps(
                {
                    "provider": "serpapi",
                    "serpapi_key": "fake_key",
                    "serpapi_sort": "price_asc",
                    "serpapi_filters": "ITEM_CONDITION:2230284",
                    "sweep_queries": ["gundam"],
                    "sweep_pages": 1,
                }
            ),
        }
    )
    client = FakeClient()
    await conn.search(client, "HG 1/144 Gundam Calibarn", max_results=10)
    await conn.sweep_catalog(client, sweep_queries=["gundam"], max_per_query=48)

    assert len(captured_params) == 2
    # Puntual: NO envía sort=price_asc (evita traer marcadores $40k antes del kit real)
    assert "sort" not in captured_params[0]
    assert captured_params[0]["filters"] == "ITEM_CONDITION:2230284"
    # Barrido general: SÍ respeta sort=price_asc configurado por el usuario
    assert captured_params[1]["sort"] == "price_asc"


def test_scanner_skips_irrelevant_missing_term_noise_in_listings(tmp_path):
    """Resultados irrelevantes ('Faltan términos: ...') no se graban como filas basura en listings."""
    from pricehunter.db.database import Database
    from pricehunter.db.seed import seed_initial_data
    from pricehunter.services.ai_classifier import ListingEvaluation
    from pricehunter.services.scanner import ScanService

    db = Database(tmp_path / "noise_skip.db")
    seed_initial_data(db)
    scanner = ScanService(db)
    with db.connect() as conn:
        kit_id = int(conn.execute("SELECT id FROM kits LIMIT 1").fetchone()["id"])
        store_id = int(conn.execute("SELECT id FROM stores WHERE slug = 'mercadolibre_ar'").fetchone()["id"])

    noise = RawListing(
        external_id="MLA_MARKER",
        title="Gundam Marker Ex Moonlight Butterfly",
        url="https://ml/marker",
        price_original=40000,
        currency="ARS",
    )
    ev_noise = ListingEvaluation(
        is_match=False,
        is_authentic_bandai=True,
        condition="new_unbuilt",
        seller_type="private_reseller",
        confidence=0.9,
        reason="Faltan términos: calibarn",
    )
    lid_noise = scanner._upsert_listing_and_snapshot(
        kit_id=kit_id,
        store_id=store_id,
        raw=noise,
        ev=ev_noise,
        ai_hash="h1",
        price_ars_base=40000,
        price_ars_landed=40000,
    )
    assert lid_noise == 0

    # Pero una variante rechazada que SÍ menciona el kit (ej. SD Cross Silhouette) sí se registra para trazabilidad
    variant = RawListing(
        external_id="MLA_SD_CALIBARN",
        title="Kit Sd Gundam Cross Silhouette Gundam Calibarn 1/144",
        url="https://ml/sd-calibarn",
        price_original=170599,
        currency="ARS",
    )
    ev_variant = ListingEvaluation(
        is_match=False,
        is_authentic_bandai=True,
        condition="new_unbuilt",
        seller_type="retail_store",
        confidence=0.95,
        reason="Es versión SD Cross Silhouette, no HG",
    )
    lid_var = scanner._upsert_listing_and_snapshot(
        kit_id=kit_id,
        store_id=store_id,
        raw=variant,
        ev=ev_variant,
        ai_hash="h2",
        price_ars_base=170599,
        price_ars_landed=170599,
    )
    assert lid_var > 0


def test_sanitize_query_plan_strips_hallucinated_jan_and_generic_exclusions():
    """El optimizador IA nunca devuelve JAN alucinado ni excluye 'gundam'/'bandai'/grado propio."""
    from pricehunter.services.ai_classifier import AIClassifier, QueryPlan

    dirty = QueryPlan(
        official_name="HG 1/144 Black Knight Squad Shi-ve.A",
        mold_year=2024,
        selection_reason="Kit HGCE de Gundam SEED Freedom",
        query_jp="HG 1/144 ブラックナイトスコードシヴァ",
        query_en="HG 1/144 Black Knight Squad Shi-ve.A",
        query_ar="Black Knight Squad Shi-ve.A",
        grade="HG",
        scale="1/144",
        box_tier="small",
        jan_code="4543112818296",
        required_keywords=["black knight", "shi-ve.a"],
        excluded_keywords=["rud-ro.a", "cal-re.a", "gundam", "Bandai", "HG", "seed freedom", "metal build"],
    )
    clean = AIClassifier._sanitize_query_plan(dirty)
    assert clean.jan_code == ""
    assert "gundam" not in [x.lower() for x in clean.excluded_keywords]
    assert "bandai" not in [x.lower() for x in clean.excluded_keywords]
    assert "hg" not in [x.lower() for x in clean.excluded_keywords]
    assert "seed freedom" not in [x.lower() for x in clean.excluded_keywords]
    assert clean.excluded_keywords == ["rud-ro.a", "cal-re.a", "metal build"]


def test_multipack_bundle_detection_filters_x2_but_allows_model_codes():
    """Detecta bundles (x2) / 2個セット / Set of 2 sin falsos positivos en Crossbone X2 o Ver. 2.0."""
    from pricehunter.services.ai_classifier import detect_multipack, heuristic_evaluate

    assert detect_multipack("Bandai Spirits HG Gundam Aerial, 1/144 Scale Plastic Model (x2)") == "(x2)"
    assert detect_multipack("HG 1/144 ガンダムエアリアル 2個セット") == "2個セット"
    assert detect_multipack("Gundam Aerial HG Set of 2") == "Set of 2"
    assert detect_multipack("Pack x2 Gundam Aerial Bandai") == "Pack x2"
    # No debe disparar falsos positivos en códigos de modelos reales
    assert detect_multipack("RG 1/144 Crossbone Gundam X2") is None
    assert detect_multipack("RG 1/144 RX-78-2 Gundam Ver. 2.0") is None
    assert detect_multipack("HG 1/144 Gundam Aerial") is None

    kit = {"name": "HG 1/144 Gundam Aerial", "grade": "HG", "scale": "1/144", "required_keywords": ["aerial"]}
    bundle = RawListing(
        external_id="B0BUNDLE",
        title="Bandai Spirits HG Mobile Suit Gundam Witch of Mercury Gundam Aerial, 1/144 Scale, Color-Coded Plastic Model (x2)",
        url="https://amazon.co.jp/dp/B0BUNDLE",
        price_original=2562,
        currency="JPY",
    )
    ev = heuristic_evaluate(kit, bundle, "JP")
    assert ev.is_match is False
    assert ev.confidence >= 0.90
    assert "Pack múltiple" in ev.reason


def test_preserve_base_query_params_keeps_wix_filters_on_rel_next():
    """Si <link rel='next'> de Wix omite sort/filtros de stock, fetch_catalog los preserva."""
    from pricehunter.connectors.base import BaseConnector

    base_cat = (
        "https://www.gundamstoreargentina.com/disponibles"
        "?sort=price_ascending&Estado+de+Stock=Disponibles&page=9&scrollToProduct=foo"
    )
    rel_next = "https://www.gundamstoreargentina.com/disponibles?page=2"
    merged = BaseConnector._preserve_base_query_params(base_cat, rel_next)
    assert "page=2" in merged
    assert "sort=price_ascending" in merged
    assert "Estado+de+Stock=Disponibles" in merged or "Estado%20de%20Stock=Disponibles" in merged
    assert "scrollToProduct" not in merged
    assert "page=9" not in merged


def test_market_index_resolves_mg_144_hguc_typo_and_standardizes_names():
    """'BANDAI MG 1/144 HGUC GM SNIPER II' se clasifica como HG 1/144 (no MG) y estandariza nombres."""
    from pricehunter.services.market_index import canonicalize_title

    ck1, name1, g1, s1 = canonicalize_title("BANDAI MG 1/144 HGUC GM SNIPER II MODEL KIT")
    assert g1 == "HG"
    assert s1 == "1/144"
    assert ck1 == "hg|gm|ii|sniper"
    assert name1 == "HG 1/144 GM Sniper II"

    ck2, name2, g2, s2 = canonicalize_title("Bandai Mg 1/100 Gundam Rx-79g")
    assert g2 == "MG"
    assert s2 == "1/100"
    assert name2 == "MG 1/100 Gundam RX-79G"

    ck3, name3, g3, s3 = canonicalize_title("Bandai MG Char's Counterattack Hi-Nu Gundam Ver.Ka 1/100")
    assert g3 == "MG"
    assert s3 == "1/100"
    assert name3 == "MG 1/100 Hi-Nu Gundam Ver.Ka"

    ck4, name4, g4, s4 = canonicalize_title("FIGURA GUNDAM SD EX-STANDARD - MOBILE SUIT RX-78-2 GUNDAM")
    assert g4 == "SD"
    assert s4 == "N/A"
    assert name4 == "SD EX-Standard RX-78-2 Gundam"

    # P-Bandai intacto (sin mutilar a 'P-') y RGM-79SP deduplicado con GM Sniper II
    ck5, name5, g5, s5 = canonicalize_title("P-Bandai 1/144 HG Lydo Wolf's GM Sniper II")
    assert "P-Bandai" in name5
    assert "P- " not in name5

    ck6, _, _, _ = canonicalize_title("Bandai HGUC 1/144 RGM-79SP GM Sniper II")
    assert ck6 == ck1


def test_audit_fixes_phonetic_shiva_blurry_vision_multipack_cache_and_solaris_dedup(tmp_path):
    """Cubre los 5 hallazgos de la auditoria de BD: Shiva/Daryl, vision borrosa, (x2) vs cache, Solaris Kidou Senshi y Kinderland Shopify."""
    from pricehunter.db.database import Database
    from pricehunter.db.seed import seed_initial_data
    from pricehunter.services.ai_classifier import AIClassifier, ListingEvaluation, compute_listing_hash, heuristic_evaluate
    from pricehunter.services.market_index import canonicalize_title

    # 1. Alias fonéticos JP->EN: Mandarake "Black Knight Code Shiva 245" matchea Shi-ve.A, y "Daryl Balde" matchea Darilbalde
    shiva_listing = RawListing(
        external_id="1358000981",
        title="BANDAI SPIRITS HG 1/144 Mobile Suit Gundam SEED FREEDOM Black Knight Code Shiva 245",
        url="https://order.mandarake.co.jp/item/1358000981",
        price_original=1800,
        currency="JPY",
        in_stock=True,
    )
    shive_kit = {
        "name": "HG 1/144 Black Knight Squad Shi-ve.A",
        "grade": "HG",
        "scale": "1/144",
        "required_keywords": ["black knight", "shi-ve"],
        "excluded_keywords": ["rud-ro.a", "mg"],
    }
    hits = MercadoLibreARConnector.match_catalog_for_kit([shiva_listing], shive_kit, query_ar="Black Knight Squad Shi-ve.A")
    assert len(hits) == 1 and hits[0].external_id == "1358000981"
    ev_shiva = heuristic_evaluate(shive_kit, shiva_listing, "JP")
    assert ev_shiva.is_match is True

    daryl_listing = RawListing(
        external_id="m_daryl",
        title="[Used] Plastic model 1/144 HG Daryl Balde Mobile Suit Gundam",
        url="https://jp.mercari.com/item/m_daryl",
        price_original=1707,
        currency="JPY",
        in_stock=True,
    )
    daril_kit = {"name": "HG 1/144 Darilbalde", "grade": "HG", "scale": "1/144", "required_keywords": ["darilbalde"]}
    assert len(MercadoLibreARConnector.match_catalog_for_kit([daryl_listing], daril_kit, query_ar="Darilbalde")) == 1

    # 2. Bundle (x2) rechazado INCLUSO si existía una entrada vieja en ai_cache con is_match=1
    db = Database(tmp_path / "audit_fixes.db")
    seed_initial_data(db)
    clf = AIClassifier(db)
    aerial_kit = {"id": 8, "name": "HG 1/144 Gundam Aerial", "grade": "HG", "scale": "1/144"}
    bundle = RawListing(
        external_id="B0AERIALX2",
        title="Bandai Spirits HG Gundam Aerial 1/144 Scale Plastic Model (x2)",
        url="https://amazon.co.jp/dp/B0AERIALX2",
        price_original=2562,
        currency="JPY",
    )
    h = compute_listing_hash(8, "amazon_jp", bundle)
    clf._save_cache(
        h,
        8,
        ListingEvaluation(
            is_match=True,
            is_authentic_bandai=True,
            condition="new_unbuilt",
            seller_type="retail_store",
            confidence=0.95,
            reason="old cached match",
        ),
        "old_model",
    )
    out = clf.evaluate_kit_cross_store(aerial_kit, [({"slug": "amazon_jp", "region": "JP"}, bundle)])
    assert out[0][2].is_match is False
    assert "Pack múltiple" in out[0][2].reason

    # 3. Solaris JP 'Kidou Senshi Gundam ... Sazabi Ver.Ka' fusiona en el mismo canonical_key que el resto
    ck_sol, name_sol, _, _ = canonicalize_title("Kidou Senshi Gundam: Char's Counterattack - MSN-04 Sazabi Ver.Ka - MG - 1/100")
    ck_ar, _, _, _ = canonicalize_title("Bandai MG 1/100 Sazabi Ver.Ka")
    assert ck_sol == ck_ar == "mg|sazabi|verka"
    assert "Kidou" not in name_sol

    # 4. Auto-higiene al arrancar: limpia identidad borrosa envenenada, bundle (x2) activo y migra Kinderland a shopify
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO listing_identities (
                listing_key, store_slug, external_id, raw_title, identified_name, identified_grade,
                is_authentic_official, condition, seller_type, source, updated_at
            ) VALUES ('k_vidar', 'gundamstore_ar', 'ext_v', '1/100 MG Gundam Vidar', 'MG 1/100 Gundam Vidar',
                      'MG', 0, 'unknown', 'retail_store', 'gemini-3.5-flash-lite:vision', '2026-12-23T00:00:00+00:00')
            """
        )
        conn.execute("UPDATE stores SET adapter = 'tiendanube' WHERE slug = 'kinderland_ar'")

    db.init_schema()
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM listing_identities WHERE listing_key = 'k_vidar'").fetchone()[0] == 0
        assert conn.execute("SELECT adapter FROM stores WHERE slug = 'kinderland_ar'").fetchone()["adapter"] == "shopify"


def test_landed_cost_conservative_proration_quota_mandarake_and_ar_shipping():
    """Valida prorrateo consolidado, franquicia anual agotada, handling Mandarake, TC oficial aduana, colchón + redondeo arriba y envío AR."""
    from pricehunter.db.database import DEFAULT_SETTINGS
    from pricehunter.services.landed_cost import calculate_landed_cost

    fx = {
        "jpy_per_usd": 152.0,
        "ars_per_usd_official": 1655.0,
        "ars_per_usd_mep": 1663.0,
        "ars_per_usd_card": 2150.0,
    }
    base_cfg = dict(DEFAULT_SETTINGS["landed_cost"])

    # 1. Consolidado 2 cajas en Mandarake (<¥5.000): suma ¥500 handling, prorratea franquicia a US$25 y gestión / 2,
    # liquida aduana a TC oficial ($1655) y redondea SIEMPRE hacia arriba a múltiplo de $1.000 tras +5% colchón.
    bd_ok = calculate_landed_cost(
        price_original=1800,
        currency="JPY",
        region="JP",
        box_tier="small",
        fx=fx,
        landed_cfg=base_cfg,
        store_adapter="mandarake",
    )
    assert bd_ok.kits_per_parcel == 2
    assert bd_ok.effective_exempt_usd == 25.0
    assert bd_ok.handling_jp_ars > 0  # ¥500 porque ¥1.800 < ¥5.000
    assert bd_ok.customs_handling_ars == 4750.0  # $9.500 / 2
    assert bd_ok.customs_ars_per_usd == 1655.0
    assert bd_ok.price_ars_landed % 1000 == 0
    raw_subtotal = (
        bd_ok.price_ars_base
        + bd_ok.proxy_fee_ars
        + bd_ok.jp_domestic_ars
        + bd_ok.handling_jp_ars
        + bd_ok.intl_shipping_ars
        + bd_ok.customs_tax_ars
        + bd_ok.customs_handling_ars
    )
    assert bd_ok.price_ars_landed >= raw_subtotal * 1.05
    assert bd_ok.safety_buffer_ars == round(bd_ok.price_ars_landed - raw_subtotal, 2)

    # 2. Mandarake >= ¥5.000 NO cobra handling de pedido chico
    bd_big = calculate_landed_cost(
        price_original=5000,
        currency="JPY",
        region="JP",
        box_tier="medium",
        fx=fx,
        landed_cfg=base_cfg,
        store_adapter="mandarake",
    )
    assert bd_big.handling_jp_ars == 0.0

    # 3. Franquicia anual agotada: franquicia efectiva = US$0 en Puerta a Puerta -> sube impuesto aduanero y total landed
    cfg_exhausted = {**base_cfg, "annual_quota_exhausted": True}
    bd_ex = calculate_landed_cost(
        price_original=1800,
        currency="JPY",
        region="JP",
        box_tier="small",
        fx=fx,
        landed_cfg=cfg_exhausted,
        store_adapter="mandarake",
    )
    assert bd_ex.annual_quota_exhausted is True
    assert bd_ex.effective_exempt_usd == 0.0
    assert bd_ex.customs_tax_ars > bd_ok.customs_tax_ars + 15000
    assert bd_ex.price_ars_landed > bd_ok.price_ars_landed

    # 4. Courier Privado: 21% con cupo disponible vs 50% con cupo anual agotado
    cfg_courier_ok = {**base_cfg, "customs_regime": "courier_privado", "annual_quota_exhausted": False}
    cfg_courier_ex = {**base_cfg, "customs_regime": "courier_privado", "annual_quota_exhausted": True}
    bd_c_ok = calculate_landed_cost(
        price_original=4000, currency="JPY", region="JP", box_tier="medium", fx=fx, landed_cfg=cfg_courier_ok, store_adapter="hlj"
    )
    bd_c_ex = calculate_landed_cost(
        price_original=4000, currency="JPY", region="JP", box_tier="medium", fx=fx, landed_cfg=cfg_courier_ex, store_adapter="hlj"
    )
    assert bd_c_ex.customs_tax_ars > bd_c_ok.customs_tax_ars * 2.2

    # 5. Envío local AR: suma solo en tiendas sin envío gratis
    cfg_ar_ship = {**base_cfg, "ar_local_shipping_ars": 8500.0}
    bd_ar_paid = calculate_landed_cost(
        price_original=64900, currency="ARS", region="AR", box_tier="small", fx=fx, landed_cfg=cfg_ar_ship, supports_free_shipping=False
    )
    bd_ar_free = calculate_landed_cost(
        price_original=64900, currency="ARS", region="AR", box_tier="small", fx=fx, landed_cfg=cfg_ar_ship, supports_free_shipping=True
    )
    assert bd_ar_paid.price_ars_base == 64900.0
    assert bd_ar_paid.local_shipping_ars == 8500.0
    assert bd_ar_paid.price_ars_landed == 73400.0
    assert bd_ar_free.local_shipping_ars == 0.0
    assert bd_ar_free.price_ars_landed == 64900.0


def test_market_index_merges_mg_epyon_ew_ver20_and_store_noise_tags(tmp_path: Path):
    """MG Epyon EW (Hadouken) y MG Epyon (ML) se fusionan en mg|epyon mostrando el menor precio AR, sin fusionar Wing EW vs Wing TV."""
    from pricehunter.services.market_index import MarketIndexService, canonicalize_title

    ck_had, name_had, _, _ = canonicalize_title("BANDAI MG 1/100 GUNDAM EPYON EW VER MODEL KIT")
    ck_ml, _, _, _ = canonicalize_title("MG 1/100 Gundam Epyon")
    assert ck_had == ck_ml == "mg|epyon"
    assert not name_had.endswith("Ver") and not name_had.endswith("Ver.")

    # Wing EW SÍ se mantiene separado de Wing TV
    ck_wing_ew, _, _, _ = canonicalize_title("RG 1/144 Wing Gundam EW")
    ck_wing_tv, _, _, _ = canonicalize_title("RG 1/144 Wing Gundam")
    assert ck_wing_ew == "rg|ew|wing"
    assert ck_wing_tv == "rg|wing"

    # Bare "2.0" se fusiona con "Ver. 2.0", y tags de tienda "(3l)" / "Jap" / "15+ Notation" se ignoran
    assert canonicalize_title("MG 1/100 Gundam Freedom 2.0")[0] == canonicalize_title("MG 1/100 Freedom Gundam Ver. 2.0")[0] == "mg|freedom|ver20"
    assert canonicalize_title("RG 1/144 Wing Gundam Zero (3l)")[0] == canonicalize_title("RG 1/144 Wing Gundam Zero")[0] == "rg|wing|zero"
    assert canonicalize_title("RG 1/144 Gundam Unicorn Jap")[0] == canonicalize_title("RG 1/144 Gundam Unicorn")[0] == "rg|unicorn"
    assert canonicalize_title("RG 1/144 Sazabi Clear Color 15+ Notation Limited")[0] == canonicalize_title("RG 1/144 Sazabi Clear Color")[0]

    # En MarketIndexService, Hadouken ($197.900) gana como mejor AR frente a ML ($278.000) bajo una sola entrada
    db = Database(tmp_path / "epyon_merge.db")
    seed_initial_data(db)
    with db.connect() as conn:
        conn.execute("UPDATE stores SET enabled = 1 WHERE slug IN ('mercadolibre_ar', 'gunpla_ar')")
        st_ml = dict(conn.execute("SELECT * FROM stores WHERE slug = 'mercadolibre_ar'").fetchone())
        st_ar = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gunpla_ar'").fetchone())
    mkt = MarketIndexService(db)
    mkt.ingest_store_items(
        st_ml,
        [RawListing(external_id="ml_ep", title="MG 1/100 Gundam Epyon", url="https://ml/ep", price_original=278000, currency="ARS")],
    )
    mkt.ingest_store_items(
        st_ar,
        [RawListing(external_id="had_ep", title="BANDAI MG 1/100 GUNDAM EPYON EW VER MODEL KIT", url="https://hadouken/ep", price_original=197900, currency="ARS")],
    )
    res = mkt.list_grouped(q="epyon", grade="MG")
    assert len(res["items"]) == 1
    row = res["items"][0]
    assert row["canonical_key"] == "mg|epyon"
    assert row["stores_count"] == 2
    assert row["best_ar"]["price_ars_base"] == 197900.0


def test_audit_20261225_word_boundary_matching_hi_nu_eg_v_and_action_figure_filter(tmp_path: Path):
    """Regresión auditoría: 'nu' no matchea 'NUEVO'/'Nuclear'/'Megatronus', 'god' no matchea 'Godzilla'/'Obelisk', Hi-Ν/Hi Nu/EG V RX-93 se unifican y figuras prearmadas se filtran."""
    from pricehunter.connectors.ar_stores import MercadoLibreARConnector
    from pricehunter.connectors.base import check_not_blocked
    from pricehunter.db.database import utcnow_iso
    from pricehunter.services.alert_engine import AlertEngine
    from pricehunter.services.market_index import MarketIndexService, canonicalize_title, is_accessory_or_tool

    # 1. Word boundary en match_catalog_for_kit: "nu" no absorbe NUEVO/Nuclear/Megatronus/Cygnus; "god" no absorbe Godzilla/Obelisk
    kit_nu = {"name": "RG 1/144 RX-93 Nu Gundam", "grade": "RG", "required_keywords": ["nu", "gundam", "rg"]}
    kit_god = {"name": "RG 1/144 God Gundam", "grade": "RG", "required_keywords": ["god gundam", "rg"]}
    catalog = [
        RawListing(external_id="turn_a", title="NUEVO 1/144 HGCC Turn A Gundam", url="https://x/1", price_original=68000, currency="ARS"),
        RawListing(external_id="zeong", title="NUEVO 1/144 RG MSN-02 Zeong", url="https://x/2", price_original=280000, currency="ARS"),
        RawListing(external_id="mega", title="Transformers Classic Class Megatronus Blokees Model Kit", url="https://x/3", price_original=71900, currency="ARS"),
        RawListing(external_id="mnuc", title="Motor Nuclear BV-XH04 Tiefutu", url="https://x/4", price_original=138000, currency="ARS"),
        RawListing(external_id="real_nu", title="BANDAI SPIRITS RG 1/144 ν (Nu) Gundam", url="https://x/5", price_original=3800, currency="JPY"),
        RawListing(external_id="godz", title="Kotobukiya Evangelion Test Type-01 MECHA GODZILLA Ver.", url="https://x/6", price_original=175000, currency="ARS"),
        RawListing(external_id="obelisk", title="Bandai Egyptian God- Obelisk The Tormentor Yu-gi-oh! Figure-rise Standard", url="https://x/7", price_original=344900, currency="ARS"),
        RawListing(external_id="real_god", title="1/144 RG God Gundam", url="https://x/8", price_original=142000, currency="ARS"),
    ]
    assert [x.external_id for x in MercadoLibreARConnector.match_catalog_for_kit(catalog, kit_nu, query_ar="Nu Gundam RG")] == ["real_nu"]
    assert [x.external_id for x in MercadoLibreARConnector.match_catalog_for_kit(catalog, kit_god, query_ar="God Gundam")] == ["real_god"]

    # 2. Canonicalización: Hi-Ν / Hi Nu -> rg|hi-nu; EG V Gundam RX-93 -> eg|nu; Premium Bandai -> p-bandai; Chuchu’s == Chuchu's
    assert canonicalize_title("RG 1/144 Hi-Nu Gundam")[0] == canonicalize_title("RG 1/144 Hi Nu Gundam Japon")[0] == canonicalize_title("RG 1/144 Version Hi-Ν Gundam")[0] == "rg|hi-nu"
    assert canonicalize_title("EG 1/144 V Gundam RX-93")[0] == canonicalize_title("EG 1/144 Nu Gundam")[0] == "eg|nu"
    assert canonicalize_title("HG 1/144 Chuchu’s Demi Trainer")[0] == canonicalize_title("HG 1/144 Chuchu's Demi Trainer")[0]
    assert canonicalize_title("MG 1/100 Premium Bandai Gundam Epyon (Cross Contrast Colors)")[0] == canonicalize_title("MG 1/100 P-Bandai Gundam Epyon (Cross Contrast Colors)")[0]
    assert canonicalize_title("SD 00 Gundam EX-Standard")[0] != canonicalize_title("SD EX-Standard Nu Gundam")[0]
    assert "00" in canonicalize_title("SD 00 Gundam EX-Standard")[0]

    # 3. Figuras prearmadas / accesorios descartados en is_accessory_or_tool
    assert is_accessory_or_tool("OZ-13MS Gundam Epyon - Metal Robot Damashii") is True
    assert is_accessory_or_tool("GUNDAM UNIVERSE RX-78GP01Fb") is True
    assert is_accessory_or_tool("Banpresto Figura Gachiakuta Vibration Stars") is True
    assert is_accessory_or_tool("1/144 RG God Gundam") is False

    # 4. check_not_blocked no dispara falso positivo en tienda completa (>120KB tipo Wix sin ld+json, o >50KB con ld+json)
    big_store_html = "<html><head><script>window.recaptcha=true;</script><script type='application/ld+json'>{}</script></head><body>" + ("product " * 10000) + "</body></html>"
    check_not_blocked(big_store_html, 200)
    wix_4mb_style_html = "<html><head><script>const flags={captcha:true};</script></head><body>" + ("x" * 150000) + "</body></html>"
    check_not_blocked(wix_4mb_style_html, 200)

    # 5. Empate en 2 tiendas AR genera 1 sola alerta local_beats_import mencionando la segunda tienda
    db = Database(tmp_path / "tie_alert.db")
    seed_initial_data(db)
    with db.connect() as conn:
        kit = dict(conn.execute("SELECT * FROM kits WHERE name LIKE '%Tallgeese%'").fetchone())
        s_jp = int(conn.execute("SELECT id FROM stores WHERE slug='mandarake'").fetchone()["id"])
        s_ar1 = int(conn.execute("SELECT id FROM stores WHERE slug='gunpla_ar'").fetchone()["id"])
        s_ar2 = int(conn.execute("SELECT id FROM stores WHERE slug='gundamstore_ar'").fetchone()["id"])
        conn.execute("UPDATE stores SET enabled=1 WHERE id IN (?, ?, ?)", (s_jp, s_ar1, s_ar2))
        now = utcnow_iso()
        for sid, eid, pr, land in [(s_jp, "j1", 3500, 120000), (s_ar1, "a1", 68000, 68000), (s_ar2, "a2", 68000, 68000)]:
            cur = "JPY" if sid == s_jp else "ARS"
            conn.execute(
                """INSERT INTO listings (kit_id, store_id, external_id, url, title, price_original, currency, price_ars_base, price_ars_landed,
                   is_valid_match, is_authentic_bandai, in_stock, is_active, first_seen_at, last_seen_at)
                   VALUES (?, ?, ?, 'https://x', 'RG Tallgeese EW', ?, ?, ?, ?, 1, 1, 1, 1, ?, ?)""",
                (kit["id"], sid, eid, pr, cur, pr if cur == "ARS" else 40000, land, now, now),
            )
    alerts = [a for a in AlertEngine(db).evaluate_kit(int(kit["id"])) if a["alert_type"] == "local_beats_import"]
    assert len(alerts) == 1
    assert "también al mismo precio en" in alerts[0]["summary"]

    # 6. "00" como serie junto a Exia se unifica en rg|exia, mientras "00 Raiser" y "SD 00 EX-Standard" conservan "00"
    assert canonicalize_title("RG 1/144 Exia Gundam 00")[0] == canonicalize_title("RG 1/144 Gundam Exia")[0] == "rg|exia"
    assert "00" in canonicalize_title("RG 1/144 00 Raiser")[0]
    assert "00" in canonicalize_title("SD 00 Gundam EX-Standard")[0]

    # 7. Fin Funnel Effect Set no matchea RG Nu Gundam estándar, y relink_identity nunca reactiva HCM Pro como is_valid=1
    from pricehunter.services.ai_classifier import heuristic_evaluate
    eff_item = RawListing(
        external_id="sol_eff",
        title="Kidou Senshi Gundam: Char's Counterattack - RX-93 Nu Gundam - RG - 1/144 - Fin Funnel Effect Set (Bandai Spirits)",
        url="https://solarisjapan.com/products/eff",
        price_original=85.0,
        currency="USD",
    )
    ev_eff = heuristic_evaluate(kit_nu, eff_item, "JP")
    assert ev_eff.is_match is False

    with db.connect() as conn:
        sol_row = dict(conn.execute("SELECT * FROM stores WHERE slug = 'solaris_jp'").fetchone())
    mkt_hcm = MarketIndexService(db)
    mkt_hcm.ingest_store_items(
        sol_row,
        [RawListing(external_id="hcm1", title="RX-93 Nu Gundam - HCM Pro - 33-00 - 1/200 (Bandai)", url="https://solaris/hcm1", price_original=40.0, currency="USD")],
    )
    mkt_hcm.relink_identity("solaris_jp", "hcm1", identified_name="HCM Pro 1/200 RX-93 Nu Gundam", identified_grade="OTHER", is_valid=True)
    with db.connect() as conn:
        assert conn.execute("SELECT is_valid FROM market_offers WHERE external_id = 'hcm1'").fetchone()["is_valid"] == 0


async def test_partial_catalog_block_marks_incomplete_and_preserves_prior_cache_items(tmp_path: Path):
    """Si fetch_catalog se bloquea en página 2, marca is_complete=False y fusiona con ítems previos sin borrar stock de páginas posteriores."""
    import httpx
    import respx
    from pricehunter.services.scanner import ScanService

    db = Database(tmp_path / "partial_cat.db")
    seed_initial_data(db)
    scanner = ScanService(db)
    with db.connect() as conn:
        st = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gundamstore_ar'").fetchone())
        st_id = int(st["id"])
        cfg = json.dumps({"catalog_url": "https://www.gundamstoreargentina.com/disponibles?sort=price_ascending", "catalog_max_pages": 4, "catalog_cache_hours": 1})
        conn.execute("UPDATE stores SET config_json = ?, enabled = 1 WHERE id = ?", (cfg, st_id))
        st["config_json"] = cfg

    # Guardar caché previo con 2 productos (pág 1 y pág 2)
    scanner._save_store_catalog_cache(
        st_id,
        {
            "fetched_at": "2020-01-01T00:00:00+00:00",
            "mode": "catalog_url",
            "catalog_url": "https://www.gundamstoreargentina.com/disponibles?sort=price_ascending",
            "queries": [],
            "pages": 2,
            "is_complete": True,
            "blocked_until": "",
            "items_count": 2,
            "in_stock_count": 2,
            "items": [
                RawListing(external_id="p1_item", title="1/144 HG Aerial", url="https://www.gundamstoreargentina.com/p/aerial", price_original=70000, currency="ARS").model_dump(),
                RawListing(external_id="p2_vidar", title="1/100 MG Gundam Vidar", url="https://www.gundamstoreargentina.com/p/vidar", price_original=250000, currency="ARS").model_dump(),
            ],
        },
    )

    page1_html = """
    <html><head>
      <link rel="next" href="https://www.gundamstoreargentina.com/disponibles?page=2" />
      <script type="application/ld+json">
      {"@type":"ItemList","itemListElement":[{"@type":"ListItem","item":{"@type":"Product","name":"1/144 HG Aerial","url":"https://www.gundamstoreargentina.com/p/aerial","offers":{"price":"69000","priceCurrency":"ARS","availability":"InStock"}}}]}
      </script>
    </head><body></body></html>
    """
    with respx.mock(assert_all_called=False) as mock:
        mock.get("https://www.gundamstoreargentina.com/disponibles?sort=price_ascending").mock(
            return_value=httpx.Response(200, text=page1_html)
        )
        mock.get("https://www.gundamstoreargentina.com/disponibles?page=2&sort=price_ascending").mock(
            return_value=httpx.Response(403, text="blocked")
        )
        async with httpx.AsyncClient() as client:
            # Acelerar test evitando sleep de 3s
            from pricehunter.connectors.base import BaseConnector
            orig_delay = BaseConnector.rate_limit_delay
            BaseConnector.rate_limit_delay = 0.0
            try:
                items, err, from_cache, pages = await scanner.get_or_refresh_store_catalog(client, st, "JPFans", force_refresh=True)
            finally:
                BaseConnector.rate_limit_delay = orig_delay

    assert err is None
    assert from_cache is False
    assert pages == 1
    meta = scanner._load_store_catalog_cache(st_id)
    assert meta["is_complete"] is False
    titles = {i.title for i in items}
    # Conservó MG Vidar de la página 2 previa y actualizó HG Aerial de la página 1
    assert "1/100 MG Gundam Vidar" in titles
    assert "1/144 HG Aerial" in titles


def test_amiami_plaza_japan_connectors_and_oneshot_store_migration(tmp_path: Path):
    """Valida AmiAmi API JSON, Plaza Japan BigCommerce HTML (stock vs OOS/Pre-Order + JAN URL), envío directo 0% proxy y migración única."""
    from pricehunter.connectors.jp_stores import AmiAmiConnector, PlazaJapanConnector
    from pricehunter.services.landed_cost import DIRECT_SHIP_ADAPTERS

    assert "amiami" in DIRECT_SHIP_ADAPTERS
    assert "plaza_japan" in DIRECT_SHIP_ADAPTERS

    # 1. AmiAmi JSON parsing: distingue pre-owned vs nuevo y stock vs order_closed
    aa = AmiAmiConnector({"slug": "amiami", "name": "AmiAmi", "region": "JP", "currency": "JPY", "base_url": "https://www.amiami.com", "config_json": "{}"})
    aa_items = aa.parse_api_items(
        {
            "items": [
                {
                    "gcode": "TOY-GDM-6010-R",
                    "gname": "HG 1/144 Darilbalde Plastic Model",
                    "min_price": 1480,
                    "c_price_taxed": 2090,
                    "instock_flg": 1,
                    "order_closed_flg": 0,
                    "condition_flg": 1,
                    "thumb_url": "/images/product/thumb/223/TOY-GDM-6010.jpg",
                },
                {
                    "gcode": "TOY-GDM-9999",
                    "gname": "RG 1/144 Closed Preorder Kit",
                    "min_price": 4500,
                    "c_price_taxed": 4500,
                    "instock_flg": 1,
                    "order_closed_flg": 1,
                    "condition_flg": 0,
                    "thumb_url": "/images/product/thumb/999.jpg",
                },
            ]
        }
    )
    assert len(aa_items) == 2
    assert aa_items[0].external_id == "TOY-GDM-6010-R"
    assert aa_items[0].price_original == 1480.0
    assert aa_items[0].in_stock is True
    assert aa_items[0].condition_hint == "opened_unbuilt"
    assert aa_items[0].url == "https://www.amiami.com/eng/detail/?gcode=TOY-GDM-6010-R"
    assert aa_items[1].in_stock is False

    # 2. Plaza Japan BigCommerce HTML: limpia ?searchuuid=, conserva JAN en URL y distingue Add to Cart vs Out of stock / Pre-Order
    pj = PlazaJapanConnector({"slug": "plaza_japan", "name": "Plaza Japan", "region": "JP", "currency": "JPY", "base_url": "https://www.plazajapan.com", "config_json": "{}"})
    pj_html = """
    <ul class="productGrid">
      <li class="product">
        <article class="card" data-product-id="118530">
          <h4 class="card-title"><a href="https://www.plazajapan.com/4573102633552/?searchuuid=abc">Bandai HG 1/144 Darilbalde Plastic Model</a></h4>
          <span class="price price--withoutTax">JPY1,750</span>
          <a class="button">Add to Cart</a>
          <img data-src="https://cdn.example/daril.jpg" src="loading.svg" />
        </article>
      </li>
      <li class="product">
        <article class="card" data-product-id="999999">
          <h4 class="card-title"><a href="https://www.plazajapan.com/4573102999999/?searchuuid=abc">Bandai RG Unicorn Out</a></h4>
          <span class="price price--withoutTax">JPY4,500</span>
          <a class="button">Out of stock</a>
        </article>
      </li>
    </ul>
    """
    pj_items = pj.parse_html(pj_html)
    assert len(pj_items) == 2
    assert pj_items[0].url == "https://www.plazajapan.com/4573102633552/"
    assert pj_items[0].price_original == 1750.0
    assert pj_items[0].in_stock is True
    assert pj_items[0].image_url == "https://cdn.example/daril.jpg"
    assert pj_items[1].in_stock is False

    # 3. Migración única en seed_initial_data: agrega las 5 nuevas tiendas 1 sola vez en BD existente y respeta borrados posteriores
    db = Database(tmp_path / "mig_stores.db")
    seed_initial_data(db)
    with db.connect() as conn:
        # Simular BD previa (antes de la migración) eliminando las 5 nuevas y el flag, más una vieja borrada por el usuario
        conn.execute("DELETE FROM stores WHERE slug IN ('amiami', 'plaza_japan', 'hobbiesmoron_ar', 'shibuya_ar', 'geekon_ar', 'yokaianime_ar')")
        conn.execute("DELETE FROM app_settings WHERE key = 'migration_stores_20261226_v1'")
    res1 = seed_initial_data(db)
    assert res1["stores_added"] == 5
    with db.connect() as conn:
        slugs = {r["slug"] for r in conn.execute("SELECT slug FROM stores").fetchall()}
        assert {"amiami", "plaza_japan", "hobbiesmoron_ar", "shibuya_ar", "geekon_ar"}.issubset(slugs)
        # Si luego el usuario borra geekon_ar, una segunda ejecución de seed_initial_data NO debe restaurarla
        conn.execute("DELETE FROM stores WHERE slug = 'geekon_ar'")
    res2 = seed_initial_data(db)
    assert res2["stores_added"] == 0
    with db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM stores WHERE slug = 'geekon_ar'").fetchone()[0] == 0


def test_yahoo_auctions_jp_connector_and_dead_store_cleanup_migration(tmp_path: Path):
    """Valida YahooAuctionsJPConnector (__NEXT_DATA__ Compra Ya, descarte 3D/subasta sin即決) y migración v2 que limpia tiendas bloqueadas."""
    from pricehunter.connectors.jp_stores import YahooAuctionsJPConnector

    ya = YahooAuctionsJPConnector(
        {"slug": "yahoo_auctions_jp", "name": "Yahoo! Auctions JP", "region": "JP", "currency": "JPY", "base_url": "https://auctions.yahoo.co.jp", "config_json": "{}"},
        proxy_name="JPFans",
    )
    nd_payload = {
        "props": {
            "pageProps": {
                "initialState": {
                    "search": {
                        "items": {
                            "listing": {
                                "items": [
                                    {
                                        "auctionId": "x111",
                                        "title": "未組立 BANDAI HG 1/144 ダリルバルデ ガンプラ",
                                        "price": 1650,
                                        "buyNowPrice": 1650,
                                        "isFixedPrice": True,
                                        "seller": {"displayName": "ホビーショップ", "isStore": True},
                                        "imageUrl": "https://img.example/daril.jpg",
                                    },
                                    {
                                        "auctionId": "x222",
                                        "title": "ANUBIS 1/144 HG ダリルバルデ 用 改造パーツ 3Dプリント品",
                                        "price": 2580,
                                        "buyNowPrice": 2580,
                                        "isFixedPrice": True,
                                        "seller": {"displayName": "********", "isStore": False},
                                    },
                                    {
                                        "auctionId": "x333",
                                        "title": "HG 1/144 ダリルバルデ (Solo puja sin Compra Ya)",
                                        "price": 500,
                                        "buyNowPrice": 0,
                                        "isFixedPrice": False,
                                        "isFleamarketItem": False,
                                        "seller": {"displayName": "********", "isStore": False},
                                    },
                                ]
                            }
                        }
                    }
                }
            }
        }
    }
    html = f'<html><head><script id="__NEXT_DATA__" type="application/json">{json.dumps(nd_payload)}</script></head><body></body></html>'
    items = ya.parse_html(html)
    assert len(items) == 1
    assert items[0].external_id == "x111"
    assert items[0].price_original == 1650.0
    assert items[0].seller_type == "retail_store"
    assert "jpfans.com" in items[0].proxy_url
    assert items[0].url == "https://page.auctions.yahoo.co.jp/jp/auction/x111"

    # Migración v2 sobre BD existente: agrega yahoo_auctions_jp y elimina las 5 tiendas bloqueadas desactivadas
    db = Database(tmp_path / "mig_v2.db")
    seed_initial_data(db)
    with db.connect() as conn:
        conn.execute("DELETE FROM stores WHERE slug = 'yahoo_auctions_jp'")
        conn.execute("UPDATE stores SET enabled = 0 WHERE slug IN ('surugaya_jp', 'surugaya_en', 'mercari_jp', 'jdirect_shopping', 'amazon_jp')")
        conn.execute("DELETE FROM app_settings WHERE key = 'migration_stores_20261226_v2'")
    seed_initial_data(db)
    with db.connect() as conn:
        slugs = {r["slug"] for r in conn.execute("SELECT slug FROM stores").fetchall()}
        assert "yahoo_auctions_jp" in slugs
        for dead in ("surugaya_jp", "surugaya_en", "mercari_jp", "jdirect_shopping", "amazon_jp"):
            assert dead not in slugs


def test_market_japanese_translation_and_noise_filter(tmp_path: Path):
    """Traduce por lote títulos JP en Mercado Global (cacheado en listing_identities) y filtra bootlegs/armas JP."""
    from pricehunter.services.market_index import MarketIndexService, has_cjk, is_accessory_or_tool

    # 1. Ruido japonés determinístico (0 tokens)
    assert is_accessory_or_tool("RG 1/144 RX-78-2 ガンダム Ver.2.0用武器セット")
    assert is_accessory_or_tool("MG 1/100 互換品 Kosmos ガンダム・ヴィダール用 LEDユニット 本体無し")
    assert is_accessory_or_tool("1/144 HG ガンダムアスタロト 海外他社製")
    assert not is_accessory_or_tool("HGUC 1/144 ギラ・ドーガ(レズン・シュナイダー専用機)")

    # 2. Traducción batch cacheada en listing_identities + unificación con oferta AR
    db = Database(tmp_path / "mkt_jp_tr.db")
    seed_initial_data(db)
    db.set_setting("ai", {"enabled": True, "api_key": "fake-key", "model": "gemini-3.5-flash-lite"})
    with db.connect() as conn:
        ya_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'yahoo_auctions_jp'").fetchone())
        ar_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gunpla_ar'").fetchone())

    idx = MarketIndexService(db)
    idx.ingest_store_items(
        ya_store,
        [
            RawListing(
                external_id="ya1",
                title="HGUC 1/144 ギラ・ドーガ(レズン・シュナイダー専用機) 未組立",
                url="https://page.auctions.yahoo.co.jp/jp/auction/ya1",
                price_original=3800.0,
                currency="JPY",
                in_stock=True,
            ),
            RawListing(
                external_id="ya2",
                title="HG 1/144 デュエルブリッツガンダム SEED FREEDOM",
                url="https://page.auctions.yahoo.co.jp/jp/auction/ya2",
                price_original=2600.0,
                currency="JPY",
                in_stock=True,
            ),
            RawListing(
                external_id="ya3",
                title="HG 1/144 ギャンシュトローム ＆ デュエルブリッツガンダム",
                url="https://page.auctions.yahoo.co.jp/jp/auction/ya3",
                price_original=5500.0,
                currency="JPY",
                in_stock=True,
            ),
        ],
    )
    idx.ingest_store_items(
        ar_store,
        [
            RawListing(
                external_id="ar1",
                title="Bandai HGCE 1/144 Duel Blitz Gundam Model Kit",
                url="https://gunpla.com.ar/duel-blitz",
                price_original=92000.0,
                currency="ARS",
                in_stock=True,
            ),
        ],
    )

    clf = AIClassifier(db)
    fake_json = json.dumps(
        {
            "items": [
                {"i": 0, "n": "HG 1/144 Geara Doga (Rezin Schnyder Custom)", "g": "HG", "ok": True},
                {"i": 1, "n": "HG 1/144 Duel Blitz Gundam", "g": "HG", "ok": True},
                {"i": 2, "n": "", "g": "HG", "ok": False},
            ]
        }
    )
    with patch.object(AIClassifier, "_invoke_with_fallback", return_value=(fake_json, "gemini-3.5-flash-lite")):
        res = clf.translate_japanese_market_offers(max_batches=2, batch_size=35)
    assert res["translated"] == 2
    assert res["invalidated"] == 1
    assert res["ai_calls"] == 1

    idx.recanonicalize_all()
    grouped = idx.list_grouped(only_in_stock=True, limit=50)
    by_key = {m["canonical_key"]: m for m in grouped["items"]}

    # Geara Doga traducido sin caracteres JP
    assert any("Geara Doga" in m["name"] for m in grouped["items"])
    assert not any(has_cjk(m["name"]) for m in grouped["items"])
    # Duel Blitz JP se unificó automáticamente con Gunpla AR en la misma fila
    assert "hg|blitz|duel" in by_key
    assert by_key["hg|blitz|duel"]["stores_count"] == 2
    assert by_key["hg|blitz|duel"]["best_ar"] is not None
    assert by_key["hg|blitz|duel"]["best_jp"] is not None

    # Segunda pasada: 0 llamadas IA porque quedó cacheado en listing_identities
    with patch.object(AIClassifier, "_invoke_with_fallback", side_effect=AssertionError("No debe volver a llamar IA")):
        res2 = clf.translate_japanese_market_offers(max_batches=2, batch_size=35)
    assert res2["ai_calls"] == 0

    # 3. Sub-grados HG (HGAGE, HGI-BO, HGRC, HGGB), filtro de libros 'Gundam Weapons' y caducidad 72h
    from pricehunter.services.market_index import canonicalize_title

    for title_sample in (
        "Age AGE-1 Gundam AGE-1 Normal HGAGE",
        "ASW-G-08 Gundam Barbatos Lupus Rex HGI-BO",
        "Gundam Reconguista in G G-Lucifer HGRC",
        "GPB-04B Beargguy HGGB",
    ):
        ck, cname, gr, sc = canonicalize_title(title_sample)
        assert gr == "HG", f"{title_sample} -> {gr}"
        assert sc == "1/144"
        assert "hgage" not in ck and "hgi-bo" not in ck and "hgrc" not in ck and "hggb" not in ck
    assert is_accessory_or_tool("Gundam Weapons Char's Counter Attack")

    # Simular oferta vieja (>72h) en la misma tienda con otra oferta fresca -> recanonicalize_all la marca in_stock=0
    with db.connect() as conn:
        conn.execute(
            "UPDATE market_offers SET last_seen_at = '2026-12-20T00:00:00+00:00', in_stock = 1 WHERE external_id = 'ya1'"
        )
    idx.recanonicalize_all()
    with db.connect() as conn:
        st_old = conn.execute("SELECT in_stock FROM market_offers WHERE external_id = 'ya1'").fetchone()["in_stock"]
        st_new = conn.execute("SELECT in_stock FROM market_offers WHERE external_id = 'ya2'").fetchone()["in_stock"]
    assert st_old == 0
    assert st_new == 1


def test_bandai_master_catalog_linking_jan_enrichment_and_0_token_optimize(tmp_path: Path):
    """Valida extracción JAN-13/partNo, catálogo maestro Bandai, enlazado 0-tokens y optimización sin IA."""
    from pricehunter.services.bandai_msrp import extract_bandai_part_no, extract_jan_code, is_valid_ean13
    from pricehunter.services.catalog_service import CatalogService
    from pricehunter.services.market_index import MarketIndexService

    # 1. Utilidades JAN-13 y Bandai partNo
    assert is_valid_ean13("4573102653222")
    assert not is_valid_ean13("4573102653229")
    assert extract_jan_code("https://www.plazajapan.com/4573102616050/") == "4573102616050"
    assert extract_jan_code("https://hadouken.com.ar/model-kit/80918-bandai-4573102691927.html") == "4573102691927"
    assert extract_jan_code("https://www.hlj.com/1-144-scale-rg-sazabi-banh616050-up", "", "BANH616050") == "4573102616050"
    assert extract_jan_code("", "", "BANS65024") == "4573102650245"
    assert extract_bandai_part_no("Figura Gundam Mobile Suit - Gundam Epyon (2655094) - Bandai") == "2655094"

    # 2. Ingesta del catálogo maestro (formato gunpla-db products.json)
    db = Database(tmp_path / "catalog_master.db")
    seed_initial_data(db)
    cat = CatalogService(db)
    res_ing = cat.ingest_products_payload(
        [
            {
                "id": "1097",
                "nameJp": "RG 1/144 ガンダムエピオン",
                "nameEn": "RG 1/144 GUNDAM EPYON",
                "partNo": "2655094",
                "releaseDate": "2023-09-30",
                "brand": "RG",
                "series": "新機動戦記ガンダムW",
            },
            {
                "id": "1882",
                "nameJp": "HG 1/144 ザクII F型 ソラリ機 (復讐のレクイエム)",
                "nameEn": "HG 1/144 ZAKU II F TYPE SOLARI (RFV)",
                "partNo": "2725233",
                "releaseDate": "2024-10-19",
                "brand": "HG",
                "series": "機動戦士ガンダム 復讐のレクイエム",
            },
            {
                "id": "2938",
                "nameJp": "MG 1/100 ガンダムヴィダール",
                "nameEn": "MG 1/100 GUNDAM VIDAR",
                "partNo": "2745391",
                "releaseDate": "2025-03-22",
                "brand": "MG",
                "series": "機動戦士ガンダム 鉄血のオルフェンズ",
            },
        ]
    )
    assert res_ing["upserted"] == 3
    assert cat.count() == 3

    # 3. Enlazado automático 0-tokens en Mercado Global (partNo AR + JP katakana + enriquecimiento JAN)
    with db.connect() as conn:
        ar_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'gunpla_ar'").fetchone())
        pj_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'plaza_japan'").fetchone())
        ya_store = dict(conn.execute("SELECT * FROM stores WHERE slug = 'yahoo_auctions_jp'").fetchone())

    idx = MarketIndexService(db)
    # Oferta AR sin grado/escala pero con partNo 2725233 (Zaku II F Type Solari)
    idx.ingest_store_items(
        ar_store,
        [
            RawListing(
                external_id="ar-solari",
                title="Figura Bandai Gundam Zaku Solari (2725233)",
                url="https://gunpla.com.ar/zaku-solari",
                price_original=74000.0,
                currency="ARS",
                in_stock=True,
            ),
        ],
    )
    # Oferta JP en japonés puro en Yahoo Auctions + oferta Plaza Japan con JAN-13 en la URL
    idx.ingest_store_items(
        ya_store,
        [
            RawListing(
                external_id="ya-solari",
                title="HG 1/144 ザクII F型 ソラリ機 未組立 新品",
                url="https://page.auctions.yahoo.co.jp/jp/auction/ya-solari",
                price_original=2100.0,
                currency="JPY",
                in_stock=True,
            ),
        ],
    )
    idx.ingest_store_items(
        pj_store,
        [
            RawListing(
                external_id="pj-solari",
                title="Bandai HG 1/144 Zaku II F Type Solari (RFV) Plastic Model",
                url="https://www.plazajapan.com/4573102667021/",
                price_original=2090.0,
                currency="JPY",
                in_stock=True,
            ),
        ],
    )

    grouped = idx.list_grouped(q="solari", only_in_stock=True, limit=20)
    assert len(grouped["items"]) == 1
    sol = grouped["items"][0]
    assert sol["grade"] == "HG"
    assert sol["stores_count"] == 3
    assert sol["jan_code"] == "4573102667021"
    assert sol["part_no"] == "2725233"
    assert sol["mold_year"] == 2024
    # Verificar que el catálogo maestro también quedó enriquecido automáticamente con el JAN-13
    search_hits = cat.search("2725233")
    assert len(search_hits) == 1
    assert search_hits[0]["jan_code"] == "4573102667021"

    # 4. optimize_search_queries resuelve desde el catálogo maestro Bandai con 0 tokens IA y katakana real
    clf = AIClassifier(db)
    plan, src = clf.optimize_search_queries("MG 1/100 Gundam Vidar")
    assert src == "catalog_bandai"
    assert plan.query_jp == "MG 1/100 ガンダムヴィダール"
    assert plan.mold_year == 2025
    assert plan.grade == "MG"

    # 5. Guardia contra alucinaciones de corte de entrenamiento ("no tiene lanzamiento MG oficial")
    db.set_setting("ai", {"enabled": True, "api_key": "fake-key", "model": "gemini-3.5-flash-lite"})
    kit_bl = {
        "id": 99,
        "name": "MG 1/100 Gundam Barbatos Lupus",
        "grade": "MG",
        "scale": "1/100",
        "required_keywords": ["barbatos", "lupus", "mg"],
        "excluded_keywords": ["1/144", "hg", "rex"],
    }
    hadouken_item = RawListing(
        external_id="had-bl",
        title="Bandai Hobby - Mobile Suit Gundam: Iron-Blooded Orphans - MG 1/100 Gundam Barbatos Lupus Model Kit",
        url="https://hadouken.com.ar/mg-barbatos-lupus",
        price_original=330000.0,
        currency="ARS",
        seller_name="Hadouken (AR)",
        in_stock=True,
    )
    hallucinated_resp = json.dumps(
        {
            "v": [
                {
                    "i": 0,
                    "m": False,
                    "b": True,
                    "c": "new_unbuilt",
                    "s": "retail_store",
                    "r": "Barbatos Lupus no tiene lanzamiento MG oficial de Bandai",
                    "img": False,
                    "k": "",
                    "g": "",
                }
            ]
        }
    )
    with patch.object(AIClassifier, "_invoke_with_fallback", return_value=(hallucinated_resp, "gemini-3.5-flash-lite")):
        out_map, _, _, _ = clf._call_gemini_compact_batch(
            kit_bl,
            [(0, {"region": "AR", "slug": "hadouken_ar"}, hadouken_item, "h1", ListingEvaluation(is_match=True, is_authentic_bandai=True, condition="new_unbuilt", seller_type="retail_store", confidence=0.85, reason="ok"))],
            {"api_key": "fake-key", "model": "gemini-3.5-flash-lite"},
        )
    assert 0 not in out_map

    # 6. Auto-higiene de init_schema purga rechazos alucinados previos en ai_cache
    with db.connect() as conn:
        conn.execute(
            """
            INSERT INTO ai_cache (cache_hash, kit_id, is_match, is_authentic_bandai, condition, seller_type, confidence, reason, model_used, created_at)
            VALUES ('hal-key', 99, 0, 1, 'new_unbuilt', 'retail_store', 0.95, 'Barbatos Lupus no tiene lanzamiento MG oficial de Bandai', 'gemini-3.5-flash-lite', '2026-12-30T00:00:00Z')
            """
        )
    db.init_schema()
    with db.connect() as conn:
        row = conn.execute("SELECT 1 FROM ai_cache WHERE cache_hash = 'hal-key'").fetchone()
    assert row is None


