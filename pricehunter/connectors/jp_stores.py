"""Conectores para tiendas japonesas: Suruga-ya JP/EN, Mercari JP, JDirectItems, Mandarake, Amazon JP, HLJ, AmiAmi y Plaza Japan."""

from __future__ import annotations

import asyncio
import json
import re
from typing import Any
from urllib.parse import quote_plus

import httpx
from bs4 import BeautifulSoup

from pricehunter.connectors.base import (
    BaseConnector,
    ConnectorBlockedError,
    build_proxy_url,
    detect_condition_hint,
    detect_jp_seller_type,
    make_external_id,
    parse_jpy_price,
)
from pricehunter.db.models import RawListing


class SurugayaJPConnector(BaseConnector):
    """Scraper para Suruga-ya Japón (suruga-ya.jp)."""

    rate_limit_delay = 1.8
    default_cache_hours = 8.0
    DEFAULT_SWEEP_QUERIES = ("ガンプラ RG 1/144", "ガンプラ HG 1/144")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/search?category=5&search_word={quote_plus(query)}&inStock=Off"
        )
        html = await self.fetch_text(client, url, headers={"Accept-Language": "ja-JP,ja;q=0.9"})
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        cards = soup.select(".item_box, .item, div[class*='item_box']")
        for card in cards:
            link_el = card.select_one("p.title a, .title a, a[href*='/product/detail/']")
            if not link_el:
                continue
            title = link_el.get_text(" ", strip=True)
            href = self.resolve_url(link_el.get("href", ""))
            price_el = card.select_one(".price_teika strong, .price strong, .price_teika, .item_price")
            price = parse_jpy_price(price_el.get_text(" ", strip=True) if price_el else card.get_text(" ", strip=True))
            if not title or not price:
                continue
            sold_out = "品切れ" in card.get_text(" ", strip=True)
            img_el = card.select_one("img")
            img_url = self.resolve_url(img_el.get("src", "")) if img_el and img_el.get("src") else ""
            results.append(
                RawListing(
                    external_id=make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    proxy_url=build_proxy_url(href, self.proxy_name),
                    price_original=price,
                    currency="JPY",
                    seller_name="Suruga-ya JP Oficial",
                    seller_type="official_shop",
                    condition_hint=detect_condition_hint(title),
                    in_stock=not sold_out,
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                break
        return results


class SurugayaENConnector(BaseConnector):
    """Scraper para Suruga-ya Internacional (suruga-ya.com, con campañas Free Shipping)."""

    rate_limit_delay = 1.8
    default_cache_hours = 8.0
    DEFAULT_SWEEP_QUERIES = ("Bandai RG 1/144", "Bandai HG 1/144")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/en/products?keyword={quote_plus(query)}&btn_search="
        )
        html = await self.fetch_text(client, url, headers={"Accept-Language": "en-US,en;q=0.9"})
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        for card in soup.select(".product-item, .item-box, .list-product li, article"):
            link_el = card.select_one("a[href*='/en/product/'], .product-name a, h2 a, h3 a")
            if not link_el:
                continue
            title = link_el.get_text(" ", strip=True)
            href = self.resolve_url(link_el.get("href", ""))
            price_el = card.select_one(".price-sale, .price, [class*='price']")
            price = parse_jpy_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not title or not price:
                continue
            img_el = card.select_one("img")
            img_url = self.resolve_url(img_el.get("src", "")) if img_el and img_el.get("src") else ""
            results.append(
                RawListing(
                    external_id=make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    proxy_url=href,  # Envío internacional directo
                    price_original=price,
                    currency="JPY",
                    seller_name="Suruga-ya Internacional",
                    seller_type="official_shop",
                    condition_hint=detect_condition_hint(title),
                    in_stock="out of stock" not in card.get_text(" ", strip=True).lower(),
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                break
        return results


class MercariJPConnector(BaseConnector):
    """Parser de Mercari Japan con detección de Mercari Shops oficiales (Mandarake, Suruga-ya, etc.)."""

    rate_limit_delay = 1.6
    default_cache_hours = 6.0
    DEFAULT_SWEEP_QUERIES = ("ガンプラ RG 1/144", "ガンプラ HG 1/144")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/search?keyword={quote_plus(query)}&status=on_sale"
        )
        html = await self.fetch_text(client, url, headers={"Accept-Language": "ja-JP,ja;q=0.9"})
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        extra_kw = self.config.get("official_shop_keywords", [])

        # 1. Intentar __NEXT_DATA__ si está presente en SSR
        next_data = soup.select_one("script#__NEXT_DATA__")
        if next_data and next_data.string:
            try:
                payload = json.loads(next_data.string)
                items = self._extract_next_items(payload)
                for item in items:
                    title = str(item.get("name") or item.get("title") or "").strip()
                    price = float(item.get("price") or 0)
                    item_id = str(item.get("id") or "")
                    if not title or price < 100 or not item_id:
                        continue
                    is_shop = item_id.startswith("shops_") or bool(item.get("shopName")) or item.get("itemType") == "ITEM_TYPE_BEYOND"
                    seller = str(item.get("shopName") or item.get("sellerName") or ("Mercari Shops" if is_shop else "Vendedor Particular"))
                    seller_type = detect_jp_seller_type(seller, extra_kw)
                    if is_shop and seller_type == "private_reseller":
                        seller_type = "official_shop"
                    if self.official_sellers_only and seller_type != "official_shop":
                        continue
                    path = f"/shops/product/{item_id}" if is_shop and not item_id.startswith("m") else f"/item/{item_id}"
                    href = self.resolve_url(path)
                    thumbs = item.get("thumbnails") or []
                    results.append(
                        RawListing(
                            external_id=item_id,
                            title=title,
                            url=href,
                            proxy_url=build_proxy_url(href, self.proxy_name),
                            price_original=price,
                            currency="JPY",
                            seller_name=seller,
                            seller_type=seller_type,
                            condition_hint=detect_condition_hint(title),
                            in_stock=str(item.get("status", "on_sale")).lower() in ("on_sale", "item_status_on_sale", "1", "true"),
                            image_url=thumbs[0] if thumbs else "",
                        )
                    )
                    if len(results) >= max_results:
                        return results
            except (ValueError, TypeError, json.JSONDecodeError):
                pass

        # 2. Fallback por tarjetas HTML estándar
        for card in soup.select("li[data-testid='item-cell'], .merItemThumbnail, a[href*='/item/'], a[href*='/shops/product/']"):
            link_el = card if card.name == "a" else card.select_one("a[href*='/item/'], a[href*='/shops/product/']")
            if not link_el:
                continue
            href = self.resolve_url(link_el.get("href", ""))
            title_el = card.select_one("[data-testid='thumbnail-item-name'], .itemName, span[title], img[alt]")
            title = ""
            if title_el:
                title = title_el.get("alt") if title_el.name == "img" else title_el.get_text(" ", strip=True)
            title = (title or link_el.get_text(" ", strip=True)).strip()
            price_el = card.select_one("[data-testid='price'], .number, [class*='price']")
            price = parse_jpy_price(price_el.get_text(" ", strip=True) if price_el else card.get_text(" ", strip=True))
            if not title or not price:
                continue
            seller_el = card.select_one("[data-testid='shop-name'], .shop-name")
            seller_name = seller_el.get_text(" ", strip=True) if seller_el else ""
            is_shop = "/shops/product/" in href or bool(seller_name)
            if not seller_name:
                seller_name = "Mercari Shops" if is_shop else "Particular Mercari"
            seller_type = detect_jp_seller_type(f"{seller_name} {title}", extra_kw)
            if is_shop and seller_type == "private_reseller":
                seller_type = "official_shop"
            if self.official_sellers_only and seller_type != "official_shop":
                continue
            img_el = card.select_one("img")
            results.append(
                RawListing(
                    external_id=make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    proxy_url=build_proxy_url(href, self.proxy_name),
                    price_original=price,
                    currency="JPY",
                    seller_name=seller_name,
                    seller_type=seller_type,
                    condition_hint=detect_condition_hint(title),
                    in_stock="sold" not in card.get_text(" ", strip=True).lower(),
                    image_url=img_el.get("src", "") if img_el else "",
                )
            )
            if len(results) >= max_results:
                break
        return results

    @staticmethod
    def _extract_next_items(obj: object) -> list[dict]:
        found: list[dict] = []
        if isinstance(obj, dict):
            if "items" in obj and isinstance(obj["items"], list):
                found.extend([x for x in obj["items"] if isinstance(x, dict) and "price" in x])
            for v in obj.values():
                found.extend(MercariJPConnector._extract_next_items(v))
        elif isinstance(obj, list):
            for el in obj:
                found.extend(MercariJPConnector._extract_next_items(el))
        return found


class JDirectShoppingConnector(BaseConnector):
    """Scraper para JDirectItems Shopping (ex Yahoo! Shopping Japan)."""

    rate_limit_delay = 1.6
    default_cache_hours = 6.0
    DEFAULT_SWEEP_QUERIES = ("ガンプラ RG 1/144", "ガンプラ HG 1/144")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/search?p={quote_plus(query)}&X=2"
        )
        html = await self.fetch_text(client, url, headers={"Accept-Language": "ja-JP,ja;q=0.9"})
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        cards = soup.select("li.LoopList__item, div[class*='SearchResult_SearchResult__item'], .elItem")
        for card in cards:
            link_el = card.select_one("a[href*='store.shopping.yahoo.co.jp'], a[class*='Title'], h2 a, h3 a")
            if not link_el:
                continue
            title = link_el.get_text(" ", strip=True)
            href = self.resolve_url(link_el.get("href", ""))
            price_el = card.select_one("[class*='Price'], .elPriceValue, .price")
            price = parse_jpy_price(price_el.get_text(" ", strip=True) if price_el else card.get_text(" ", strip=True))
            if not title or not price:
                continue
            seller_el = card.select_one("[class*='StoreName'], .elStoreName")
            seller = seller_el.get_text(" ", strip=True) if seller_el else "Tienda JDirectItems"
            seller_type = detect_jp_seller_type(seller)
            if seller_type == "private_reseller":
                seller_type = "retail_store"
            img_el = card.select_one("img")
            results.append(
                RawListing(
                    external_id=make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    proxy_url=build_proxy_url(href, self.proxy_name),
                    price_original=price,
                    currency="JPY",
                    seller_name=seller,
                    seller_type=seller_type,
                    condition_hint=detect_condition_hint(title),
                    in_stock=True,
                    image_url=img_el.get("src", "") if img_el else "",
                )
            )
            if len(results) >= max_results:
                break
        return results


class MandarakeConnector(BaseConnector):
    """Scraper directo para Mandarake (order.mandarake.co.jp) con warmup automático de sesión."""

    rate_limit_delay = 1.6
    default_cache_hours = 6.0
    DEFAULT_SWEEP_QUERIES = ("RG 1/144 Gundam", "HG 1/144 Gundam")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/order/listPage/list?soldOut=1&keyword={quote_plus(query)}&lang=en"
        )
        hdrs = {"Accept-Language": "en-US,en;q=0.9,ja;q=0.7"}
        html = await self.fetch_text(client, url, headers=hdrs)
        # Mandarake devuelve una pantalla splash (~9.8KB) en el 1er hit sin cookie de sesión; reintentar 1 vez con la cookie recibida
        if len(html) < 25_000 and "detailPage/item" not in html and "mandarake" in html.lower():
            html = await self.fetch_text(client, url, headers=hdrs)
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        seen: set[str] = set()
        for card in soup.select(".entry .block, .thumlarge .block, div.block"):
            # Priorizar .title a (en el DOM aparece primero el <a> de la miniatura <img> sin texto)
            link_el = card.select_one(".title a") or card.select_one("a[href*='/order/detailPage/item']")
            if not link_el:
                continue
            title = link_el.get_text(" ", strip=True)
            raw_href = str(link_el.get("href", ""))
            item_code = str(card.get("data-itemidx") or "").strip()
            if not item_code:
                m_code = re.search(r"itemCode=(\d+)", raw_href)
                item_code = m_code.group(1) if m_code else ""
            href = (
                f"{self.base_url}/order/detailPage/item?itemCode={item_code}&lang=en"
                if item_code
                else self.resolve_url(raw_href)
            )
            price_el = card.select_one(".price p, .price")
            price = parse_jpy_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not title or not price:
                continue
            ext_id = item_code or make_external_id(self.slug, href, title)
            if ext_id in seen:
                continue
            seen.add(ext_id)
            shop_el = card.select_one(".shop")
            shop_name = f"Mandarake {shop_el.get_text(strip=True)}" if shop_el else "Mandarake"
            img_el = card.select_one("img")
            sold_out = "sold out" in card.get_text(" ", strip=True).lower()
            results.append(
                RawListing(
                    external_id=ext_id,
                    title=title,
                    url=href,
                    proxy_url=href,  # Mandarake envía directo internacionalmente
                    price_original=price,
                    currency="JPY",
                    seller_name=shop_name,
                    seller_type="official_shop",
                    condition_hint=detect_condition_hint(title),
                    in_stock=not sold_out,
                    image_url=self.resolve_url(img_el.get("src", "")) if img_el and img_el.get("src") else "",
                )
            )
            if len(results) >= max_results:
                break
        return results


class AmazonJPConnector(BaseConnector):
    """Scraper resiliente para Amazon Japan (amazon.co.jp)."""

    rate_limit_delay = 2.4
    default_cache_hours = 8.0
    DEFAULT_SWEEP_QUERIES = ("BANDAI SPIRITS RG 1/144", "BANDAI SPIRITS HG 1/144")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/-/en/s?k={quote_plus(query)}"
        )
        # Si la tienda tiene activado "Solo vendedores oficiales", filtrar directo a vendido por Amazon.co.jp (evita revendedores a +100% MSRP)
        if self.official_sellers_only and "emi=" not in url:
            sep = "&" if "?" in url else "?"
            url = f"{url}{sep}emi=AN1VRQENFRJN5"
        html = await self.fetch_text(client, url, headers={"Accept-Language": "en-US,en;q=0.9,ja;q=0.8"})
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        seen: set[str] = set()
        for card in soup.select("div[data-component-type='s-search-result']"):
            asin = (card.get("data-asin") or "").strip()
            h2_el = card.select_one("h2")
            link_el = card.select_one("h2 a, a[href*='/dp/']")
            if not link_el:
                continue
            title = (h2_el.get_text(" ", strip=True) if h2_el else link_el.get_text(" ", strip=True)).strip()
            href = self.resolve_url(link_el.get("href", "").split("?")[0])
            # Exigir precio activo de Buy Box (.a-price) para evitar publicaciones "See All Buying Options" sin stock directo
            price_el = card.select_one("span.a-price span.a-offscreen, span.a-price-whole")
            price = parse_jpy_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not title or not price:
                continue
            ext_id = asin or make_external_id(self.slug, href, title)
            if ext_id in seen:
                continue
            seen.add(ext_id)
            img_el = card.select_one("img.s-image")
            results.append(
                RawListing(
                    external_id=ext_id,
                    title=title,
                    url=href,
                    proxy_url=href,  # Amazon JP muchas veces envía directo o vía proxy
                    price_original=price,
                    currency="JPY",
                    seller_name="Amazon Japan",
                    seller_type="retail_store",
                    condition_hint=detect_condition_hint(title),
                    in_stock=True,
                    image_url=img_el.get("src", "") if img_el else "",
                )
            )
            if len(results) >= max_results:
                break
        return results


class HLJConnector(BaseConnector):
    """Scraper para HobbyLink Japan (hlj.com — Private Warehouse + livePrice JSON)."""

    rate_limit_delay = 1.2
    default_cache_hours = 6.0
    DEFAULT_SWEEP_QUERIES = ("RG 1/144 Gundam", "HG 1/144 Gundam", "MG 1/100 Gundam")

    async def search(self, client: httpx.AsyncClient, query: str, max_results: int = 12) -> list[RawListing]:
        url = (
            self.search_url_template.format(query=quote_plus(query))
            if self.search_url_template
            else f"{self.base_url}/search/?Word={quote_plus(query)}&StockLevel=In+Stock"
        )
        html = await self.fetch_text(client, url, headers={"Accept-Language": "en-US,en;q=0.9"})
        items = self.parse_html(html, max_results=max_results)
        if items:
            return items
        # Si los precios se cargan vía /search/livePrice/, resolverlos en lote
        return await self._parse_with_live_prices(client, html, max_results=max_results)

    async def _parse_with_live_prices(
        self, client: httpx.AsyncClient, html: str, max_results: int = 12
    ) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        stubs: list[dict] = []
        codes: list[str] = []
        for card in soup.select(".search-widget-block")[:max_results]:
            link_el = card.select_one(".product-item-name a, a.item-img-wrapper")
            if not link_el:
                continue
            title_el = card.select_one(".product-item-name")
            title = (title_el.get_text(" ", strip=True) if title_el else link_el.get_text(" ", strip=True)).strip()
            href = self.resolve_url(link_el.get("href", ""))
            stock_div = card.select_one("div[id$='_stock']")
            code = stock_div["id"].rsplit("_stock", 1)[0] if stock_div and stock_div.get("id") else ""
            if not title or not code:
                continue
            img_el = card.select_one("img")
            img_url = ""
            if img_el:
                src = img_el.get("data-src") or img_el.get("src") or ""
                if src:
                    img_url = "https:" + src if src.startswith("//") else self.resolve_url(src)
            stubs.append({"code": code, "title": title, "href": href, "img_url": img_url})
            codes.append(code)

        if not codes:
            return []

        price_data: dict = {}
        try:
            for i in range(0, len(codes), 24):
                chunk = codes[i : i + 24]
                r = await client.get(
                    f"{self.base_url}/search/livePrice/",
                    params={"item_codes": ",".join(chunk)},
                    headers={"User-Agent": "Mozilla/5.0", "X-Requested-With": "XMLHttpRequest"},
                    timeout=12.0,
                )
                if r.status_code == 200 and isinstance(r.json(), dict):
                    price_data.update(r.json())
        except Exception:
            if not price_data:
                return []

        results: list[RawListing] = []
        for st in stubs:
            info = price_data.get(st["code"]) or {}
            raw_jpy = info.get("JPYspecial_price") or info.get("JPYprice")
            try:
                price = float(str(raw_jpy).replace(",", "")) if raw_jpy else 0.0
            except ValueError:
                price = 0.0
            if price < 100:
                continue
            in_stock = self.is_live_item_in_stock(info)
            results.append(
                RawListing(
                    external_id=st["code"],
                    title=st["title"],
                    url=st["href"],
                    proxy_url=st["href"],
                    price_original=price,
                    currency="JPY",
                    seller_name="HobbyLink Japan (HLJ)",
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=in_stock,
                    image_url=st["img_url"],
                )
            )
        return results

    @staticmethod
    def is_live_item_in_stock(info: dict) -> bool:
        """Valida stock real en HLJ descartando backorder, preorder sin stock, orderstop y discontinued."""
        code = str(info.get("stockStatusCode") or "").strip().lower()
        avail = str(info.get("availability") or "").strip().lower()
        expl = str(info.get("delivery_explanation_text") or "").strip().lower()
        if "temporarily out of stock" in expl or "out of stock" in expl:
            return False
        if code in ("backorder", "orderstop", "discontinued", "outofstock", "oos", "future"):
            return False
        if any(w in avail for w in ("backorder", "out of stock", "discontinued", "order stop", "preorder", "future")):
            return False
        if code in ("instock", "in_stock", "lowstock", "low_stock") or avail in ("in stock", "low stock"):
            return True
        # Fallback por inventario virtual numérico si el código viene vacío
        try:
            return int(str(info.get("virtual_inventory") or "0")) > 0
        except ValueError:
            return False

    def parse_html(self, html: str, max_results: int = 12) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        for card in soup.select(".search-widget-block, .product-list-item, .product-item"):
            link_el = card.select_one(".product-item-name a, a[href*='/1-144-'], a[href*='/product/'], h3 a")
            if not link_el:
                continue
            title = link_el.get_text(" ", strip=True)
            href = self.resolve_url(link_el.get("href", ""))
            price_el = card.select_one(".price, .product-price")
            price_text = price_el.get_text(" ", strip=True) if price_el else ""
            price = parse_jpy_price(price_text)
            if not title or not price:
                continue
            stock_text = card.get_text(" ", strip=True).lower()
            in_stock = not any(w in stock_text for w in ("discontinued", "out of stock", "order stop"))
            img_el = card.select_one("img")
            img_url = ""
            if img_el:
                src = img_el.get("data-src") or img_el.get("src") or ""
                if src:
                    img_url = "https:" + src if src.startswith("//") else self.resolve_url(src)
            results.append(
                RawListing(
                    external_id=make_external_id(self.slug, href, title),
                    title=title,
                    url=href,
                    proxy_url=href,
                    price_original=price,
                    currency="JPY",
                    seller_name="HobbyLink Japan (HLJ)",
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=in_stock,
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                break
        return results


class AmiAmiConnector(BaseConnector):
    """Conector oficial para AmiAmi (API JSON pública, nuevos + pre-owned sin abrir, envío directo desde Japón)."""

    rate_limit_delay = 2.2
    DEFAULT_SWEEP_QUERIES = ("HG 1/144 Gundam", "RG 1/144 Gundam", "MG 1/100 Gundam")
    default_sweep_max_results = 50
    default_cache_hours = 6.0

    async def search(
        self,
        client: httpx.AsyncClient,
        query: str,
        max_results: int = 12,
    ) -> list[RawListing]:
        q = (query or "").strip()
        if not q:
            return []
        await asyncio.sleep(self.rate_limit_delay)
        pagemax = max(12, min(int(max_results or 20), 50))
        params: dict[str, Any] = {
            "pagemax": pagemax,
            "pagecnt": 1,
            "lang": "eng",
            "s_keywords": q,
        }
        # En búsquedas de texto amplias filtrar solo disponibles (nuevos + pre-owned); por JAN traer todo y evaluar flags
        if not (q.isdigit() and len(q) == 13):
            params["s_st_list_newitem_available"] = 1
            params["s_st_condition_flg"] = 1
        resp = await client.get(
            "https://api.amiami.com/api/v1.0/items",
            params=params,
            headers={
                "User-Agent": (
                    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
                    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
                ),
                "X-User-Key": "amiami_dev",
                "Origin": "https://www.amiami.com",
                "Referer": "https://www.amiami.com/",
                "Accept": "application/json, text/plain, */*",
                "Accept-Language": "en-US,en;q=0.9,ja;q=0.8",
            },
            timeout=self.timeout_seconds,
        )
        if resp.status_code in (403, 429, 503):
            raise ConnectorBlockedError(f"HTTP {resp.status_code} en AmiAmi API")
        resp.raise_for_status()
        data = resp.json()
        return self.parse_api_items(data, max_results=max_results)

    def parse_api_items(self, data: dict[str, Any], max_results: int = 50) -> list[RawListing]:
        items = data.get("items") or []
        results: list[RawListing] = []
        seen: set[str] = set()
        for it in items:
            if not isinstance(it, dict):
                continue
            gcode = str(it.get("gcode") or "").strip()
            title = str(it.get("gname") or "").strip()
            if not gcode or not title or gcode in seen:
                continue
            seen.add(gcode)
            raw_price = it.get("min_price") or it.get("c_price_taxed") or 0
            try:
                price = float(raw_price)
            except (TypeError, ValueError):
                price = 0.0
            if price < 100:
                continue
            in_stock = bool(it.get("instock_flg")) and not bool(it.get("order_closed_flg"))
            if bool(it.get("is_closed")):
                in_stock = False
            is_preowned = bool(it.get("condition_flg"))
            thumb = str(it.get("thumb_url") or "").strip()
            img_url = f"https://img.amiami.com{thumb}" if thumb.startswith("/") else thumb
            item_url = f"https://www.amiami.com/eng/detail/?gcode={gcode}"
            results.append(
                RawListing(
                    external_id=gcode,
                    title=title,
                    url=item_url,
                    proxy_url=item_url,
                    price_original=price,
                    currency="JPY",
                    seller_name="AmiAmi (Pre-owned)" if is_preowned else "AmiAmi (Nuevo)",
                    seller_type="official_shop",
                    condition_hint="opened_unbuilt" if is_preowned else "new_unbuilt",
                    in_stock=in_stock,
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                break
        return results


class PlazaJapanConnector(BaseConnector):
    """Conector para Plaza Japan (BigCommerce SSR en Osaka, precios en JPY, JAN en URL y envío directo)."""

    rate_limit_delay = 0.9
    DEFAULT_SWEEP_QUERIES = ("HG 1/144 Gundam", "RG 1/144 Gundam", "MG 1/100 Gundam")
    default_sweep_max_results = 48
    default_cache_hours = 6.0

    async def search(
        self,
        client: httpx.AsyncClient,
        query: str,
        max_results: int = 12,
    ) -> list[RawListing]:
        q = (query or "").strip()
        if not q:
            return []
        url = f"{self.base_url}/search.php?search_query={quote_plus(q)}"
        html = await self.fetch_text(client, url)
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 48) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        results: list[RawListing] = []
        seen: set[str] = set()
        for card in soup.select("li.product article.card, .productGrid article.card"):
            link_el = card.select_one(".card-title a[href], h4.card-title a[href], h3.card-title a[href]")
            if not link_el:
                continue
            title = link_el.get_text(" ", strip=True)
            raw_href = str(link_el.get("href") or "").strip()
            # Quitar parámetros efímeros (?searchuuid=...) para mantener URL y external_id estables (conserva el JAN en ruta)
            clean_href = self.resolve_url(raw_href.split("?")[0])
            prod_id = str(card.get("data-product-id") or "").strip()
            ext_id = prod_id or make_external_id(self.slug, clean_href, title)
            if not title or ext_id in seen:
                continue
            price_el = card.select_one("[data-product-price-without-tax], .price--withoutTax, .price")
            price = parse_jpy_price(price_el.get_text(" ", strip=True) if price_el else "")
            if not price or price < 100:
                continue
            seen.add(ext_id)
            btns_low = " ".join(
                el.get_text(" ", strip=True).lower()
                for el in card.select("a.button, button, .card-figcaption-button, .sale-flag-sash, .out-of-stock, .sold-out")
            )
            in_stock = (
                ("add to cart" in btns_low or "buy now" in btns_low)
                and ("out of stock" not in btns_low)
                and ("sold out" not in btns_low)
                and ("pre-order" not in btns_low)
            )
            img_el = card.select_one("img")
            img_url = ""
            if img_el:
                src = str(img_el.get("data-src") or img_el.get("src") or "").strip()
                if src and not src.endswith("loading.svg"):
                    img_url = "https:" + src if src.startswith("//") else self.resolve_url(src)
            results.append(
                RawListing(
                    external_id=ext_id,
                    title=title,
                    url=clean_href,
                    proxy_url=clean_href,
                    price_original=price,
                    currency="JPY",
                    seller_name="Plaza Japan",
                    seller_type="official_shop",
                    condition_hint="new_unbuilt",
                    in_stock=in_stock,
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                break
        return results


class YahooAuctionsJPConnector(BaseConnector):
    """Conector público para Yahoo! Auctions / JDirectItems Auction Japón (solo precios fijos Compra Ya / 即決, vía proxy)."""

    rate_limit_delay = 1.2
    DEFAULT_SWEEP_QUERIES = (
        "ガンプラ HG 1/144 未組立",
        "ガンプラ RG 1/144 未組立",
        "ガンプラ MG 1/100 未組立",
    )
    default_sweep_max_results = 48
    default_cache_hours = 6.0

    async def search(
        self,
        client: httpx.AsyncClient,
        query: str,
        max_results: int = 12,
    ) -> list[RawListing]:
        q = (query or "").strip()
        if not q:
            return []
        # fixed=1 filtra a precio fijo / Compra Ya (即決); istatus=1,3 filtra a Nuevo / Sin abrir
        url = (
            f"{self.base_url}/search/search?p={quote_plus(q)}"
            f"&fixed=1&istatus=1,3&n={max(20, min(int(max_results or 20), 50))}"
        )
        html = await self.fetch_text(client, url)
        return self.parse_html(html, max_results=max_results)

    def parse_html(self, html: str, max_results: int = 48) -> list[RawListing]:
        soup = BeautifulSoup(html, "lxml")
        nd_el = soup.select_one("script#__NEXT_DATA__")
        if not nd_el or not nd_el.string:
            return []
        try:
            payload = json.loads(nd_el.string)
            items = (
                payload.get("props", {})
                .get("pageProps", {})
                .get("initialState", {})
                .get("search", {})
                .get("items", {})
                .get("listing", {})
                .get("items")
                or []
            )
        except Exception:
            return []

        results: list[RawListing] = []
        seen: set[str] = set()
        for it in items:
            if not isinstance(it, dict):
                continue
            aid = str(it.get("auctionId") or "").strip()
            title = str(it.get("title") or "").strip()
            if not aid or not title or aid in seen:
                continue
            # Solo aceptar publicaciones con precio fijo / Compra Ya (即決) para no mezclar pujas iniciales falsas
            raw_price = it.get("buyNowPrice") or (it.get("price") if (it.get("isFixedPrice") or it.get("isFleamarketItem")) else 0)
            try:
                price = float(raw_price or 0)
            except (TypeError, ValueError):
                price = 0.0
            if price < 400:
                continue
            # Filtrar piezas 3D / resina / calcomanías ya en origen
            t_low = title.lower()
            if any(bad in t_low or bad in title for bad in ("改造パーツ", "3dプリント", "デカール", "ガレージキット", "レジン", "ジャンク", "組立済", "完成品")):
                continue
            seen.add(aid)
            seller_obj = it.get("seller") if isinstance(it.get("seller"), dict) else {}
            is_store = bool(seller_obj.get("isStore") or seller_obj.get("isCertifiedStore"))
            seller_name = str(seller_obj.get("displayName") or "").strip()
            if not seller_name or set(seller_name) == {"*"}:
                seller_name = "Yahoo! Auctions Store JP" if is_store else "Yahoo! Auctions JP"
            seller_type = detect_jp_seller_type(seller_name)
            if is_store and seller_type == "private_reseller":
                seller_type = "retail_store"
            if self.official_sellers_only and seller_type not in ("official_shop", "retail_store"):
                continue

            item_url = f"https://page.auctions.yahoo.co.jp/jp/auction/{aid}"
            img_url = str(it.get("imageUrl") or "").strip()
            results.append(
                RawListing(
                    external_id=aid,
                    title=title,
                    url=item_url,
                    proxy_url=build_proxy_url(item_url, self.proxy_name),
                    price_original=price,
                    currency="JPY",
                    seller_name=seller_name,
                    seller_type=seller_type,
                    condition_hint=detect_condition_hint(title) if detect_condition_hint(title) != "unknown" else "new_unbuilt",
                    in_stock=True,
                    image_url=img_url,
                )
            )
            if len(results) >= max_results:
                break
        return results
