"""Calculadora de costo base y costo real puesto en Argentina (Landed Cost)."""

from __future__ import annotations

from dataclasses import asdict, dataclass
import math
from typing import Any

from pricehunter.services.fx import get_effective_fx

DIRECT_SHIP_ADAPTERS = {"hlj", "mandarake", "amazon_jp", "surugaya_en", "shopify", "amiami", "plaza_japan"}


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
    handling_jp_ars: float = 0.0
    safety_buffer_ars: float = 0.0
    local_shipping_ars: float = 0.0
    customs_ars_per_usd: float = 0.0
    effective_exempt_usd: float = 0.0
    kits_per_parcel: int = 1
    annual_quota_exhausted: bool = False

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
    """Calcula ARS base y ARS puesto en Argentina según región, caja, proxy, envío internacional, aduana AR y colchón."""
    jpy_per_usd, raw_ars_per_usd, raw_ars_per_jpy = get_effective_fx(fx, landed_cfg)
    cur = currency.upper()
    reg = region.upper()
    shipping_mode = str(landed_cfg.get("shipping_mode") or "consolidated")

    # Compra local en Argentina: sin recargo internacional ni aduana (opcionalmente suma envío local si no tiene envío gratis)
    if reg == "AR":
        price_ars_base = round(price_original, 2) if cur == "ARS" else round(price_original * raw_ars_per_usd, 2)
        ar_ship = 0.0 if supports_free_shipping else max(0.0, round(float(landed_cfg.get("ar_local_shipping_ars") or 0.0), 2))
        total_ar = round(price_ars_base + ar_ship, 2)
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
            price_ars_landed=total_ar,
            jpy_per_usd=round(jpy_per_usd, 4),
            ars_per_usd=round(raw_ars_per_usd, 2),
            ars_per_jpy=round(raw_ars_per_jpy, 4),
            shipping_mode="local",
            local_shipping_ars=ar_ship,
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

    # Handling real de Mandarake para compras menores a ¥5.000
    mandarake_fee_cfg = max(0.0, float(landed_cfg.get("mandarake_small_order_fee_jpy") or 0.0))
    handling_jp_jpy = (
        mandarake_fee_cfg
        if (store_adapter == "mandarake" and cur == "JPY" and 0 < price_original < 5000.0)
        else 0.0
    )

    proxy_fee_ars = round(proxy_fee_jpy * ars_per_jpy, 2)
    jp_domestic_ars = round(jp_dom_jpy * ars_per_jpy, 2)
    handling_jp_ars = round(handling_jp_jpy * ars_per_jpy, 2)

    tier_map_key = (
        "intl_shipping_usd_individual"
        if shipping_mode == "individual"
        else "intl_shipping_usd_consolidated"
    )
    tier_map = landed_cfg.get(tier_map_key) or {}
    intl_shipping_usd = 0.0 if supports_free_shipping else float(tier_map.get(box_tier, 28.0))
    intl_shipping_ars = round(intl_shipping_usd * ars_per_usd, 2)

    # Prorrateo realista de franquicia y tasa fija entre las cajas del paquete consolidado
    kits_per_parcel = (
        max(1, min(int(landed_cfg.get("consolidated_kits_per_parcel") or 1), 10))
        if shipping_mode == "consolidated"
        else 1
    )
    quota_exhausted = bool(landed_cfg.get("annual_quota_exhausted", False))

    cif_usd = base_usd + ((proxy_fee_jpy + jp_dom_jpy + handling_jp_jpy) / jpy_per_usd) + intl_shipping_usd
    regime = str(landed_cfg.get("customs_regime") or "puerta_a_puerta").lower()
    if regime == "courier_privado":
        # Pequeños Envíos ARCA: 21% IVA dentro del cupo anual (5 envíos); fuera de cupo/régimen general ~50%
        tax_pct = 50.0 if quota_exhausted else 21.0
        effective_exempt_usd = 0.0
    elif regime == "puerta_a_puerta":
        # Correo Argentino Puerta a Puerta: 50% sobre excedente de USD 50 (0 si la franquicia anual está agotada)
        tax_pct = 50.0
        effective_exempt_usd = 0.0 if quota_exhausted else round(50.0 / kits_per_parcel, 2)
    else:
        tax_pct = float(landed_cfg.get("customs_tax_pct") or 0.0)
        raw_exempt = 0.0 if quota_exhausted else float(landed_cfg.get("customs_exempt_usd") or 0.0)
        effective_exempt_usd = round(raw_exempt / kits_per_parcel, 2)

    # ARCA / Correo AR / UPS liquidan tributos aduaneros al Dólar Oficial BNA
    use_official_customs = bool(landed_cfg.get("use_official_fx_for_customs", True))
    if use_official_customs and not bool(landed_cfg.get("manual_fx_override")):
        customs_ars_per_usd = float(fx.get("ars_per_usd_official") or raw_ars_per_usd)
    else:
        customs_ars_per_usd = ars_per_usd

    taxable_usd = max(0.0, cif_usd - effective_exempt_usd)
    customs_tax_ars = round(taxable_usd * (tax_pct / 100.0) * customs_ars_per_usd, 2)
    customs_handling_ars = round(float(landed_cfg.get("customs_handling_ars") or 0.0) / kits_per_parcel, 2)

    subtotal_landed = (
        price_ars_base
        + proxy_fee_ars
        + jp_domestic_ars
        + handling_jp_ars
        + intl_shipping_ars
        + customs_tax_ars
        + customs_handling_ars
    )

    # Colchón conservador explícito + redondeo hacia arriba (evita quedarse corto)
    buffer_pct = max(0.0, float(landed_cfg.get("safety_buffer_pct") or 0.0))
    with_buffer = subtotal_landed * (1.0 + buffer_pct / 100.0)
    round_step = max(0, int(landed_cfg.get("round_up_ars_step") or 0))
    if round_step > 0 and with_buffer > 0:
        total_landed = float(math.ceil(with_buffer / round_step) * round_step)
    else:
        total_landed = round(with_buffer, 2)
    safety_buffer_ars = round(max(0.0, total_landed - subtotal_landed), 2)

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
        handling_jp_ars=handling_jp_ars,
        safety_buffer_ars=safety_buffer_ars,
        local_shipping_ars=0.0,
        customs_ars_per_usd=round(customs_ars_per_usd, 2),
        effective_exempt_usd=effective_exempt_usd,
        kits_per_parcel=kits_per_parcel,
        annual_quota_exhausted=quota_exhausted,
    )
