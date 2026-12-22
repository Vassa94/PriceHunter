"""Auto-detección y validación en vivo de nuevas tiendas e-commerce (AR / JP)."""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlencode, urljoin, urlparse

import httpx
from bs4 import BeautifulSoup

from pricehunter.connectors.ar_stores import (
    GenericJsonLdConnector,
    ShopifyConnector,
    TiendanubeConnector,
    WooCommerceConnector,
)
from pricehunter.connectors.base import ConnectorBlockedError, check_not_blocked
from pricehunter.db.models import RawListing

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def _normalize_base_url(raw_url: str) -> str:
    url = (raw_url or "").strip()
    if not url:
        return ""
    if not re.match(r"^https?://", url, re.I):
        url = f"https://{url}"
    parsed = urlparse(url)
    if not parsed.netloc:
        return ""
    return f"{parsed.scheme}://{parsed.netloc}".rstrip("/")


def _suggest_name_and_slug(base_url: str, html: str, region: str) -> tuple[str, str]:
    host = urlparse(base_url).netloc.lower()
    host_clean = re.sub(r"^www\.", "", host)
    brand_part = host_clean.split(".")[0] or "tienda"
    slug_base = re.sub(r"[^a-z0-9]+", "_", brand_part).strip("_") or "tienda"
    slug = f"{slug_base}_{region.lower()}"

    soup = BeautifulSoup(html, "lxml")
    og = soup.select_one('meta[property="og:site_name"]')
    raw_name = ""
    if og and og.get("content"):
        raw_name = str(og.get("content")).strip()
    elif soup.title:
        title_txt = soup.title.get_text(" ", strip=True)
        raw_name = re.split(r"\s*[|\-–—:]\s*", title_txt)[0].strip()

    if not raw_name or len(raw_name) > 48:
        raw_name = brand_part.replace("-", " ").replace("_", " ").title()
    return f"{raw_name} ({region})", slug


def _detect_region_currency(base_url: str, html: str) -> tuple[str, str]:
    host = urlparse(base_url).netloc.lower()
    if host.endswith(".jp") or ".co.jp" in host:
        return "JP", "JPY"
    if host.endswith(".ar") or ".com.ar" in host or "argentina" in html[:8000].lower():
        return "AR", "ARS"
    if "¥" in html[:10000] or "jpy" in html[:10000].lower():
        return "JP", "JPY"
    return "AR", "ARS"


def discover_search_url_templates(base_url: str, html: str) -> list[tuple[str, str]]:
    """Inspecciona los <form> del HTML para descubrir automáticamente URLs reales de búsqueda."""
    soup = BeautifulSoup(html, "lxml")
    found: list[tuple[str, str]] = []
    seen_tpls: set[str] = set()

    for form in soup.select("form"):
        method = str(form.get("method") or "get").strip().lower()
        if method not in ("", "get"):
            continue
        action_raw = str(form.get("action") or "").strip()
        inputs = form.select("input")
        search_param = ""
        hidden_params: list[tuple[str, str]] = []
        for inp in inputs:
            itype = str(inp.get("type") or "text").strip().lower()
            iname = str(inp.get("name") or "").strip()
            ival = str(inp.get("value") or "").strip()
            if not iname:
                continue
            if itype == "hidden":
                hidden_params.append((iname, ival))
                continue
            if itype in ("search", "text") and (
                itype == "search"
                or iname.lower() in ("s", "q", "search", "query", "keyword", "keywords", "search_query", "busqueda", "term")
                or any(k in action_raw.lower() for k in ("busq", "search", "buscar"))
            ):
                search_param = iname

        if not search_param:
            continue

        action_url = urljoin(f"{base_url}/", action_raw) if action_raw else f"{base_url}/"
        # Asegurar mismo dominio base para no seguir formularios externos
        if urlparse(action_url).netloc.lower().replace("www.", "") != urlparse(base_url).netloc.lower().replace("www.", ""):
            continue

        base_action = action_url.split("?")[0]
        qs_parts = [f"{k}={v}" for k, v in hidden_params if k != search_param]
        qs_parts.append(f"{search_param}={{query}}")
        tpl = f"{base_action}?{'&'.join(qs_parts)}"
        if tpl not in seen_tpls:
            seen_tpls.add(tpl)
            label = "PrestaShop" if any(k == "controller" and v == "search" for k, v in hidden_params) else "Formulario HTML"
            found.append((label, tpl))

    return found


def _build_candidates(base_url: str, html: str) -> list[tuple[str, str, str]]:
    """Devuelve lista ordenada de (platform_label, adapter, search_url_template) a probar en vivo."""
    low = html.lower()
    candidates: list[tuple[str, str, str]] = []
    seen: set[tuple[str, str]] = set()

    def _add(label: str, adapter: str, tpl: str) -> None:
        key = (adapter, tpl)
        if key not in seen:
            seen.add(key)
            candidates.append((label, adapter, tpl))

    is_tiendanube = any(k in low for k in ("tiendanube", "nuvemshop", "d26lpennugtm8s", "js-item-product"))
    is_shopify = any(k in low for k in ("cdn.shopify.com", "shopify.theme", "shopify-section"))
    is_prestashop = any(k in low for k in ("prestashop", "product-miniature", "controller=search", "/busqueda"))
    is_woo = any(k in low for k in ("wp-content/plugins/woocommerce", "wc-blocks", "woocommerce-page", "wc-ajax"))

    if is_tiendanube:
        _add("Tiendanube", "tiendanube", f"{base_url}/search/?q={{query}}")
    if is_shopify:
        _add("Shopify", "shopify", f"{base_url}/search?q={{query}}")
    if is_woo:
        _add("WooCommerce", "woocommerce", f"{base_url}/?s={{query}}&post_type=product")

    # Formularios de búsqueda descubiertos directamente del DOM (PrestaShop, Empretienda, sitios a medida)
    for form_label, tpl in discover_search_url_templates(base_url, html):
        lbl = "PrestaShop" if is_prestashop and "busqueda" in tpl.lower() else form_label
        _add(lbl, "generic_jsonld", tpl)

    # Wix Stores
    if "wixstatic" in low or "wix-thunderbolt" in low:
        _add("Wix Stores", "generic_jsonld", f"{base_url}/search?q={{query}}")

    # Fallbacks estándar por si las firmas del home estaban minificadas u ocultas
    _add("Tiendanube", "tiendanube", f"{base_url}/search/?q={{query}}")
    _add("WooCommerce", "woocommerce", f"{base_url}/?s={{query}}&post_type=product")
    _add("Shopify", "shopify", f"{base_url}/search?q={{query}}")
    _add("Genérico HTML / JSON-LD", "generic_jsonld", f"{base_url}/search?q={{query}}")
    return candidates


def _make_connector(adapter: str, base_url: str, tpl: str, region: str, currency: str, name: str, slug: str):
    row = {
        "slug": slug,
        "name": name,
        "region": region,
        "currency": currency,
        "base_url": base_url,
        "search_url_template": tpl,
    }
    if adapter == "tiendanube":
        return TiendanubeConnector(row)
    if adapter == "woocommerce":
        return WooCommerceConnector(row)
    if adapter == "shopify":
        return ShopifyConnector(row)
    return GenericJsonLdConnector(row)


async def probe_store_url(
    raw_url: str,
    *,
    test_queries: tuple[str, ...] = ("gundam", "bandai"),
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any]:
    """Analiza una URL de tienda en vivo, detecta plataforma/adaptador/URL de búsqueda y devuelve muestra real."""
    base_url = _normalize_base_url(raw_url)
    if not base_url:
        return {
            "ok": False,
            "compatible": False,
            "error": "URL inválida. Ingresá una dirección completa como https://ejemplo.com.ar",
        }

    owns_client = client is None
    http = client or httpx.AsyncClient(
        timeout=18.0,
        follow_redirects=True,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "es-AR,es;q=0.9,en;q=0.8"},
    )
    try:
        try:
            home_resp = await http.get(base_url)
            check_not_blocked(home_resp.text, home_resp.status_code)
            home_resp.raise_for_status()
        except ConnectorBlockedError as exc:
            return {
                "ok": False,
                "compatible": False,
                "base_url": base_url,
                "error": f"La web tiene protección anti-bot / Cloudflare ({exc}). No se puede escanear automáticamente sin API.",
            }
        except Exception as exc:
            return {
                "ok": False,
                "compatible": False,
                "base_url": base_url,
                "error": f"No se pudo conectar con {base_url}: {str(exc).split(chr(10))[0][:140]}",
            }

        canonical_base = _normalize_base_url(str(home_resp.url)) or base_url
        html = home_resp.text
        region, currency = _detect_region_currency(canonical_base, html)
        name, slug = _suggest_name_and_slug(canonical_base, html, region)
        candidates = _build_candidates(canonical_base, html)

        best_reachable: tuple[str, str, str] | None = None
        last_err = ""
        blocked_hits = 0

        for platform_label, adapter, tpl in candidates[:6]:
            conn = _make_connector(adapter, canonical_base, tpl, region, currency, name, slug)
            for q in test_queries:
                try:
                    items: list[RawListing] = await conn.search(http, q, max_results=6)
                    if items:
                        return {
                            "ok": True,
                            "compatible": True,
                            "platform": platform_label,
                            "name": name,
                            "slug": slug,
                            "region": region,
                            "currency": currency,
                            "adapter": adapter,
                            "base_url": canonical_base,
                            "search_url_template": tpl,
                            "test_query": q,
                            "count": len(items),
                            "sample": [
                                {
                                    "title": it.title,
                                    "price_original": it.price_original,
                                    "currency": it.currency,
                                    "in_stock": it.in_stock,
                                    "url": it.url,
                                    "image_url": it.image_url,
                                }
                                for it in items[:4]
                            ],
                            "message": f"Compatible ({platform_label}): {len(items)} productos detectados buscando '{q}'.",
                        }
                    if best_reachable is None:
                        best_reachable = (platform_label, adapter, tpl)
                except ConnectorBlockedError as exc:
                    blocked_hits += 1
                    last_err = str(exc)
                    break
                except Exception as exc:
                    last_err = str(exc).split("\n")[0][:140]
                    break

        if best_reachable is not None:
            platform_label, adapter, tpl = best_reachable
            return {
                "ok": True,
                "compatible": True,
                "platform": platform_label,
                "name": name,
                "slug": slug,
                "region": region,
                "currency": currency,
                "adapter": adapter,
                "base_url": canonical_base,
                "search_url_template": tpl,
                "test_query": test_queries[0],
                "count": 0,
                "sample": [],
                "message": (
                    f"Conectó con {platform_label} ({adapter}), pero no devolvió productos para "
                    f"'{test_queries[0]}' ni '{test_queries[-1]}'. Podés agregarla igual si hoy está sin stock de Gundam."
                ),
            }

        reason = (
            "El buscador respondió con protección anti-bot / Cloudflare."
            if blocked_hits
            else f"No se detectó un buscador compatible con precios en HTML o API pública ({last_err or '0 resultados'})."
        )
        return {
            "ok": False,
            "compatible": False,
            "name": name,
            "slug": slug,
            "region": region,
            "currency": currency,
            "base_url": canonical_base,
            "error": reason,
        }
    finally:
        if owns_client:
            await http.aclose()
