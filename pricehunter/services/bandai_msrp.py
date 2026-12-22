"""Consultor de precio base oficial (MSRP ¥) desde la web oficial de Bandai Hobby y catálogo JPY."""

from __future__ import annotations

import logging
import re
from typing import Any
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
        "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
    ),
    "Accept-Language": "ja-JP,ja;q=0.9,en-US;q=0.8",
}


def parse_bandai_item_html(html: str, url: str = "") -> dict[str, Any] | None:
    """Extrae título oficial y precio base MSRP (¥ con impuesto) de una ficha bandai-hobby.net."""
    soup = BeautifulSoup(html, "lxml")
    title = ""
    h1 = soup.select_one("h1, .pg-products__title, .bhs_pd_title")
    if h1:
        title = h1.get_text(" ", strip=True)
    elif soup.title:
        title = soup.title.get_text(" ", strip=True).split("｜")[0].strip()

    # Buscar precio oficial Bandai en yenes (ej: 4,950円(税10%込) o 6,050 円)
    text = soup.get_text(" ", strip=True)
    m = re.search(r"([\d,]{3,7})\s*円", text)
    if not m:
        return None
    msrp_jpy = int(m.group(1).replace(",", ""))
    if msrp_jpy < 300:
        return None

    year_match = re.search(r"(20\d{2}|19\d{2})年", text)
    mold_year = int(year_match.group(1)) if year_match else None

    return {
        "title": title,
        "msrp_jpy": msrp_jpy,
        "mold_year": mold_year,
        "source": "bandai-hobby.net",
        "source_url": url,
    }


async def lookup_official_msrp(
    query_or_url: str,
    client: httpx.AsyncClient | None = None,
) -> dict[str, Any] | None:
    """Busca el MSRP oficial Bandai (¥) a partir de una URL de bandai-hobby.net o nombre del kit."""
    q = (query_or_url or "").strip()
    if not q:
        return None

    owns = client is None
    http = client or httpx.AsyncClient(timeout=12.0, follow_redirects=True)
    try:
        # 1. URL directa de la web oficial de Bandai Hobby
        if q.startswith("http") and "bandai-hobby.net" in q:
            r = await http.get(q, headers=HEADERS)
            if r.status_code == 200:
                parsed = parse_bandai_item_html(r.text, url=q)
                if parsed:
                    return parsed
            return None

        # 2. Búsqueda de MSRP oficial Bandai en yenes vía catálogo JPY (HLJ expone JPYprice = MSRP Bandai)
        search_url = f"https://www.hlj.com/search/?Word={quote_plus(q)}"
        r = await http.get(search_url, headers={"User-Agent": HEADERS["User-Agent"]})
        if r.status_code != 200:
            return None

        soup = BeautifulSoup(r.text, "lxml")
        candidates: list[tuple[str, str, str]] = []
        for card in soup.select(".search-widget-block")[:8]:
            link = card.select_one(".product-item-name a")
            stock_div = card.select_one("div[id$='_stock']")
            if not link or not stock_div or not stock_div.get("id"):
                continue
            title = link.get_text(" ", strip=True)
            low = title.lower()
            # Descartar decals/herramientas/revistas al buscar MSRP de un kit
            if any(w in low for w in ("decal", "magazine", "book", "marker", "base", "stand")):
                continue
            code = stock_div["id"].rsplit("_stock", 1)[0]
            href = "https://www.hlj.com" + str(link.get("href") or "")
            candidates.append((code, title, href))

        if not candidates:
            return None

        codes = [c[0] for c in candidates]
        rp = await http.get(
            "https://www.hlj.com/search/livePrice/",
            params={"item_codes": ",".join(codes)},
            headers={"User-Agent": HEADERS["User-Agent"], "X-Requested-With": "XMLHttpRequest"},
        )
        if rp.status_code != 200:
            return None

        prices = rp.json()
        for code, title, href in candidates:
            info = prices.get(code) or {}
            # JPYprice en HLJ corresponde al precio de lista oficial Bandai en Japón (MSRP)
            raw_msrp = info.get("JPYprice")
            if not raw_msrp:
                continue
            try:
                msrp = int(float(str(raw_msrp).replace(",", "")))
            except ValueError:
                continue
            if msrp >= 500:
                return {
                    "title": title,
                    "msrp_jpy": msrp,
                    "mold_year": None,
                    "source": "bandai_jpy_catalog",
                    "source_url": href,
                }
        return None
    except Exception as exc:
        logger.warning("No se pudo consultar MSRP oficial para '%s': %s", q, exc)
        return None
    finally:
        if owns:
            await http.aclose()
