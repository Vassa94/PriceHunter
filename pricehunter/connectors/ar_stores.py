"""Conectores para tiendas argentinas: Mercado Libre AR, Tiendanube, WooCommerce, Shopify y JSON-LD genérico."""

from __future__ import annotations

import json
import re
import unicodedata
from urllib.parse import quote, quote_plus

import httpx
from bs4 import BeautifulSoup

from pricehunter.connectors.base import (
    BaseConnector,
    ConnectorBlockedError,
    detect_condition_hint,
    make_external_id,
    parse_ars_price,
)
from pricehunter.db.models import RawListing


def _norm_ml_text(text: str) -> str:
    # Normalizar letra griega ν/Ν (RG RX-93 ν Gundam) a "nu" antes de pasar a ASCII
    pre = str(text or "").replace("ν", " nu ").replace("Ν", " nu ")
    s = unicodedata.normalize("NFKD", pre).encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9.\-/]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


_ML_GENERIC_TOKENS = {
    "gundam", "gunpla", "bandai", "model", "kit", "spirits", "hobby", "plastic",
    "1/144", "1/100", "1/60", "144", "100", "hg", "hguc", "hgce", "hgibo", "hgtwfm",
    "rg", "mg", "pg", "sd", "eg", "fm", "ver", "ver.", "ew", "uc", "ce", "ibo",
    "estandar", "standard", "revive", "edicion", "exclusiva", "mobile", "suit",
    "maqueta", "figura", "para", "armar", "nuevo", "original", "japon", "de", "la", "el",
}


_JP_GENERIC_TOKENS = {
    "ガンプラ", "ガンダム", "バンダイ", "プラモデル", "バンダイスピリッツ",
    "未組立", "新品", "未開封", "機動戦士", "機動戦士ガンダム",
}


def _extract_jp_subject_tokens(texts: list[str]) -> list[str]:
    """Extrae tokens distintivos en japonés (katakana/kanji) desde queries_jp o keywords."""
    tokens: list[str] = []
    seen: set[str] = set()
    for txt in texts:
        for chunk in re.findall(r"[\u3040-\u30ff\u4e00-\u9fffー・]+", str(txt or "")):
            cleaned = chunk.strip("・")
            for sub in cleaned.split("・"):
                sub = sub.strip()
                # Quitar sufijo genérico ガンダム si el token es compuesto (ej. イモータルジャスティスガンダム -> イモータルジャスティス)
                if len(sub) > 5 and sub.endswith("ガンダム"):
                    sub = sub[: -len("ガンダム")]
                if len(sub) >= 2 and sub not in _JP_GENERIC_TOKENS and sub not in seen:
                    seen.add(sub)
                    tokens.append(sub)
    return tokens


class MercadoLibreARConnector(BaseConnector):
    """Busca en Mercado Libre Argentina vía SerpApi (engine=mercado_libre), Apify o API/HTML fallback.

    Soporta Modo Barrido General (Catalog Sweep): 2-3 búsquedas amplias que traen ~120-180
    publicaciones en total y luego se cruzan en local contra toda la Watchlist (0 llamadas extra).
    """

    DEFAULT_APIFY_ACTOR = "karamelo~mercadolibre-scraper-espanol-castellano"
    DEFAULT_SWEEP_QUERIES = ["bandai gunpla", "gundam model kit", "bandai rg hg"]

    def get_provider(self) -> str:
        explicit = str(self.config.get("provider") or "").strip().lower()
        if explicit in ("serpapi", "apify", "none"):
            return explicit
        if str(self.config.get("serpapi_key") or "").strip():
            return "serpapi"
        if str(self.config.get("apify_token") or "").strip():
            return "apify"
        return "none"

    def is_sweep_enabled(self) -> bool:
        provider = self.get_provider()
        if provider not in ("serpapi", "apify"):
            return False
        return bool(self.config.get("sweep_mode", True))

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

    def get_sweep_pages(self) -> int:
        try:
            return max(1, min(int(self.config.get("sweep_pages") or 1), 5))
        except (TypeError, ValueError):
            return 1

    @staticmethod
    def parse_ml_filter_url(raw_url: str) -> dict[str, str]:
        """Extrae query, orden y filtros SerpApi (category, ITEM_CONDITION, SHIPPING_ORIGIN, PriceRange, BRAND) desde una URL de listado.mercadolibre.com.ar."""
        url = (raw_url or "").strip()
        if not url:
            return {}
        from urllib.parse import unquote, urlparse

        parsed = urlparse(url)
        path = unquote(parsed.path or "").strip("/")
        frag = unquote(parsed.fragment or "")

        segments = [s for s in path.split("/") if s]
        filters: list[str] = []
        seen_keys: set[str] = set()

        def _add_filter(key: str, val: str) -> None:
            k = key.strip()
            v = val.strip()
            if k and v and k.lower() not in seen_keys:
                seen_keys.add(k.lower())
                filters.append(f"{k}:{v}")

        # Categorías conocidas por slug de ruta en ML Argentina
        slug_categories = {
            "juegos-juguetes": "MLA1132",
            "munecos-figuras-accion": "MLA432988",
            "juguetes-construccion": "MLA432992",
            "modelismo": "MLA3937",
        }
        query_seg = ""
        for seg in segments:
            low = seg.lower()
            if low in slug_categories:
                _add_filter("category", slug_categories[low])
                continue
            if low == "nuevo":
                _add_filter("ITEM_CONDITION", "2230284")
                continue
            if low == "usado":
                _add_filter("ITEM_CONDITION", "2230581")
                continue
            query_seg = seg

        # Separar la query base de los tokens _FilterKey_Value
        sort_val = ""
        clean_query = ""
        if query_seg:
            parts = query_seg.split("_")
            clean_query = parts[0].replace("-", " ").strip()
            tokens = parts[1:]
            idx = 0
            while idx < len(tokens):
                tok = tokens[idx]
                nxt = tokens[idx + 1] if idx + 1 < len(tokens) else ""
                if tok == "OrderId":
                    if nxt.upper() == "PRICE":
                        sort_val = "price_asc"
                    elif nxt.upper() in ("PRICE*DESC", "PRICE_DESC"):
                        sort_val = "price_desc"
                    idx += 2
                    continue
                if tok == "PriceRange" and nxt:
                    _add_filter("PriceRange", nxt)
                    idx += 2
                    continue
                if tok in ("SHIPPING*ORIGIN", "SHIPPING_ORIGIN") and nxt:
                    _add_filter("SHIPPING_ORIGIN", nxt)
                    idx += 2
                    continue
                if tok in ("ITEM*CONDITION", "ITEM_CONDITION") and nxt:
                    _add_filter("ITEM_CONDITION", nxt)
                    idx += 2
                    continue
                if tok == "BRAND" and nxt:
                    _add_filter("BRAND", nxt)
                    idx += 2
                    continue
                if tok.lower() == "category" and nxt:
                    _add_filter("category", nxt)
                    idx += 2
                    continue
                if tok == "NoIndex":
                    idx += 2
                    continue
                idx += 1

        # Fallback por fragmento #applied_filter_id=...
        if "ITEM_CONDITION" in frag and "2230284" in frag:
            _add_filter("ITEM_CONDITION", "2230284")

        return {
            "query": clean_query,
            "serpapi_sort": sort_val,
            "serpapi_filters": ",".join(filters),
        }

    async def _search_serpapi(
        self,
        client: httpx.AsyncClient,
        query: str,
        max_results: int = 48,
        start: int = 0,
        use_sweep_sort: bool = True,
    ) -> list[RawListing]:
        api_key = str(self.config.get("serpapi_key") or "").strip()
        if not api_key:
            return []
        params: dict[str, str] = {
            "engine": "mercado_libre",
            "mercado_libre_domain": "mercadolibre.com.ar",
            "q": query,
            "api_key": api_key,
        }
        if use_sweep_sort:
            sort_val = str(self.config.get("serpapi_sort") or "").strip()
            if sort_val:
                params["sort"] = sort_val
        filters_val = str(self.config.get("serpapi_filters") or "").strip()
        if filters_val:
            params["filters"] = filters_val
        if start > 0:
            params["start"] = str(int(start))
        resp = await client.get(
            "https://serpapi.com/search.json",
            params=params,
            timeout=25.0,
        )
        if resp.status_code in (401, 403):
            raise ConnectorBlockedError("API Key de SerpApi inválida o sin permisos.")
        if resp.status_code == 429:
            raise ConnectorBlockedError("Cuota mensual de SerpApi agotada (HTTP 429).")
        resp.raise_for_status()
        data = resp.json()
        if isinstance(data, dict) and data.get("error"):
            err_txt = str(data.get("error"))
            if "run out of searches" in err_txt.lower() or "invalid api key" in err_txt.lower():
                raise ConnectorBlockedError(f"SerpApi: {err_txt}")
            raise RuntimeError(f"SerpApi error: {err_txt}")
        return self.parse_serpapi_items(data, max_results=max_results)

    def parse_serpapi_items(self, data: dict, max_results: int = 48) -> list[RawListing]:
        results: list[RawListing] = []
        seen: set[str] = set()
        raw_items = data.get("organic_results") or data.get("results") or []
        for item in raw_items:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            href = str(item.get("link") or item.get("url") or "").split("#")[0].strip()

            shipping_obj = item.get("shipping")
            shipping_txt = ""
            if isinstance(shipping_obj, dict):
                shipping_txt = str(shipping_obj.get("text") or "").lower()
            elif isinstance(shipping_obj, str):
                shipping_txt = shipping_obj.lower()
            seller_obj = item.get("seller")
            if isinstance(seller_obj, dict):
                seller_name = str(seller_obj.get("name") or seller_obj.get("nickname") or "Mercado Libre AR").strip()
                seller_is_official = bool(seller_obj.get("official") or seller_obj.get("is_official"))
            else:
                seller_name = str(seller_obj or "Mercado Libre AR").strip()
                seller_is_official = False

            # Excluir "Compra Internacional" y bootlegs explícitos en Mercado Libre AR
            joined_flags = f"{title} {shipping_txt} {seller_name}".lower()
            if (
                "compra internacional" in joined_flags
                or "envio internacional" in joined_flags
                or "envío internacional" in joined_flags
                or any(
                    b in joined_flags
                    for b in (
                        "alternativo",
                        "generico",
                        "genérico",
                        "imitacion",
                        "imitación",
                        "bootleg",
                        "daban",
                        "tipo bandai",
                        "estilo bandai",
                        "sin caja",
                        "replica",
                        "réplica",
                    )
                )
            ):
                continue
            if item.get("international_shipping") is True or item.get("is_international") is True:
                continue

            price_obj = item.get("price")
            currency = "ARS"
            price: float | None = None
            if isinstance(price_obj, dict):
                cur_raw = str(price_obj.get("currency") or price_obj.get("raw") or "$").upper()
                if "US" in cur_raw or "USD" in cur_raw:
                    currency = "USD"
                val = None
                for k_val in ("extracted", "current", "value", "raw"):
                    if price_obj.get(k_val) is not None:
                        val = price_obj.get(k_val)
                        break
                if isinstance(val, (int, float)):
                    price = float(val) if float(val) > 0 else None
                elif val is not None:
                    price = (
                        float(str(val).replace(",", "").replace("$", "").replace("US", "").strip())
                        if currency == "USD" and re.search(r"\d", str(val))
                        else parse_ars_price(str(val))
                    )
            elif isinstance(price_obj, (int, float)):
                price = float(price_obj) if float(price_obj) > 0 else None
            elif isinstance(price_obj, str):
                if "US" in price_obj.upper() or "USD" in price_obj.upper():
                    currency = "USD"
                    m_usd = re.search(r"(\d+(?:[.,]\d+)?)", price_obj)
                    price = float(m_usd.group(1).replace(",", ".")) if m_usd else None
                else:
                    price = parse_ars_price(price_obj)

            if not title or not price or price <= 0:
                continue

            mla_match = re.search(r"(MLA[-]?\d+)", href, re.I)
            ext_id = str(
                item.get("product_id")
                or item.get("id")
                or (mla_match.group(1).replace("-", "").upper() if mla_match else "")
                or make_external_id(self.slug, href, title)
            )
            if ext_id in seen:
                continue
            seen.add(ext_id)

            is_official = bool(
                seller_is_official
                or item.get("official_store")
                or "tienda oficial" in seller_name.lower()
                or "oficial" in seller_name.lower()
            )
            img = str(item.get("thumbnail") or item.get("image") or "").strip()
            cond = detect_condition_hint(title)
            if cond == "unknown":
                raw_cond = str(item.get("condition") or "").lower()
                cond = "opened_unbuilt" if ("usado" in raw_cond or "used" in raw_cond) else "new_unbuilt"

            results.append(
                RawListing(
                    external_id=ext_id,
                    title=title,
                    url=href or self.base_url,
                    price_original=price,
                    currency=currency,  # type: ignore[arg-type]
                    seller_name=seller_name,
                    seller_type="official_shop" if is_official else "private_reseller",
                    condition_hint=cond,
                    in_stock=True,
                    image_url=img,
                )
            )
            if len(results) >= max_results:
                break
        return results

    async def sweep_catalog(
        self,
        client: httpx.AsyncClient,
        sweep_queries: list[str] | None = None,
        max_per_query: int = 48,
    ) -> list[RawListing]:
        """Ejecuta el Modo Barrido General (2-3 búsquedas amplias) y deduplica resultados."""
        queries = sweep_queries or self.get_sweep_queries()
        provider = self.get_provider()
        combined: list[RawListing] = []
        seen: set[str] = set()
        last_exc: Exception | None = None

        pages = self.get_sweep_pages() if provider == "serpapi" else 1
        for sq in queries:
            for page_idx in range(pages):
                try:
                    if provider == "serpapi":
                        batch = await self._search_serpapi(
                            client,
                            sq,
                            max_results=max_per_query,
                            start=page_idx * 48,
                        )
                    elif provider == "apify":
                        batch = await self._search_apify(client, sq, max_results=max_per_query)
                    else:
                        batch = []
                except ConnectorBlockedError:
                    raise
                except Exception as exc:
                    last_exc = exc
                    break

                new_cnt = 0
                for item in batch:
                    if item.external_id in seen:
                        continue
                    seen.add(item.external_id)
                    combined.append(item)
                    new_cnt += 1
                if len(batch) < 35 or new_cnt == 0:
                    break

        if not combined and last_exc is not None:
            raise last_exc
        return combined

    @staticmethod
    def match_catalog_for_kit(
        catalog: list[RawListing],
        kit: dict,
        query_ar: str = "",
        max_results: int = 12,
        identities: dict[str, dict[str, object]] | None = None,
    ) -> list[RawListing]:
        """Cruza en local cualquier catálogo/barrido cacheado (AR o JP) contra un kit específico (0 llamadas HTTP).

        Si `identities` contiene la identidad real previamente desambiguada de una publicación (external_id -> {name, grade, valid}),
        usa ese nombre canónico en lugar del título ambiguo del vendedor (y descarta bootlegs/accesorios ya conocidos).
        """
        if not catalog:
            return []

        kit_name = str(kit.get("name") or "")
        grade = str(kit.get("grade") or "").strip().lower()

        def _as_list(val: object) -> list[str]:
            if isinstance(val, list):
                return [str(x).strip() for x in val if str(x).strip()]
            if isinstance(val, str) and val.strip():
                try:
                    parsed = json.loads(val)
                    if isinstance(parsed, list):
                        return [str(x).strip() for x in parsed if str(x).strip()]
                except Exception:
                    return [x.strip() for x in val.split(",") if x.strip()]
            return []

        req_kw = _as_list(kit.get("required_keywords"))
        queries_jp = _as_list(kit.get("queries_jp"))
        queries_en = _as_list(kit.get("queries_en"))
        jan_code = re.sub(r"[^0-9]", "", str(kit.get("jan_code") or ""))
        bandai_short_sku = jan_code[-7:] if len(jan_code) == 13 else ""

        # Extraer tokens distintivos latinos (ej: "tallgeese", "immortal"+"justice", "sazabi", "rx-78-2")
        source_text = query_ar or (queries_en[0] if queries_en else kit_name)
        raw_tokens = [t for t in _norm_ml_text(source_text).split() if len(t) >= 2]
        subject_tokens = [t for t in raw_tokens if t not in _ML_GENERIC_TOKENS]
        if not subject_tokens:
            subject_tokens = [t for t in _norm_ml_text(kit_name).split() if len(t) >= 2 and t not in _ML_GENERIC_TOKENS]

        # Tokens en japonés (katakana/kanji) para cruzar títulos de Mercari JP, Suruga-ya, Amazon JP, JDirect
        jp_tokens = _extract_jp_subject_tokens(queries_jp + req_kw)

        # Protección explícita Nu Gundam vs Hi-Nu Gundam (evitar que Hi-Nu se mezcle cuando se busca Nu estándar)
        kit_low_norm = _norm_ml_text(kit_name)
        wants_nu_not_hinu = ("nu" in kit_low_norm.split() or "rx-93" in kit_low_norm) and (
            "hi-nu" not in kit_low_norm and "hi nu" not in kit_low_norm and "ハイニュー" not in kit_name
        )

        # Si el kit tiene un código modelo (ej. rx-78-2, ms-06s, msn-04ff), permitir match por código O nombre
        code_tokens = [t for t in _norm_ml_text(kit_name).split() if re.search(r"[a-z]+\-\d+", t)]
        distinctive_req = [
            _norm_ml_text(k) for k in req_kw
            if _norm_ml_text(k) and _norm_ml_text(k) not in _ML_GENERIC_TOKENS and len(_norm_ml_text(k)) >= 3
        ]

        all_grades = {"hg", "rg", "mg", "pg", "sd", "eg", "fg", "fm", "mgsd", "mgex"}
        other_grades = all_grades - ({grade} if grade in all_grades else set())
        # Variantes fuertes que si están en el kit objetivo DEBEN coincidir (evita mezclar Ver. 2.0 con 1.0/EG, Rebuild con estándar, 04FF con Sazabi normal)
        strict_variants = [v for v in ("2.0", "ver.ka", "ver ka", "rebuild", "04ff", "fukuoka", "narrative") if v in kit_low_norm]

        # Equivalencias fonéticas frecuentes en traducciones automáticas JP->EN (Mandarake / Mercari / Suruga-ya)
        phonetic_groups: dict[str, tuple[str, ...]] = {
            "shi-ve": ("shi-ve", "shive", "shiva"),
            "shi-ve.a": ("shi-ve.a", "shi-ve", "shive", "shiva"),
            "rud-ro": ("rud-ro", "rudro", "rudra", "ludra"),
            "rud-ro.a": ("rud-ro.a", "rud-ro", "rudro", "rudra", "ludra"),
            "cal-re": ("cal-re", "calre", "calrea", "karura"),
            "cal-re.a": ("cal-re.a", "cal-re", "calre", "calrea", "karura"),
            "darilbalde": ("darilbalde", "daryl balde", "darylbalde"),
            "squad": ("squad", "squadron", "code"),
        }

        def _tok_matches(tok: str, t_norm: str, t_compact: str) -> bool:
            cands = phonetic_groups.get(tok, (tok,))
            for c in cands:
                # Límite de palabra estricto: evita que "nu" matchee "nuevo"/"nuclear"/"megatronus"/"cygnus"
                # o que "god" matchee "godzilla"
                if re.search(rf"(?<![a-z0-9]){re.escape(c)}(?![a-z0-9])", t_norm):
                    return True
                # Solo usar versión compactada (sin guiones/puntos) para tokens compuestos largos (ej. shi-ve.a -> shivea)
                if len(c) >= 5 and any(ch in c for ch in (".", "-", "/")):
                    c_comp = re.sub(r"[.\-/ ]", "", c)
                    if len(c_comp) >= 5 and c_comp in t_compact:
                        return True
            return False

        scored: list[tuple[int, float, RawListing]] = []
        for item in catalog:
            if not item.in_stock:
                continue
            raw_title = str(item.title or "")
            if identities and item.external_id in identities:
                meta = identities[item.external_id]
                if not meta.get("valid", True):
                    continue
                ident_name = str(meta.get("name") or "").strip()
                ident_grade = str(meta.get("grade") or "").strip()
                if ident_name:
                    raw_title = (
                        f"{ident_grade} {ident_name}"
                        if ident_grade and ident_grade != "OTHER" and ident_grade.lower() not in ident_name.lower().split()
                        else ident_name
                    )
            title_norm = _norm_ml_text(raw_title)
            title_words = set(title_norm.split())
            title_compact = re.sub(r"[.\-/]", "", title_norm)

            # Evitar contaminación Hi-Nu cuando se busca Nu Gundam estándar
            if wants_nu_not_hinu and (
                "hi-nu" in title_norm
                or "hi nu" in title_norm
                or "hinu" in title_compact
                or "ハイニュー" in raw_title
                or "hi-ν" in raw_title.lower()
            ):
                continue

            # Reconocer sub-grados de HG (HGUC, HGCE, HGAC, HGBF, HGIBO, HGTWFM) como HG
            has_grade = bool(
                grade
                and (
                    grade in title_words
                    or (grade == "hg" and any(w.startswith("hg") and len(w) <= 6 for w in title_words))
                )
            )

            # Excluir si el título pertenece explícitamente a otro grado distinto (incluye HGCC/HGUC/EG/FG/FM/SD/HiRM/figuras armadas)
            if grade in all_grades:
                has_other_hg_subgrade = (grade != "hg") and any(
                    re.match(r"^hg[a-z]{0,4}$", w) for w in title_words
                )
                has_other_grade = (
                    any(og in title_words for og in other_grades)
                    or has_other_hg_subgrade
                    or (grade != "eg" and ("entry grade" in title_norm))
                    or (grade != "fg" and ("first grade" in title_norm))
                    or (grade != "fm" and ("full mechanics" in title_norm))
                    or ("hi-resolution" in title_norm)
                    or ("hirm" in title_words)
                    or ("figure-rise" in title_norm)
                    or ("robot damashii" in title_norm)
                    or ("metal build" in title_norm)
                    or ("gundam universe" in title_norm)
                )
                if has_other_grade and not has_grade:
                    continue

            # Si el kit pide una variante fuerte (ej. "2.0" en RX-78-2 Ver. 2.0), exigir que figure o que sea match por JAN
            jan_match = bool(jan_code and (jan_code in f"{raw_title} {item.url} {item.external_id}" or (bandai_short_sku and bandai_short_sku in f"{raw_title} {item.url} {item.external_id}")))
            if strict_variants and not jan_match:
                if not any(v in title_norm or v.replace(".", " ") in title_norm for v in strict_variants):
                    continue

            matched = False
            score = 0
            if jan_match:
                matched = True
                score += 15
            elif subject_tokens and all(
                _tok_matches(tok, title_norm, title_compact)
                for tok in subject_tokens
            ):
                matched = True
                score += 10
            elif jp_tokens and all(jt in raw_title for jt in jp_tokens):
                matched = True
                score += 10
            elif code_tokens and any(ct in title_norm for ct in code_tokens):
                matched = True
                score += 8
            elif distinctive_req and all(_tok_matches(rk, title_norm, title_compact) for rk in distinctive_req):
                matched = True
                score += 7

            if not matched:
                continue

            if has_grade:
                score += 4
            if "1/144" in kit_name and ("1/144" in title_norm or "1:144" in title_norm or "144" in title_words):
                score += 2
            scored.append((-score, item.price_original, item))

        scored.sort(key=lambda x: (x[0], x[1]))
        return [x[2] for x in scored[:max_results]]

    async def _search_apify(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        token = str(self.config.get("apify_token") or "").strip()
        if not token:
            return []
        actor = str(self.config.get("apify_actor") or self.DEFAULT_APIFY_ACTOR).strip().replace("/", "~")
        url = f"https://api.apify.com/v2/acts/{actor}/run-sync-get-dataset-items"
        payload = {
            "keyword": query,
            "country": "https://listado.mercadolibre.com.ar/",
            "sort": "relevance",
            "maxPages": 1,
            "promoted": False,
            "extractProductDetails": False,
            "includeReviews": False,
        }
        resp = await client.post(
            url,
            params={"token": token, "limit": max_results},
            json=payload,
            timeout=50.0,
        )
        if resp.status_code in (401, 403):
            raise ConnectorBlockedError("Token de Apify inválido o sin permisos.")
        if resp.status_code == 402:
            raise ConnectorBlockedError("Crédito mensual gratuito de Apify agotado (HTTP 402).")
        resp.raise_for_status()
        data = resp.json()
        if not isinstance(data, list):
            return []
        return self.parse_apify_items(data, max_results=max_results)

    def parse_apify_items(self, items: list[dict], max_results: int = 12) -> list[RawListing]:
        results: list[RawListing] = []
        seen: set[str] = set()
        for item in items:
            if not isinstance(item, dict):
                continue
            # Excluir "Compra Internacional" dentro de Mercado Libre AR para que represente stock real en Argentina
            if item.get("esCompraInternacional") is True:
                continue

            title = str(
                item.get("articuloTitulo")
                or item.get("title")
                or item.get("titulo")
                or item.get("name")
                or item.get("nombre")
                or ""
            ).strip()
            href = str(
                item.get("zProductoLink")
                or item.get("url")
                or item.get("link")
                or item.get("permalink")
                or item.get("enlace")
                or ""
            ).split("#")[0].strip()

            raw_price = (
                item.get("nuevoPrecio")
                or item.get("price")
                or item.get("precio")
                or item.get("currentPrice")
                or item.get("precioActual")
                or item.get("salePrice")
            )
            currency = str(item.get("Moneda") or item.get("currency") or "ARS").upper()
            if currency not in ("ARS", "USD"):
                currency = "ARS"

            if isinstance(raw_price, (int, float)):
                price = float(raw_price) if float(raw_price) > 0 else None
            elif currency == "USD":
                try:
                    price = float(str(raw_price or "").replace(",", "").replace("$", "").strip())
                except ValueError:
                    price = None
            else:
                price = parse_ars_price(str(raw_price or ""))

            if not title or not price:
                continue

            ext_id = str(
                item.get("idPublicacion")
                or item.get("id")
                or item.get("itemId")
                or make_external_id(self.slug, href, title)
            )
            if ext_id in seen:
                continue
            seen.add(ext_id)

            seller_raw = (
                item.get("Vendedor")
                or item.get("seller")
                or item.get("vendedor")
                or item.get("store")
                or item.get("tienda")
                or ""
            )
            if isinstance(seller_raw, dict):
                seller_name = str(seller_raw.get("name") or seller_raw.get("nickname") or "Mercado Libre AR")
            else:
                seller_name = str(seller_raw or "Mercado Libre AR").strip()

            is_official = bool(
                item.get("esTiendaOficial")
                or item.get("officialStore")
                or item.get("tiendaOficial")
                or item.get("isOfficialStore")
                or "tienda oficial" in seller_name.lower()
            )
            img = (
                item.get("imgDireccion")
                or item.get("image")
                or item.get("imagen")
                or item.get("thumbnail")
                or item.get("img")
                or item.get("imageUrl")
                or ""
            )
            if isinstance(img, list):
                img = img[0] if img else ""

            cond = detect_condition_hint(title)
            if cond == "unknown":
                raw_cond = str(item.get("condition") or item.get("condicion") or "").lower()
                cond = "opened_unbuilt" if ("usado" in raw_cond or "used" in raw_cond) else "new_unbuilt"

            # En los listados de búsqueda de ML (con extractProductDetails=False), el actor suele marcar enStock=False
            # cuando la tarjeta no trae texto explícito de stock, pero ML solo lista publicaciones activas con stock.
            in_stock = True

            results.append(
                RawListing(
                    external_id=ext_id,
                    title=title,
                    url=href or self.base_url,
                    price_original=price,
                    currency=currency,  # type: ignore[arg-type]
                    seller_name=seller_name,
                    seller_type="official_shop" if is_official else "private_reseller",
                    condition_hint=cond,
                    in_stock=in_stock,
                    image_url=str(img),
                )
            )
            if len(results) >= max_results:
                break
        return results

    async def _resolve_oauth_token(self, client: httpx.AsyncClient) -> str:
        token = str(self.config.get("access_token") or "").strip()
        if token:
            return token
        cid = str(self.config.get("client_id") or "").strip()
        csec = str(self.config.get("client_secret") or "").strip()
        if not cid or not csec:
            return ""
        try:
            resp = await client.post(
                "https://api.mercadolibre.com/oauth/token",
                data={"grant_type": "client_credentials", "client_id": cid, "client_secret": csec},
                timeout=10.0,
            )
            if resp.status_code == 200:
                return str(resp.json().get("access_token") or "")
        except Exception:
            pass
        return ""

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        provider = self.get_provider()
        # 0. Si hay SerpApi configurado (recomendado), usar motor nativo mercado_libre ordenado por relevancia (no price_asc del barrido)
        if provider == "serpapi" and str(self.config.get("serpapi_key") or "").strip():
            return await self._search_serpapi(client, query, max_results=max_results, use_sweep_sort=False)

        # 0b. Si hay token de Apify configurado, usar karamelo/mercadolibre-scraper-espanol-castellano
        if provider == "apify" and str(self.config.get("apify_token") or "").strip():
            return await self._search_apify(client, query, max_results=max_results)

        # 1. API oficial de Mercado Libre AR (MLA)
        api_url = f"https://api.mercadolibre.com/sites/MLA/search?q={quote_plus(query)}&limit={max_results}"
        headers = {"User-Agent": "PriceHunter/0.1", "Accept": "application/json"}
        token = await self._resolve_oauth_token(client)
        if token:
            headers["Authorization"] = f"Bearer {token}"

        try:
            resp = await client.get(api_url, headers=headers, timeout=self.timeout_seconds)
            if resp.status_code == 200:
                data = resp.json()
                parsed = self.parse_api_json(data, max_results=max_results)
                if parsed:
                    return parsed
        except Exception:
            pass

        # 2. Fallback HTML listado.mercadolibre.com.ar (detectando verificación de cuenta ML)
        slug_q = quote(query.strip().replace(" ", "-"))
        html_url = f"https://listado.mercadolibre.com.ar/{slug_q}_ITEM*CONDITION_2230284"
        resp_html = await client.get(
            html_url,
            headers={
                "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
                "Accept-Language": "es-AR,es;q=0.9",
            },
            timeout=self.timeout_seconds,
            follow_redirects=True,
        )
        final_url = str(resp_html.url).lower()
        if "account-verification" in final_url or "suspicious-traffic" in resp_html.text[:3000].lower():
            raise ConnectorBlockedError(
                "Mercado Libre bloqueó tráfico sin autenticar. "
                "Cargá tu API Key de SerpApi (250/mes gratis) en Tiendas -> Mercado Libre AR -> API ML."
            )
        resp_html.raise_for_status()
        return self.parse_html(resp_html.text, max_results=max_results)

    def parse_api_json(self, data: dict, max_results: int = 12) -> list[RawListing]:
        results: list[RawListing] = []
        for item in data.get("results", [])[:max_results]:
            title = str(item.get("title") or "").strip()
            price = float(item.get("price") or 0)
            currency = str(item.get("currency_id") or "ARS").upper()
            if not title or price <= 0 or currency not in ("ARS", "USD"):
                continue
            seller_obj = item.get("seller") or {}
            seller_name = str(seller_obj.get("nickname") or "Vendedor ML")
            is_official = bool(item.get("official_store_id"))
            cond_raw = str(item.get("condition") or "new").lower()
            cond = detect_condition_hint(title)
            if cond == "unknown":
                cond = "new_unbuilt" if cond_raw == "new" else "opened_unbuilt"
            results.append(
                RawListing(
                    external_id=str(item.get("id") or make_external_id(self.slug, item.get("permalink", ""), title)),
                    title=title,
                    url=str(item.get("permalink") or ""),
                    price_original=price,
                    currency=currency,  # type: ignore[arg-type]
                    seller_name=seller_name,
                    seller_type="official_shop" if is_official else "private_reseller",
                    condition_hint=cond,
                    in_stock=int(item.get("available_quantity") or 1) > 0,
                    image_url=str(item.get("thumbnail") or ""),
                )
            )
        return results

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        for card in soup.select("li.ui-search-layout__item, div.poly-card"):
            link_el = card.select_one("a.poly-component__title, a.ui-search-link, h2 a, h3 a")
            if not link_el:
                continue
            title = link_el.get_text(" ", strip=True)
            href = link_el.get("href", "").split("#")[0]
            price_el = card.select_one(".andes-money-amount__fraction, .price-tag-fraction")
            price = parse_ars_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not title or not price:
                continue
            img_el = card.select_one("img")
            results.append(
                RawListing(
                    external_id=make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    price_original=price,
                    currency="ARS",
                    seller_name="Mercado Libre AR",
                    seller_type="private_reseller",
                    condition_hint=detect_condition_hint(title),
                    in_stock=True,
                    image_url=(img_el.get("data-src") or img_el.get("src") or "") if img_el else "",
                )
            )
            if len(results) >= max_results:
                break
        return results


class TiendanubeConnector(BaseConnector):
    """Adaptador genérico para cualquier tienda argentina en Tiendanube (Toyz, Gemu, Blinktrashh, Yokai, etc.)."""

    DEFAULT_SWEEP_QUERIES = ("gundam", "bandai")
    default_cache_hours = 6.0

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/search/?q={quote_plus(query)}"
        )
        html = await self.fetch_text(client, url)
        return self.parse_html(html, max_results=max_results)

    async def fetch_global_catalog(
        self,
        client: httpx.AsyncClient,
        *,
        max_pages: int = 8,
    ) -> tuple[list[RawListing], int, str, bool]:
        """Barrido global paginado Tiendanube (por catalog_url o búsqueda amplia paginada)."""
        cat_url = self.get_catalog_url()
        if cat_url:
            items, pages = await self.fetch_catalog(client, catalog_url=cat_url, max_pages=max_pages)
            return items, pages, "catalog_url", True

        combined: list[RawListing] = []
        seen: set[str] = set()
        total_pages = 0
        per_q_pages = max(1, min(int(max_pages or 4), 5))
        all_exhausted = True
        last_exc: Exception | None = None

        for q in self.get_sweep_queries():
            q_url = (
                self.search_url_template.format(query=quote_plus(q))
                if self.search_url_template
                else f"{self.base_url}/search/?q={quote_plus(q)}"
            )
            try:
                batch, pages = await self.fetch_catalog(client, catalog_url=q_url, max_pages=per_q_pages)
                total_pages += pages
                if pages >= per_q_pages:
                    all_exhausted = False
            except ConnectorBlockedError:
                if combined:
                    break
                raise
            except Exception as exc:
                last_exc = exc
                all_exhausted = False
                continue
            for it in batch:
                if it.external_id in seen:
                    continue
                seen.add(it.external_id)
                combined.append(it)

        if not combined and last_exc is not None:
            raise last_exc
        return combined, max(1, total_pages), "global_sweep", all_exhausted

    async def fetch_catalog(
        self,
        client: httpx.AsyncClient,
        catalog_url: str | None = None,
        max_pages: int = 8,
    ) -> tuple[list[RawListing], int]:
        """Paginación nativa Tiendanube (?page=N&results_only=true), limpiando mpage= si viene en la URL."""
        base_cat = (catalog_url or self.get_catalog_url()).strip()
        if not base_cat:
            return [], 0

        combined: list[RawListing] = []
        seen: set[str] = set()
        pages_fetched = 0
        limit_pages = max(1, min(int(max_pages or 8), 25))

        for page in range(1, limit_pages + 1):
            url = self.build_paginated_url(
                base_cat,
                page,
                page_param="page",
                extra_params={"results_only": "true"} if page > 1 else None,
            )
            try:
                html = await self.fetch_text(client, url)
            except httpx.HTTPStatusError as exc:
                if page > 1 and exc.response is not None and exc.response.status_code == 404:
                    break
                raise
            pages_fetched += 1
            items = self.parse_html(html, max_results=200)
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

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        seen_urls: set[str] = set()
        selectors = (
            ".js-item-product, .item-product, div[data-product-id], "
            ".product-item, article.product"
        )
        for card in soup.select(selectors):
            link_el = card.select_one("a.item-link, a.js-item-name, .item-name a, h2 a, h3 a, a[href*='/productos/']")
            if not link_el:
                continue
            title_el = card.select_one(".js-item-name, .item-name, .product-name")
            title = (title_el.get_text(" ", strip=True) if title_el else link_el.get_text(" ", strip=True)).strip()
            href = self.resolve_url(link_el.get("href", ""))
            price_el = card.select_one(
                ".js-price-display, .item-price, span[data-product-price], .price-display, .price"
            )
            price = parse_ars_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not title or not price or href in seen_urls:
                continue
            seen_urls.add(href)
            card_low = card.get_text(" ", strip=True).lower()
            sold_out = any(w in card_low for w in ("sin stock", "agotado", "out of stock"))
            prod_id = card.get("data-product-id") or make_external_id(self.slug, href, title)
            img_el = card.select_one("img")
            img_url = ""
            if img_el:
                raw_src = img_el.get("data-src") or img_el.get("src") or ""
                if raw_src.startswith("//"):
                    img_url = "https:" + raw_src
                elif raw_src:
                    img_url = self.resolve_url(raw_src)
            results.append(
                RawListing(
                    external_id=str(prod_id),
                    title=title,
                    url=href,
                    price_original=price,
                    currency="ARS",
                    seller_name=self.name,
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=not sold_out,
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                break
        return results


class WooCommerceConnector(BaseConnector):
    """Adaptador genérico para tiendas WooCommerce argentinas (ej. gunpla.com.ar)."""

    DEFAULT_SWEEP_QUERIES = ("gundam", "bandai")
    default_cache_hours = 6.0
    uses_path_pagination = True

    async def fetch_global_catalog(
        self,
        client: httpx.AsyncClient,
        *,
        max_pages: int = 8,
    ) -> tuple[list[RawListing], int, str, bool]:
        """Usa WooCommerce Store API paginada (100/pág) para bajar todo el catálogo en 1-3 requests."""
        cat_url = self.get_catalog_url()
        if cat_url:
            items, pages = await self.fetch_catalog(client, catalog_url=cat_url, max_pages=max_pages)
            return items, pages, "catalog_url", True

        combined: list[RawListing] = []
        seen: set[str] = set()
        pages_fetched = 0
        limit_pages = max(1, min(int(max_pages or 6), 10))
        reached_end = False

        for page in range(1, limit_pages + 1):
            api_url = f"{self.base_url}/wp-json/wc/store/v1/products?per_page=100&page={page}"
            try:
                resp = await client.get(
                    api_url,
                    headers={"User-Agent": "PriceHunter/0.1", "Accept": "application/json"},
                    timeout=self.timeout_seconds,
                )
                if resp.status_code != 200:
                    break
                payload = resp.json()
                if not isinstance(payload, list):
                    break
            except Exception:
                break

            pages_fetched += 1
            parsed = self.parse_store_api(payload, max_results=120)
            for it in parsed:
                if it.external_id in seen:
                    continue
                seen.add(it.external_id)
                combined.append(it)
            if len(payload) < 100:
                reached_end = True
                break

        if combined:
            return combined, pages_fetched, "woocommerce_api", reached_end

        return await super().fetch_global_catalog(client, max_pages=max_pages)

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        # 1. Intentar WooCommerce Store API pública (/wp-json/wc/store/v1/products)
        api_url = f"{self.base_url}/wp-json/wc/store/v1/products?search={quote_plus(query)}&per_page={max_results}"
        try:
            resp = await client.get(
                api_url,
                headers={"User-Agent": "PriceHunter/0.1", "Accept": "application/json"},
                timeout=self.timeout_seconds,
            )
            if resp.status_code == 200 and isinstance(resp.json(), list):
                parsed = self.parse_store_api(resp.json(), max_results=max_results)
                if parsed:
                    return parsed
        except Exception:
            pass

        # 2. Fallback HTML WooCommerce clásico
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/?s={quote_plus(query)}&post_type=product"
        )
        html = await self.fetch_text(client, url)
        return self.parse_html(html, max_results=max_results)

    def parse_store_api(self, items: list[dict], max_results: int = 12) -> list[RawListing]:
        results: list[RawListing] = []
        for item in items[:max_results]:
            title = BeautifulSoup(str(item.get("name") or ""), "lxml").get_text(" ", strip=True)
            href = str(item.get("permalink") or "")
            prices = item.get("prices") or {}
            minor = int(prices.get("currency_minor_unit") or 2)
            raw_price = prices.get("price") or prices.get("sale_price") or prices.get("regular_price")
            if not title or not raw_price:
                continue
            try:
                price = float(raw_price) / (10 ** minor)
            except (ValueError, TypeError):
                continue
            if price < 1000:
                continue
            images = item.get("images") or []
            results.append(
                RawListing(
                    external_id=str(item.get("id") or make_external_id(self.slug, href, title)),
                    title=title,
                    url=href,
                    price_original=price,
                    currency="ARS",
                    seller_name=self.name,
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=bool(item.get("is_in_stock", True)),
                    image_url=str(images[0].get("src", "")) if images else "",
                )
            )
        return results

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        for card in soup.select("li.product, div.product-small, article.product"):
            link_el = card.select_one("a.woocommerce-LoopProduct-link, .woocommerce-loop-product__title a, h2 a, a[href*='/producto/'], a[href*='/product/']")
            if not link_el:
                continue
            title_el = card.select_one(
                ".woocommerce-loop-product__title, .product-title, .wc-block-grid__product-title, h2, h3"
            )
            title = (title_el.get_text(" ", strip=True) if title_el else link_el.get_text(" ", strip=True)).strip()
            title = re.sub(r"\s*\$\s*[\d.,]+.*$", "", title).strip()
            title = re.sub(r"\s*(?:agregar al carrito|añadir al carrito|leer más|ver opciones)\s*$", "", title, flags=re.I).strip()
            href = self.resolve_url(link_el.get("href", ""))
            # Si hay oferta (<ins>), priorizar el precio rebajado
            price_el = card.select_one(".price ins .amount, .price .amount, .price")
            price = parse_ars_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not title or not price:
                continue
            sold_out = "outofstock" in " ".join(card.get("class", [])).lower() or "agotado" in card.get_text(" ", strip=True).lower()
            img_el = card.select_one("img")
            results.append(
                RawListing(
                    external_id=make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    price_original=price,
                    currency="ARS",
                    seller_name=self.name,
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=not sold_out,
                    image_url=(img_el.get("data-src") or img_el.get("src") or "") if img_el else "",
                )
            )
            if len(results) >= max_results:
                break
        return results


class ShopifyConnector(BaseConnector):
    """Adaptador genérico para cualquier tienda Shopify en ARS, USD o JPY (AR o JP, ej. Solaris Japan)."""

    rate_limit_delay = 0.8
    default_cache_hours = 6.0
    DEFAULT_SWEEP_QUERIES = ("RG 1/144 Gundam", "HG 1/144 Gundam", "MG 1/100 Gundam", "Bandai Gunpla")
    default_sweep_max_results = 10

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        api_url = (
            f"{self.base_url}/search/suggest.json?q={quote_plus(query)}"
            f"&resources[type]=product&resources[limit]={max_results}"
        )
        resp = await client.get(api_url, headers={"User-Agent": "PriceHunter/0.1"}, timeout=self.timeout_seconds)
        resp.raise_for_status()
        return self.parse_suggest_json(resp.json(), max_results=max_results)

    def parse_suggest_json(self, data: dict, max_results: int = 12) -> list[RawListing]:
        products = data.get("resources", {}).get("results", {}).get("products", [])
        results: list[RawListing] = []
        for p in products[:max_results]:
            title = str(p.get("title") or "").strip()
            raw_p = str(p.get("price") or "").strip()
            if self.currency == "ARS":
                price = parse_ars_price(raw_p)
            else:
                try:
                    val = float(raw_p.replace(",", ""))
                    price = val if val > 1.0 else None
                except ValueError:
                    price = None
            href = self.resolve_url(str(p.get("url") or ""))
            if not title or not price:
                continue
            results.append(
                RawListing(
                    external_id=str(p.get("id") or make_external_id(self.slug, href, title)),
                    title=title,
                    url=href,
                    proxy_url=href,
                    price_original=price,
                    currency=self.currency,  # type: ignore[arg-type]
                    seller_name=self.name,
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=bool(p.get("available", True)),
                    image_url=str(p.get("image") or ""),
                )
            )
        return results


class GenericJsonLdConnector(BaseConnector):
    """Adaptador universal basado en Schema.org JSON-LD + heurística HTML (útil para Wix / sitios a medida)."""

    rate_limit_delay = 0.8
    default_cache_hours = 6.0
    DEFAULT_SWEEP_QUERIES = ("gundam", "bandai")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/search?q={quote_plus(query)}"
        )
        html = await self.fetch_text(client, url)
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []

        # 1. Extraer productos desde JSON-LD (Schema.org Product / ItemList)
        for script in soup.select("script[type='application/ld+json']"):
            if not script.string:
                continue
            try:
                data = json.loads(script.string)
            except json.JSONDecodeError:
                continue
            for prod in self._find_products(data):
                title = str(prod.get("name") or "").strip()
                offers = prod.get("offers") or {}
                if isinstance(offers, list):
                    offers = offers[0] if offers else {}
                raw_price = offers.get("price") or offers.get("lowPrice")
                price = parse_ars_price(str(raw_price or ""))
                href = self.resolve_url(str(prod.get("url") or offers.get("url") or ""))
                if not title or not price:
                    continue
                avail = str(offers.get("availability") or "").lower()
                in_stock = "outofstock" not in avail
                img = prod.get("image") or ""
                if isinstance(img, list):
                    img = img[0] if img else ""
                results.append(
                    RawListing(
                        external_id=str(prod.get("sku") or make_external_id(self.slug, href, title)),
                        title=title,
                        url=href or self.base_url,
                        price_original=price,
                        currency=self.currency,  # type: ignore[arg-type]
                        seller_name=self.name,
                        seller_type="official_shop",
                        condition_hint="new_unbuilt",
                        in_stock=in_stock,
                        image_url=str(img),
                    )
                )
                if len(results) >= max_results:
                    return results

        # 1b. Extraer productos de Wix Stores (documentType: public/stores/products, ej. GundamStoreArgentina)
        seen_wix: set[str] = set()
        for m in re.finditer(
            r'"title":"([^"]{3,180})","url":"([^"]+)","id":"([^"]+)","documentType":"public\\/stores\\/products","price":"([^"]+)"(?:,"inStock":(true|false))?',
            html,
        ):
            title = m.group(1).replace("\\/", "/")
            href = m.group(2).replace("\\/", "/")
            prod_id = m.group(3)
            price = parse_ars_price(m.group(4))
            in_stock = (m.group(5) or "true") == "true"
            if not title or not price or prod_id in seen_wix:
                continue
            seen_wix.add(prod_id)
            # Buscar media ID cercano justo antes de "title" para armar la URL de imagen estática de Wix
            pre_chunk = html[max(0, m.start() - 260) : m.start()]
            img_m = re.search(r'"([a-f0-9]+_[a-f0-9]+~mv2\.(?:png|jpe?g|webp))"', pre_chunk, re.I)
            img_url = f"https://static.wixstatic.com/media/{img_m.group(1)}" if img_m else ""
            results.append(
                RawListing(
                    external_id=prod_id,
                    title=title,
                    url=href,
                    price_original=price,
                    currency=self.currency,  # type: ignore[arg-type]
                    seller_name=self.name,
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=in_stock,
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                return results

        # 2. Fallback HTML genérico para tarjetas de producto (PrestaShop, Wix Stores, Empretienda, etc.)
        seen_hrefs: set[str] = set()
        for card in soup.select("[data-hook='product-list-grid-item'], article.product-miniature, .product-card, article"):
            link_el = card.select_one("h2 a[href], h3 a[href], .s_title_block a[href], .product-title a[href], a[href]")
            if not link_el:
                continue
            title_el = card.select_one("[data-hook='product-item-name'], .s_title_block a, .product-title a, h2, h3, .title")
            title = (title_el.get_text(" ", strip=True) if title_el else link_el.get_text(" ", strip=True)).strip()
            price_el = card.select_one("[data-hook='product-item-price-to-pay'], [itemprop='price'], .price, [class*='price']")
            price = parse_ars_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not title or not price:
                continue
            href = self.resolve_url(link_el.get("href", ""))
            if href in seen_hrefs:
                continue
            seen_hrefs.add(href)
            img_el = card.select_one("img")
            img_src = ""
            if img_el:
                raw_img = img_el.get("data-src") or img_el.get("data-original") or img_el.get("src") or ""
                if raw_img and not str(raw_img).startswith("data:"):
                    img_src = self.resolve_url(str(raw_img))
            card_low = card.get_text(" ", strip=True).lower()
            oos_node = card.select_one(".out-of-stock, .out_of_stock, .product-unavailable, .pro_out_of_stock, .sold_out")
            in_stock = not oos_node and not any(
                m in card_low for m in ("agotado", "sin stock", "out of stock", "no disponible")
            )
            prod_id = str(card.get("data-id-product") or "").strip()
            results.append(
                RawListing(
                    external_id=prod_id or make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    price_original=price,
                    currency=self.currency,  # type: ignore[arg-type]
                    seller_name=self.name,
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=in_stock,
                    image_url=img_src,
                )
            )
            if len(results) >= max_results:
                break
        return results

    @staticmethod
    def _find_products(node: object) -> list[dict]:
        found: list[dict] = []
        if isinstance(node, dict):
            node_type = node.get("@type")
            if node_type == "Product" or (isinstance(node_type, list) and "Product" in node_type):
                found.append(node)
            for val in node.values():
                found.extend(GenericJsonLdConnector._find_products(val))
        elif isinstance(node, list):
            for el in node:
                found.extend(GenericJsonLdConnector._find_products(el))
        return found
