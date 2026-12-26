"""Clase base y utilidades compartidas para conectores de tiendas."""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import random
import re
from abc import ABC, abstractmethod
from typing import Any
from urllib.parse import parse_qsl, quote_plus, urlencode, urljoin, urlparse, urlunparse

import httpx
from bs4 import BeautifulSoup

from pricehunter.db.models import ConditionType, RawListing, SellerType

logger = logging.getLogger(__name__)

DEFAULT_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "es-AR,es;q=0.9,en-US;q=0.8,ja;q=0.7",
    "Upgrade-Insecure-Requests": "1",
    "Sec-Fetch-Dest": "document",
    "Sec-Fetch-Mode": "navigate",
    "Sec-Fetch-Site": "none",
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
    raw = html or ""
    snippet = raw[:6000].lower()
    # Páginas reales de tienda (>120 KB, ej. Wix de 4 MB) suelen incluir "captcha"/"recaptcha" en flags JS del <head>.
    # Un desafío CAPTCHA real siempre es una página liviana (<120 KB) o usa marcadores específicos (cf-challenge, validatecaptcha, etc.).
    is_full_storefront = len(raw) > 120_000 or (
        len(raw) > 50_000 and ("application/ld+json" in raw.lower() or "product" in snippet)
    )
    for marker in ANTIBOT_MARKERS:
        if marker in snippet:
            if marker == "captcha" and is_full_storefront:
                continue
            raise ConnectorBlockedError("Página protegida por verificación anti-bot/CAPTCHA")


class BaseConnector(ABC):
    """Interfaz base para cualquier tienda japonesa o argentina."""

    timeout_seconds: float = 18.0
    rate_limit_delay: float = 0.6
    DEFAULT_SWEEP_QUERIES: tuple[str, ...] = ("gundam",)
    default_sweep_max_results: int = 48
    default_cache_hours: float = 6.0
    uses_path_pagination: bool = False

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
        if self.rate_limit_delay > 0:
            await asyncio.sleep(self.rate_limit_delay + random.uniform(0.1, 0.45))
        resp = await client.get(url, headers=req_headers, timeout=self.timeout_seconds, follow_redirects=True)
        check_not_blocked(resp.text, resp.status_code)
        resp.raise_for_status()
        return resp.text

    def resolve_url(self, href: str) -> str:
        return urljoin(self.base_url + "/", href or "")

    def get_catalog_url(self) -> str:
        return str(self.config.get("catalog_url") or "").strip()

    def is_global_sweep_enabled(self) -> bool:
        """Todas las tiendas usan Barrido Global + Caché por defecto salvo que se desactive explícitamente."""
        if self.get_catalog_url():
            return True
        return bool(self.config.get("global_sweep", True))

    def get_sweep_queries(self) -> list[str]:
        raw = self.config.get("sweep_queries")
        if isinstance(raw, list):
            cleaned = [str(x).strip() for x in raw if str(x).strip()]
            if cleaned:
                return cleaned[:6]
        elif isinstance(raw, str) and raw.strip():
            cleaned = [x.strip() for x in raw.split(",") if x.strip()]
            if cleaned:
                return cleaned[:6]
        return list(self.DEFAULT_SWEEP_QUERIES)

    def get_cache_hours(self) -> float:
        try:
            raw = self.config.get("catalog_cache_hours")
            if raw is None or raw == "":
                return float(self.default_cache_hours)
            return max(0.5, min(float(raw), 168.0))
        except (TypeError, ValueError):
            return float(self.default_cache_hours)

    async def fetch_global_catalog(
        self,
        client: httpx.AsyncClient,
        *,
        max_pages: int = 8,
    ) -> tuple[list[RawListing], int, str, bool]:
        """Descarga 1 catálogo global de la tienda (URL de catálogo o barrido amplio secuencial).

        Devuelve (items, requests_made, mode, is_complete_catalog).
        """
        cat_url = self.get_catalog_url()
        if cat_url:
            items, pages = await self.fetch_catalog(client, catalog_url=cat_url, max_pages=max_pages)
            is_complete = not bool(getattr(self, "_last_catalog_partial", False))
            return items, pages, "catalog_url", is_complete

        queries = self.get_sweep_queries()
        combined: list[RawListing] = []
        seen: set[str] = set()
        reqs = 0
        last_exc: Exception | None = None

        for q in queries:
            try:
                batch = await self.search(client, q, max_results=self.default_sweep_max_results)
                reqs += 1
            except ConnectorBlockedError as exc:
                if combined:
                    # Conservar los ítems ya obtenidos antes del bloqueo
                    logger.warning("[%s] Bloqueo parcial en barrido tras %d ítems: %s", self.slug, len(combined), exc)
                    break
                raise
            except Exception as exc:
                last_exc = exc
                continue
            for it in batch:
                if it.external_id in seen:
                    continue
                seen.add(it.external_id)
                combined.append(it)

        if not combined and last_exc is not None:
            raise last_exc
        return combined, max(1, reqs), "global_sweep", False

    @staticmethod
    def build_path_paginated_url(catalog_url: str, page: int) -> str:
        """Construye URLs con paginación por ruta (/page/2/?...) típica de WordPress/WooCommerce."""
        parsed = urlparse(catalog_url.strip())
        clean_path = re.sub(r"/page/\d+/?$", "/", parsed.path or "/")
        if not clean_path.endswith("/"):
            clean_path += "/"
        target_path = clean_path if page <= 1 else f"{clean_path}page/{int(page)}/"
        return urlunparse(parsed._replace(path=target_path))

    @staticmethod
    def _is_path_paginated_url(url: str) -> bool:
        low = (url or "").lower()
        return bool(
            re.search(r"/page/\d+/?", low)
            or "/product-category/" in low
            or "/categoria-producto/" in low
            or "/shop/" in low
            or "/tienda/" in low
        )

    def extract_next_page_url(self, html: str, current_url: str, next_page: int) -> tuple[str | None, bool]:
        """Detecta dinámicamente el enlace a la página siguiente en el HTML.

        Devuelve (next_url, has_pagination_widget). Si has_pagination_widget es True y next_url es None,
        significa que el sitio mostró barra de paginación y ya estamos en la última página.
        """
        soup = BeautifulSoup(html, "lxml")

        # 1. Estándares explícitos <link rel="next"> y <a rel="next">
        for sel in (
            "link[rel='next'][href]",
            "a[rel='next'][href]",
            ".woocommerce-pagination a.next[href]",
            "a.next.page-numbers[href]",
            ".pagination a.next[href]",
            "nav.pagination a.next[href]",
            "a.next[href]",
            "a[aria-label*='siguiente' i][href]",
            "a[aria-label*='next' i][href]",
        ):
            el = soup.select_one(sel)
            if el and el.get("href"):
                href = str(el.get("href") or "").strip()
                if href and not href.startswith("#") and not href.lower().startswith("javascript:"):
                    return urljoin(current_url, href), True

        # 2. Buscar dentro de contenedores de paginación un link que apunte a /page/{next_page}/ o page={next_page}
        pag_containers = soup.select(
            ".woocommerce-pagination, nav.pagination, .pagination, .page-numbers, .nav-links, ul.page-list"
        )
        has_widget = bool(pag_containers)
        num_str = str(int(next_page))
        path_re = re.compile(rf"/page/{num_str}(?:/|\?|$)", re.I)
        query_re = re.compile(rf"[?&](?:page|paged|p)={num_str}(?:&|$)", re.I)

        for box in pag_containers:
            for a in box.select("a[href]"):
                href = str(a.get("href") or "").strip()
                if not href or href.startswith("#") or href.lower().startswith("javascript:"):
                    continue
                full = urljoin(current_url, href)
                if path_re.search(full) or query_re.search(full) or a.get_text(strip=True) == num_str:
                    return full, True

        return None, has_widget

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
            if k.lower() not in ("mpage", page_param.lower(), "results_only", "scrolltoproduct")
        ]
        if page > 1:
            pairs.append((page_param, str(page)))
            if extra_params:
                for ek, ev in extra_params.items():
                    pairs.append((ek, ev))
        return urlunparse(parsed._replace(query=urlencode(pairs)))

    @staticmethod
    def _preserve_base_query_params(base_cat: str, detected_url: str) -> str:
        """Preserva filtros/ordenamiento del catalog_url original cuando <link rel='next'> los omite (ej. Wix Stores)."""
        base_parsed = urlparse(base_cat.strip())
        det_parsed = urlparse(detected_url.strip())
        base_pairs = [
            (k, v)
            for k, v in parse_qsl(base_parsed.query, keep_blank_values=True)
            if k.lower() not in ("page", "mpage", "paged", "p", "results_only", "scrolltoproduct")
        ]
        if not base_pairs:
            return detected_url
        det_pairs = parse_qsl(det_parsed.query, keep_blank_values=True)
        det_keys = {k.lower() for k, _ in det_pairs}
        merged = list(det_pairs)
        changed = False
        for k, v in base_pairs:
            if k.lower() not in det_keys:
                merged.append((k, v))
                det_keys.add(k.lower())
                changed = True
        if not changed:
            return detected_url
        return urlunparse(det_parsed._replace(query=urlencode(merged)))

    async def fetch_catalog(
        self,
        client: httpx.AsyncClient,
        catalog_url: str | None = None,
        max_pages: int = 8,
    ) -> tuple[list[RawListing], int]:
        """Descarga un catálogo completo paginado detectando automáticamente /page/N/, rel=next o ?page=N."""
        base_cat = (catalog_url or self.get_catalog_url()).strip()
        if not base_cat or not hasattr(self, "parse_html"):
            return [], 0

        self._last_catalog_partial = False
        path_style = bool(self.uses_path_pagination or self._is_path_paginated_url(base_cat))
        combined: list[RawListing] = []
        seen: set[str] = set()
        visited_urls: set[str] = set()
        pages_fetched = 0
        limit_pages = max(1, min(int(max_pages or 8), 25))

        next_url: str | None = (
            self.build_path_paginated_url(base_cat, 1)
            if path_style
            else self.build_paginated_url(base_cat, 1)
        )

        for page in range(1, limit_pages + 1):
            if not next_url or next_url in visited_urls:
                break
            visited_urls.add(next_url)
            try:
                html = await self.fetch_text(client, next_url)
            except ConnectorBlockedError as exc:
                if page > 1 and combined:
                    # Reintentar 1 vez tras una pausa breve (limita falsos cortes por burst rate-limit en Wix)
                    if self.rate_limit_delay > 0:
                        await asyncio.sleep(3.0)
                    try:
                        html = await self.fetch_text(client, next_url)
                    except ConnectorBlockedError:
                        self._last_catalog_partial = True
                        logger.warning(
                            "[%s] Bloqueo parcial en página %d tras %d ítems (se marca catálogo incompleto): %s",
                            self.slug,
                            page,
                            len(combined),
                            exc,
                        )
                        break
                else:
                    raise
            except httpx.HTTPStatusError as exc:
                if page > 1 and exc.response is not None and exc.response.status_code == 404:
                    break
                if page > 1 and combined:
                    self._last_catalog_partial = True
                    break
                raise
            except httpx.TimeoutException:
                if page > 1 and combined:
                    self._last_catalog_partial = True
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
            if page >= limit_pages:
                break

            detected_next, has_widget = self.extract_next_page_url(html, next_url, page + 1)
            if detected_next:
                next_url = self._preserve_base_query_params(base_cat, detected_next)
            elif has_widget:
                # La página tiene paginación visible y no hay link "Siguiente" -> última página alcanzada
                break
            else:
                next_url = (
                    self.build_path_paginated_url(base_cat, page + 1)
                    if path_style
                    else self.build_paginated_url(base_cat, page + 1)
                )

        return combined, pages_fetched

    @abstractmethod
    async def search(
        self,
        client: httpx.AsyncClient,
        query: str,
        max_results: int = 12,
    ) -> list[RawListing]:
        """Ejecuta una búsqueda en la tienda y devuelve listados normalizados."""
