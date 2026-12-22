"""Calculadora de costo base y costo real puesto en Argentina (Landed Cost)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
from typing import Any

from pricehunter.services.fx import get_effective_fx

DIRECT_SHIP_ADAPTERS = {"hlj", "mandarake", "amazon_jp", "surugaya_en", "shopify"}


@dataclass
class LandedBreakdown:
    price_original: float
    currency: str
    region: str
    price_ars_base: float
    proxy_fee_ars: float
    jp_domestic_ars: float
    intl_shipping_usd: float
    intl_shipping_ars: float
    customs_tax_ars: float
    customs_handling_ars: float
    price_ars_landed: float
    jpy_per_usd: float
    ars_per_usd: float
    ars_per_jpy: float
    shipping_mode: str

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)


def calculate_landed_cost(
    *,
    price_original: float,
    currency: str,
    region: str,
    box_tier: str,
    fx: dict[str, Any],
    landed_cfg: dict[str, Any],
    store_adapter: str = "",
    supports_free_shipping: bool = False,
) -> LandedBreakdown:
    """Calcula ARS base y ARS puesto en Argentina según región, caja, proxy, envío internacional y aduana AR."""
    jpy_per_usd, raw_ars_per_usd, raw_ars_per_jpy = get_effective_fx(fx, landed_cfg)
    cur = currency.upper()
    reg = region.upper()
    shipping_mode = str(landed_cfg.get("shipping_mode") or "consolidated")

    # Compra local en Argentina: sin recargo de pago internacional, proxy ni aduana
    if reg == "AR":
        price_ars_base = round(price_original, 2) if cur == "ARS" else round(price_original * raw_ars_per_usd, 2)
        return LandedBreakdown(
            price_original=price_original,
            currency=cur,
            region=reg,
            price_ars_base=price_ars_base,
            proxy_fee_ars=0.0,
            jp_domestic_ars=0.0,
            intl_shipping_usd=0.0,
            intl_shipping_ars=0.0,
            customs_tax_ars=0.0,
            customs_handling_ars=0.0,
            price_ars_landed=price_ars_base,
            jpy_per_usd=round(jpy_per_usd, 4),
            ars_per_usd=round(raw_ars_per_usd, 2),
            ars_per_jpy=round(raw_ars_per_jpy, 4),
            shipping_mode="local",
        )

    # Para pagos internacionales, aplicar spread/recargo de pago/tarjeta si está configurado
    spread_pct = float(landed_cfg.get("payment_spread_pct") or 0.0)
    ars_per_usd = raw_ars_per_usd * (1.0 + spread_pct / 100.0)
    ars_per_jpy = ars_per_usd / jpy_per_usd

    if cur == "ARS":
        price_ars_base = round(price_original, 2)
        base_usd = price_original / ars_per_usd
    elif cur == "USD":
        base_usd = price_original
        price_ars_base = round(price_original * ars_per_usd, 2)
    else:  # JPY
        base_usd = price_original / jpy_per_usd
        price_ars_base = round(price_original * ars_per_jpy, 2)

    # Importación desde Japón / Internacional
    is_direct_store = store_adapter in DIRECT_SHIP_ADAPTERS
    proxy_fee_jpy = 0.0 if is_direct_store else float(landed_cfg.get("proxy_fee_jpy") or 0.0)
    jp_dom_jpy = 0.0 if is_direct_store else float(landed_cfg.get("jp_domestic_shipping_jpy") or 0.0)

    proxy_fee_ars = round(proxy_fee_jpy * ars_per_jpy, 2)
    jp_domestic_ars = round(jp_dom_jpy * ars_per_jpy, 2)

    tier_map_key = (
        "intl_shipping_usd_individual"
        if shipping_mode == "individual"
        else "intl_shipping_usd_consolidated"
    )
    tier_map = landed_cfg.get(tier_map_key) or {}
    intl_shipping_usd = 0.0 if supports_free_shipping else float(tier_map.get(box_tier, 28.0))
    intl_shipping_ars = round(intl_shipping_usd * ars_per_usd, 2)

    cif_usd = base_usd + ((proxy_fee_jpy + jp_dom_jpy) / jpy_per_usd) + intl_shipping_usd
    regime = str(landed_cfg.get("customs_regime") or "puerta_a_puerta").lower()
    if regime == "courier_privado":
        # Pequeños Envíos ARCA: 21% IVA sobre CIF (hasta USD 400)
        tax_pct = 21.0
        exempt_usd = 0.0
    elif regime == "puerta_a_puerta":
        # Correo Argentino Puerta a Puerta: 50% sobre excedente de franquicia USD 50
        tax_pct = 50.0
        exempt_usd = 50.0
    else:
        tax_pct = float(landed_cfg.get("customs_tax_pct") or 0.0)
        exempt_usd = float(landed_cfg.get("customs_exempt_usd") or 50.0)

    taxable_usd = max(0.0, cif_usd - exempt_usd)
    customs_tax_ars = round(taxable_usd * (tax_pct / 100.0) * ars_per_usd, 2)
    customs_handling_ars = round(float(landed_cfg.get("customs_handling_ars") or 0.0), 2)

    total_landed = round(
        price_ars_base
        + proxy_fee_ars
        + jp_domestic_ars
        + intl_shipping_ars
        + customs_tax_ars
        + customs_handling_ars,
        2,
    )

    return LandedBreakdown(
        price_original=price_original,
        currency=cur,
        region=reg,
        price_ars_base=price_ars_base,
        proxy_fee_ars=proxy_fee_ars,
        jp_domestic_ars=jp_domestic_ars,
        intl_shipping_usd=round(intl_shipping_usd, 2),
        intl_shipping_ars=intl_shipping_ars,
        customs_tax_ars=customs_tax_ars,
        customs_handling_ars=customs_handling_ars,
        price_ars_landed=total_landed,
        jpy_per_usd=round(jpy_per_usd, 4),
        ars_per_usd=round(ars_per_usd, 2),
        ars_per_jpy=round(ars_per_jpy, 4),
        shipping_mode=shipping_mode,
    )
