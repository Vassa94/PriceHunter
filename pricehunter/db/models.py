"""Modelos Pydantic compartidos entre API, conectores, IA y notificaciones."""

from __future__ import annotations

from typing import Any, Literal, Optional
from pydantic import BaseModel, Field


GradeType = Literal["HG", "RG", "MG", "PG", "FM", "SD", "30MM", "OTHER"]
BoxTierType = Literal["small", "medium", "large", "xl"]
RegionType = Literal["JP", "AR"]
CurrencyType = Literal["JPY", "ARS", "USD"]
SellerType = Literal["official_shop", "retail_store", "private_reseller", "unknown"]
ConditionType = Literal[
    "new_unbuilt",
    "opened_unbuilt",
    "built",
    "junk_parts",
    "accessory_only",
    "unknown",
]
AlertType = Literal[
    "local_all_time_low",
    "local_beats_import",
    "local_arbitrage",
    "all_time_low",
    "msrp_drop",
    "jp_arbitrage",
    "deal_vs_ar",
]


class KitIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=160)
    grade: GradeType = "RG"
    scale: str = "1/144"
    mold_year: Optional[int] = None
    msrp_jpy: int = Field(default=3000, ge=0)
    box_tier: BoxTierType = "medium"
    queries_jp: list[str] = Field(default_factory=list)
    queries_en: list[str] = Field(default_factory=list)
    queries_ar: list[str] = Field(default_factory=list)
    required_keywords: list[str] = Field(default_factory=list)
    excluded_keywords: list[str] = Field(default_factory=list)
    jan_code: str = Field(default="", max_length=20)
    target_ars_local: Optional[float] = None
    notes: str = ""
    enabled: bool = True
    initial_listings: list[dict[str, Any]] = Field(default_factory=list)


class StoreIn(BaseModel):
    slug: str = Field(..., min_length=2, max_length=64)
    name: str = Field(..., min_length=2, max_length=120)
    region: RegionType = "AR"
    currency: CurrencyType = "ARS"
    adapter: str = "tiendanube"
    base_url: str
    search_url_template: str = ""
    trust_level: Literal["official", "marketplace", "specialized"] = "specialized"
    supports_free_shipping: bool = False
    official_sellers_only: bool = False
    config_json: dict[str, Any] = Field(default_factory=dict)
    enabled: bool = True


class StorePatch(BaseModel):
    name: Optional[str] = None
    enabled: Optional[bool] = None
    official_sellers_only: Optional[bool] = None
    supports_free_shipping: Optional[bool] = None
    base_url: Optional[str] = None
    search_url_template: Optional[str] = None
    config_json: Optional[dict[str, Any]] = None


class ChannelIn(BaseModel):
    name: str = Field(..., min_length=2, max_length=80)
    channel_type: Literal["discord", "telegram", "ntfy", "webhook", "email"]
    enabled: bool = True
    min_severity: Literal["info", "deal", "hot"] = "deal"
    config_json: dict[str, Any] = Field(default_factory=dict)


class ChannelPatch(BaseModel):
    name: Optional[str] = Field(default=None, min_length=2, max_length=80)
    enabled: Optional[bool] = None
    min_severity: Optional[Literal["info", "deal", "hot"]] = None
    config_json: Optional[dict[str, Any]] = None


class RawListing(BaseModel):
    """Resultado crudo devuelto por un conector de tienda."""

    external_id: str
    title: str
    url: str
    price_original: float
    currency: CurrencyType
    seller_name: str = ""
    seller_type: SellerType = "unknown"
    condition_hint: ConditionType = "unknown"
    in_stock: bool = True
    image_url: str = ""
    proxy_url: str = ""
    raw_meta: dict[str, Any] = Field(default_factory=dict)


class QueryPlan(BaseModel):
    """Plan de búsqueda optimizado por plataforma (JP nativo, EN internacional y AR)."""

    official_name: str = Field(default="", description="Nombre oficial completo Bandai Hobby con grado, escala y capitalización correcta (ej: 'RG 1/144 RX-78-2 Gundam Ver. 2.0', 'HG 1/144 Gundam Aerial').")
    mold_year: Optional[int] = Field(default=None, description="Año de lanzamiento del molde oficial Bandai (ej: 2024).")
    selection_reason: str = Field(default="", description="Motivo breve en español de por qué se eligió esta versión/molde (ej: 'Molde moderno 2024 más recomendado por la comunidad').")
    query_jp: str = Field(description="Mejor búsqueda corta en japonés oficial Bandai para Suruga-ya/Mercari/JDirect (ej: 'RG 1/144 Hi-νガンダム').")
    query_en: str = Field(description="Mejor búsqueda corta en inglés para HLJ/Mandarake/Amazon JP (ej: 'RG 1/144 Hi-Nu Gundam').")
    query_ar: str = Field(description="Mejor búsqueda corta para tiendas de Argentina y Mercado Libre (ej: 'RG Hi-Nu Gundam').")
    grade: GradeType = Field(default="RG", description="Grado Bandai: HG, RG, MG, PG, FM, SD, 30MM u OTHER.")
    scale: str = Field(default="1/144", description="Escala: 1/144, 1/100, 1/60 o N/A.")
    box_tier: BoxTierType = Field(default="medium", description="Tamaño estimado de caja: small (HG 1/144 estándar, EG, SD), medium (RG estándar, HG grande), large (RG Sazabi/Nu/Hi-Nu, MG estándar) o xl (PG, MG Ver.Ka grande).")
    jan_code: str = Field(default="", description="Código de barras JAN de 13 dígitos de Bandai SOLO si lo conocés con 100% de certeza (ej. '4573102653222'); si no estás seguro dejá vacío.")
    required_keywords: list[str] = Field(default_factory=list, description="2-3 términos clave obligatorios en minúscula.")
    excluded_keywords: list[str] = Field(default_factory=list, description="Términos a excluir: otras escalas/grados, decals, metal parts, variantes especiales.")


class ListingEvaluation(BaseModel):
    """Resultado de clasificación IA / heurística de un listado."""

    is_match: bool = Field(description="True si corresponde exactamente al model kit buscado y su variante.")
    is_authentic_bandai: bool = Field(description="True si es un kit original de Bandai (no bootleg Daban/JMS/etc.).")
    condition: ConditionType = Field(description="Condición del kit: new_unbuilt, opened_unbuilt, built, junk_parts, accessory_only o unknown.")
    seller_type: SellerType = Field(description="Tipo de vendedor: official_shop, retail_store, private_reseller o unknown.")
    confidence: float = Field(ge=0.0, le=1.0, description="Confianza de la clasificación entre 0 y 1.")
    reason: str = Field(description="Explicación breve en español de la decisión.")
