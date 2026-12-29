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


def is_valid_ean13(code: str) -> bool:
    """Valida el dígito verificador matemático EAN-13 / JAN-13."""
    c = str(code or "").strip()
    if len(c) != 13 or not c.isdigit():
        return False
    s = sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(c[:12]))
    return (10 - (s % 10)) % 10 == int(c[12])


def ean13_check_digit(first12: str) -> str:
    s = sum(int(ch) * (1 if i % 2 == 0 else 3) for i, ch in enumerate(first12[:12]))
    return str((10 - (s % 10)) % 10)


def extract_jan_code(url: str = "", title: str = "", external_id: str = "") -> str:
    """Extrae un código JAN-13 japonés/Bandai verificado por EAN-13 desde URL, título o código HLJ (0 HTTP)."""
    # 1. JAN-13 explícito en URL, título o ID (prefijos Japón 45/49: Bandai Spirits 4573102, Bandai 4549660/4543112, etc.)
    for src in (url, title, external_id):
        if not src:
            continue
        for m in re.finditer(r"(?<!\d)(4[59]\d{11})(?!\d)", str(src)):
            if is_valid_ean13(m.group(1)):
                return m.group(1)

    # 2. Código Bandai de HobbyLink Japan (HLJ): BANH616050 -> 4573102616050, BANS65024 -> 4573102650245
    for src in (external_id, url):
        if not src:
            continue
        m6 = re.search(r"ban[hs](\d{6})(?!\d)", str(src), re.I)
        if m6:
            cand = "4573102" + m6.group(1)
            if is_valid_ean13(cand):
                return cand
        m5 = re.search(r"ban[hs](\d{5})(?!\d)", str(src), re.I)
        if m5:
            first12 = "4573102" + m5.group(1)
            return first12 + ean13_check_digit(first12)
        m_old6 = re.search(r"ban(\d{6})(?!\d)", str(src), re.I)
        if m_old6:
            for prefix in ("4549660", "4543112", "4573102"):
                cand = prefix + m_old6.group(1)
                if is_valid_ean13(cand):
                    return cand
    return ""


def extract_bandai_part_no(title: str = "", url: str = "") -> str:
    """Extrae el SKU/partNo oficial de 7 dígitos de Bandai (1xxxxxx / 2xxxxxx) de títulos locales (Kinderland/Crossover/ML)."""
    for src in (title, url):
        if not src:
            continue
        # Excluir dígitos que formen parte de un JAN-13 o URL numérico largo
        for m in re.finditer(r"(?<!\d)([12]\d{6})(?!\d)", str(src)):
            return m.group(1)
    return ""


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
    jan_code = extract_jan_code(url, html)

    return {
        "title": title,
        "msrp_jpy": msrp_jpy,
        "mold_year": mold_year,
        "jan_code": jan_code,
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
        q_low = q.lower()
        q_grade = ""
        for g_key, g_pat in (
            ("PG", r"\bpg\b|perfect grade"),
            ("MG", r"\bmg\b|\bmgex\b|master grade"),
            ("RG", r"\brg\b|real grade"),
            ("HG", r"\bhg\w*\b|high grade"),
            ("FM", r"\bfm\b|full mechanics"),
            ("SD", r"\bsd\b|\bmgsd\b"),
            ("EG", r"\beg\b|entry grade"),
        ):
            if re.search(g_pat, q_low):
                q_grade = g_key
                break

        min_msrp_by_grade = {"PG": 10000, "MG": 2500, "FM": 2500, "RG": 2000, "HG": 700, "SD": 500, "EG": 500}
        min_expected_msrp = min_msrp_by_grade.get(q_grade, 500)

        q_tokens = {
            t
            for t in re.sub(r"[^a-z0-9]+", " ", q_low).split()
            if len(t) >= 2 and t not in {"bandai", "gundam", "gunpla", "144", "100", "60", "model", "kit", "hg", "hguc", "hgce", "rg", "mg", "pg", "ver"}
        }
        accessory_ban = (
            "decal",
            "magazine",
            "book",
            "marker",
            "base",
            "stand",
            "etching",
            "metal",
            "resin",
            "effect",
            "expansion",
            "weapon",
            "led",
            "paint",
            "hws",
            "funnel",
            "parts",
            "detail up",
        )
        other_grade_pats = {
            "PG": r"\b(?:hg\w*|rg|mg|sd|eg)\b",
            "MG": r"\b(?:hg\w*|rg|pg|sd|eg|1/144)\b",
            "RG": r"\b(?:hg\w*|mg|pg|sd|eg|1/100)\b",
            "HG": r"\b(?:rg|mg|pg|sd|eg|1/100)\b",
            "FM": r"\b(?:hg\w*|rg|pg|sd|eg|1/144)\b",
        }

        candidates: list[tuple[int, str, str, str]] = []
        for card in soup.select(".search-widget-block")[:10]:
            link = card.select_one(".product-item-name a")
            stock_div = card.select_one("div[id$='_stock']")
            if not link or not stock_div or not stock_div.get("id"):
                continue
            title = link.get_text(" ", strip=True)
            low = title.lower()
            # Descartar decals/herramientas/accesorios/expansiones al buscar MSRP de un kit (salvo que el query los pida)
            if any(w in low and w not in q_low for w in accessory_ban):
                continue
            if q_grade in other_grade_pats and re.search(other_grade_pats[q_grade], low):
                continue
            if q_grade == "MG" and "mg" not in low and "1/100" not in low and "master grade" not in low:
                continue
            if q_grade == "RG" and "rg" not in low and "real grade" not in low:
                continue
            t_tokens = set(re.sub(r"[^a-z0-9]+", " ", low).split())
            overlap = len(q_tokens & t_tokens)
            if q_tokens and overlap == 0:
                continue
            code = stock_div["id"].rsplit("_stock", 1)[0]
            href = "https://www.hlj.com" + str(link.get("href") or "")
            candidates.append((overlap, code, title, href))

        if not candidates:
            return None

        candidates.sort(key=lambda x: x[0], reverse=True)
        codes = [c[1] for c in candidates]
        rp = await http.get(
            "https://www.hlj.com/search/livePrice/",
            params={"item_codes": ",".join(codes)},
            headers={"User-Agent": HEADERS["User-Agent"], "X-Requested-With": "XMLHttpRequest"},
        )
        if rp.status_code != 200:
            return None

        prices = rp.json()
        for _score, code, title, href in candidates:
            info = prices.get(code) or {}
            # JPYprice en HLJ corresponde al precio de lista oficial Bandai en Japón (MSRP)
            raw_msrp = info.get("JPYprice")
            if not raw_msrp:
                continue
            try:
                msrp = int(float(str(raw_msrp).replace(",", "")))
            except ValueError:
                continue
            if msrp >= min_expected_msrp:
                jan_code = extract_jan_code(href, title, code)
                if not jan_code and href:
                    try:
                        detail = await http.get(href, headers={"User-Agent": HEADERS["User-Agent"]})
                        if detail.status_code == 200:
                            jan_code = extract_jan_code(href, detail.text[:25000], code)
                    except Exception:
                        pass
                return {
                    "title": title,
                    "msrp_jpy": msrp,
                    "mold_year": None,
                    "jan_code": jan_code,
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
