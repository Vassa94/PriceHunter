"""Registro de conectores por tipo de adaptador."""

from __future__ import annotations

from typing import Any

from pricehunter.connectors.ar_stores import (
    GenericJsonLdConnector,
    MercadoLibreARConnector,
    ShopifyConnector,
    TiendanubeConnector,
    WooCommerceConnector,
)
from pricehunter.connectors.base import BaseConnector
from pricehunter.connectors.jp_stores import (
    AmazonJPConnector,
    AmiAmiConnector,
    HLJConnector,
    JDirectShoppingConnector,
    MandarakeConnector,
    MercariJPConnector,
    PlazaJapanConnector,
    SurugayaENConnector,
    SurugayaJPConnector,
)

ADAPTER_MAP: dict[str, type[BaseConnector]] = {
    "surugaya_jp": SurugayaJPConnector,
    "surugaya_en": SurugayaENConnector,
    "mercari_jp": MercariJPConnector,
    "jdirect_shopping": JDirectShoppingConnector,
    "mandarake": MandarakeConnector,
    "amazon_jp": AmazonJPConnector,
    "hlj": HLJConnector,
    "amiami": AmiAmiConnector,
    "plaza_japan": PlazaJapanConnector,
    "mercadolibre_ar": MercadoLibreARConnector,
    "tiendanube": TiendanubeConnector,
    "woocommerce": WooCommerceConnector,
    "shopify": ShopifyConnector,
    "generic_jsonld": GenericJsonLdConnector,
}

AVAILABLE_ADAPTERS = [
    {"id": "tiendanube", "label": "Tiendanube (AR)", "region": "AR"},
    {"id": "woocommerce", "label": "WooCommerce (AR)", "region": "AR"},
    {"id": "shopify", "label": "Shopify (AR)", "region": "AR"},
    {"id": "generic_jsonld", "label": "Web genérica / Wix (JSON-LD)", "region": "AR"},
    {"id": "mercadolibre_ar", "label": "Mercado Libre Argentina", "region": "AR"},
    {"id": "amiami", "label": "AmiAmi Japan (API oficial · Nuevo + Pre-owned)", "region": "JP"},
    {"id": "plaza_japan", "label": "Plaza Japan (Directo · Osaka)", "region": "JP"},
    {"id": "surugaya_jp", "label": "Suruga-ya Japón", "region": "JP"},
    {"id": "surugaya_en", "label": "Suruga-ya Internacional (EN)", "region": "JP"},
    {"id": "mercari_jp", "label": "Mercari Japan (Shops + Particulares)", "region": "JP"},
    {"id": "jdirect_shopping", "label": "JDirectItems Shopping", "region": "JP"},
    {"id": "mandarake", "label": "Mandarake Japan", "region": "JP"},
    {"id": "amazon_jp", "label": "Amazon Japan", "region": "JP"},
    {"id": "hlj", "label": "HobbyLink Japan (HLJ)", "region": "JP"},
]


def get_connector(store_row: dict[str, Any], proxy_name: str = "JPFans") -> BaseConnector:
    adapter = store_row.get("adapter", "generic_jsonld")
    cls = ADAPTER_MAP.get(adapter, GenericJsonLdConnector)
    return cls(store_row, proxy_name=proxy_name)
