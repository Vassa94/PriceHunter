"""Clase base y utilidades compartidas para conectores de tiendas."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import re
from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlparse, urlunparse

import httpx

from pricehunter.db.models import ConditionType, RawListing, SellerType

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
    "Accept-Language": "es-AR,es;q=0.9,en-US;q=0.8,ja;q=0.7",
}

OFFICIAL_JP_SHOPS = (
    "駿河屋",
    "suruga-ya",
    "surugaya",
    "まんだらけ",
    "mandarake",
    "ブックオフ",
    "bookoff",
    "book-off",
    "あみあみ",
    "amiami",
    "イエローサブマリン",
    "ホビーオフ",
    "hobbyoff",
    "amazon.co.jp",
    "bandai",
    "バンダイ",
    "joshin",
    "ヨドバシ",
    "ビックカメラ",
)

ANTIBOT_MARKERS = (
    "captcha",
    "robot check",
    "validatecaptcha",
    "cf-challenge",
    "just a moment...",
    "access denied",
)


class ConnectorBlockedError(RuntimeError):
    """Se dispara si la tienda devuelve un desafío anti-bot/CAPTCHA."""


def parse_jpy_price(text: str) -> float | None:
    """Extrae precio en yenes de cadenas como '¥9,200', '3,080円' o 'JPY 4500'."""
    if not text:
        return None
    cleaned = text.replace("\u00a0", " ").replace("￥", "¥")
    match = re.search(r"(\d[\d,]{1,9})\s*(?:円|jpy|yen)?", cleaned, re.IGNORECASE)
    if not match:
        return None
    digits = match.group(1).replace(",", "")
    try:
        val = float(digits)
        return val if val >= 100 else None
    except ValueError:
        return None


def parse_ars_price(text: str) -> float | None:
    """Extrae precio en pesos argentinos de formatos como '$98.855', '$ 135.000,50' o '98855'."""
    if not text:
        return None
    cleaned = text.replace("\u00a0", " ").strip()
    # Captura bloque numérico con separadores de miles y decimales opcionales
    match = re.search(r"(\d{1,3}(?:\.\d{3})+(?:,\d{1,2})?|\d+(?:[.,]\d{1,2})?)", cleaned)
    if not match:
        return None
    raw = match.group(1)
    if "." in raw and "," in raw:
        # Formato AR estándar: 135.000,50
        normalized = raw.replace(".", "").replace(",", ".")
    elif "." in raw:
        parts = raw.split(".")
        # Si el último grupo tiene 3 dígitos (ej. 98.855), es separador de miles
        if all(len(p) == 3 for p in parts[1:]):
            normalized = raw.replace(".", "")
        else:
            normalized = raw
    elif "," in raw:
        parts = raw.split(",")
        if len(parts[-1]) == 2:
            normalized = raw.replace(",", ".")
        else:
            normalized = raw.replace(",", "")
    else:
        normalized = raw
    try:
        val = float(normalized)
        return val if val >= 1000 else None
    except ValueError:
        return None


def make_external_id(store_slug: str, url: str, fallback: str = "") -> str:
    source = (url or fallback).strip()
    return hashlib.sha1(f"{store_slug}:{source}".encode("utf-8")).hexdigest()[:20]


def detect_jp_seller_type(seller_name: str, extra_keywords: list[str] | None = None) -> SellerType:
    low = (seller_name or "").lower()
    if not low:
        return "unknown"
    keywords = list(OFFICIAL_JP_SHOPS) + [k.lower() for k in (extra_keywords or [])]
    if any(k in low for k in keywords):
        return "official_shop"
    if any(w in low for w in ("shop", "store", "公式", "ストア", "本店", "ホビー", "玩具")):
        return "retail_store"
    return "private_reseller"


def detect_condition_hint(title: str) -> ConditionType:
    low = (title or "").lower()
    if any(w in low for w in ("ジャンク", "junk", "パーツのみ", "部品取り", "repuesto", "incompleto", "faltante")):
        return "junk_parts"
    if any(w in low for w in ("組立済", "組み立て済", "完成品", "塗装済", "armado", "ensamblado")):
        return "built"
    if any(w in low for w in ("デカール", "decal", "水転写", "エッチング", "metal parts", "manual", "説明書", "箱のみ")):
        return "accessory_only"
    if any(w in low for w in ("未組立", "未組み立て", "新品", "未開封", "nuevo", "sellado", "unbuilt")):
        return "new_unbuilt"
    if any(w in low for w in ("中古", "開封", "used", "usado")):
        return "opened_unbuilt"
    return "unknown"


def build_proxy_url(original_url: str, proxy_name: str = "JPFans") -> str:
    """Construye un link directo para abrir la publicación japonesa en el proxy configurado."""
    if not original_url:
        return ""
    proxy = (proxy_name or "JPFans").strip().lower()
    encoded = quote_plus(original_url)
    if proxy == "jpfans":
        return f"https://www.jpfans.com/search?keyword={encoded}"
    if proxy == "buyee":
        return f"https://buyee.jp/item/search/query/{encoded}"
    if proxy == "zenmarket":
        return f"https://zenmarket.jp/en/search.aspx?q={encoded}"
    return original_url


def check_not_blocked(html: str, status_code: int) -> None:
    if status_code in (403, 429, 503):
        raise ConnectorBlockedError(f"HTTP {status_code} (posible rate-limit o protección anti-bot)")
    snippet = (html or "")[:6000].lower()
    if any(marker in snippet for marker in ANTIBOT_MARKERS):
        raise ConnectorBlockedError("Página protegida por verificación anti-bot/CAPTCHA")


class BaseConnector(ABC):
    """Interfaz base para cualquier tienda japonesa o argentina."""

    timeout_seconds: float = 18.0
    rate_limit_delay: float = 0.6

    def __init__(self, store_row: dict[str, Any], proxy_name: str = "JPFans") -> None:
        self.store = store_row
        self.slug: str = store_row["slug"]
        self.name: str = store_row["name"]
        self.region: str = store_row["region"]
        self.currency: str = store_row["currency"]
        self.base_url: str = store_row["base_url"].rstrip("/")
        self.search_url_template: str = store_row.get("search_url_template", "")
        self.official_sellers_only: bool = bool(store_row.get("official_sellers_only", 0))
        self.proxy_name = proxy_name
        raw_cfg = store_row.get("config_json", "{}")
        if isinstance(raw_cfg, str):
            try:
                self.config: dict[str, Any] = json.loads(raw_cfg or "{}")
            except json.JSONDecodeError:
                self.config = {}
        else:
            self.config = dict(raw_cfg or {})

    async def fetch_text(
        self,
        client: httpx.AsyncClient,
        url: str,
        *,
        headers: dict[str, str] | None = None,
    ) -> str:
        req_headers = dict(DEFAULT_HEADERS)
        if headers:
            req_headers.update(headers)
        await asyncio.sleep(self.rate_limit_delay)
        resp = await client.get(url, headers=req_headers, timeout=self.timeout_seconds, follow_redirects=True)
        check_not_blocked(resp.text, resp.status_code)
        resp.raise_for_status()
        return resp.text

    def resolve_url(self, href: str) -> str:
        return urljoin(self.base_url + "/", href or "")

    def get_catalog_url(self) -> str:
        return str(self.config.get("catalog_url") or "").strip()

    @staticmethod
    def build_paginated_url(
        catalog_url: str,
        page: int,
        *,
        page_param: str = "page",
        extra_params: dict[str, str] | None = None,
    ) -> str:
        parsed = urlparse(catalog_url.strip())
        pairs = [
            (k, v)
            for k, v in parse_qsl(parsed.query, keep_blank_values=True)
            if k.lower() not in ("mpage", page_param.lower(), "results_only")
        ]
        if page > 1:
            pairs.append((page_param, str(page)))
            if extra_params:
                for ek, ev in extra_params.items():
                    pairs.append((ek, ev))
        return urlunparse(parsed._replace(query=urlencode(pairs)))

    async def fetch_catalog(
        self,
        client: httpx.AsyncClient,
        catalog_url: str | None = None,
        max_pages: int = 8,
    ) -> tuple[list[RawListing], int]:
        """Descarga un catálogo completo paginado (1 sola pasada para todos los kits)."""
        base_cat = (catalog_url or self.get_catalog_url()).strip()
        if not base_cat or not hasattr(self, "parse_html"):
            return [], 0

        combined: list[RawListing] = []
        seen: set[str] = set()
        pages_fetched = 0
        limit_pages = max(1, min(int(max_pages or 8), 25))

        for page in range(1, limit_pages + 1):
            url = self.build_paginated_url(base_cat, page)
            try:
                html = await self.fetch_text(client, url)
            except httpx.HTTPStatusError as exc:
                if page > 1 and exc.response is not None and exc.response.status_code == 404:
                    break
                raise
            pages_fetched += 1
            items: list[RawListing] = self.parse_html(html, max_results=200)  # type: ignore[attr-defined]
            new_cnt = 0
            for it in items:
                if it.external_id in seen:
                    continue
                seen.add(it.external_id)
                combined.append(it)
                new_cnt += 1
            if new_cnt == 0:
                break
        return combined, pages_fetched

    @abstractmethod
    async def search(
        self,
        client: httpx.AsyncClient,
        query: str,
        max_results: int = 12,
    ) -> list[RawListing]:
        """Ejecuta una búsqueda en la tienda y devuelve listados normalizados."""
