"""Clasificador genérico + optimizador de búsquedas por plataforma con Google AI Studio (ahorro máximo de tokens)."""

from __future__ import annotations

import asyncio
import base64
import hashlib
import json
import logging
import re
from datetime import date
from typing import Any

import httpx
from pydantic import BaseModel, Field

from pricehunter.connectors.base import detect_condition_hint, detect_jp_seller_type
from pricehunter.db.database import Database, utcnow_iso
from pricehunter.db.models import ListingEvaluation, QueryPlan, RawListing

logger = logging.getLogger(__name__)

MODEL_FALLBACK_CHAIN = (
    "gemini-3.5-flash-lite",
    "gemini-3.1-flash-lite",
    "gemini-3.5-flash",
    "gemini-4-hydrogen",
)

BOOTLEG_MARKERS = (
    "daban",
    "jms",
    "gaogao",
    "gao gao",
    "super nova",
    "supernova",
    "mjh",
    "dragon momoko",
    "ko ",
    "bootleg",
    "réplica",
    "replica",
    "alternativo",
    "no original",
    "sin marca",
    "china ver",
)

ACCESSORY_MARKERS = (
    "decal",
    "calcomanía",
    "水転写",
    "metal parts",
    "metal frame",
    "エッチング",
    "led unit",
    "action base",
    "base de acción",
    "manual solamente",
    "solo caja",
    "箱のみ",
    "説明書のみ",
    "display case",
    "vitrina",
)

BUILT_OR_JUNK_MARKERS = (
    "ジャンク",
    "junk",
    "組立済",
    "組み立て済",
    "完成品",
    "塗装済",
    "パーツのみ",
    "部品取り",
    "armado",
    "ensamblado",
    "incompleto",
    "para repuestos",
    "sin piezas",
)

GENERIC_GRADE_SYNONYMS: dict[str, tuple[str, ...]] = {
    "rg": ("rg", "リアルグレード", "real grade"),
    "hg": ("hg", "hguc", "hgce", "hgac", "hgbf", "hgtwfm", "ハイグレード", "high grade"),
    "mg": ("mg", "mgex", "mgsd", "マスターグレード", "master grade"),
    "pg": ("pg", "パーフェクトグレード", "perfect grade"),
    "fm": ("fm", "full mechanics", "フルメカニクス"),
    "sd": ("sd", "bb戦士", "sdcs", "mgsd"),
    "eg": ("eg", "entry grade", "エントリーグレード"),
}

# Marcadores de serie/edición/línea distinta: si están en el título pero NO en el nombre del kit buscado, son otro producto
DISTINCT_VARIANT_MARKERS: tuple[str, ...] = (
    "gq",
    "gquuuuuux",
    "the origin",
    "beyond global",
    "revival",
    "ver ka",
    "ver.ka",
    "ver 2 0",
    "ver.2.0",
    "2.0",
    "3.0",
    "rebuild",
    "lupus",
    "rex",
    "mgsd",
    "mgex",
    "sd ex",
    "ex-standard",
    "ex standard",
    "sdw",
    "first grade",
    "entry grade",
    "eco pla",
    "ecopla",
    "titanium",
    "special coating",
    "clear color",
    "mechanical core",
    "fukuoka",
    "04ff",
    "side-f",
    "gundam universe",
    "robot spirits",
    "robot damashii",
    "robot魂",
    "metal build",
    "hcm pro",
    "chogokin",
    "超合金",
    "g frame",
    "converge",
    "effect set",
    "fin funnel effect",
    "expansion set",
    "expansion parts",
    "option parts",
    "solid clear",
    "mechanical clear",
    "cross contrast",
    "ichiban kuji",
    "ichibankuji",
    "改造パーツ",
    "3dプリント",
    "ガレージキット",
    "レジンキット",
)

# Detector de packs múltiples / bundles / lotes (ej. "(x2)", "2個セット", "Set of 2", "Pack x2")
# Evita falsos positivos con códigos de modelos como "Crossbone X2", "RX-78-2" o "Ver. 2.0".
MULTIPACK_RE = re.compile(
    r"(?:\(\s*[x×]\s*[2-9]\s*\))"
    r"|(?:[2-9]\s*(?:個|体|箱|点|機|つ)セット)"
    r"|(?:\b(?:set|pack|lot|bundle|combo)\s*(?:of|de|x|×)?\s*[2-9]\b)"
    r"|(?:\b[2-9]\s*(?:-|\s)?(?:pack|packs|unidades|cajas|kits)\b)"
    r"|(?:\blote\s*(?:de\s*)?[2-9]\b)",
    re.I,
)


def detect_multipack(title: str) -> str | None:
    """Devuelve el texto del marcador de pack múltiple si el título vende 2+ unidades juntas."""
    m = MULTIPACK_RE.search(title or "")
    return m.group(0).strip() if m else None


class CompactVerdict(BaseModel):
    i: int = Field(description="Índice del listado.")
    m: bool = Field(description="True si coincide exactamente con el kit (marca/línea, grado, escala y variante).")
    b: bool = Field(description="True si es producto oficial auténtico de su fabricante real (Bandai, Sentinel, Good Smile, Kotobukiya, etc.; False solo si es bootleg/copia).")
    c: str = Field(description="Condición: new_unbuilt|opened_unbuilt|built|junk_parts|accessory_only|unknown.")
    s: str = Field(description="Vendedor: official_shop|retail_store|private_reseller|unknown.")
    r: str = Field(description="Motivo corto (<=60 chars).")
    img: bool = Field(default=False, description="True solo si el título omite grado/escala pero coincide el modelo y conviene mirar la foto de la caja.")
    k: str = Field(default="", description="Nombre oficial real del model kit detectado en esta publicación (ej. 'RG 1/144 Tallgeese EW'), incluso si m=false. Vacío si es accesorio/decal/armado/no identificable.")
    g: str = Field(default="", description="Grado/línea real identificada (HG|RG|MG|PG|SD|FM|EG|30MM|OTHER) o vacío.")


class CompactBatchResponse(BaseModel):
    v: list[CompactVerdict]


class BoxVisionVerdict(BaseModel):
    m: bool = Field(description="True si la caja/foto confirma el kit exacto (marca/línea, grado, escala y variante).")
    b: bool = Field(description="True si el logo de la caja corresponde al fabricante oficial real (Bandai, Sentinel, Good Smile, Kotobukiya, etc., no bootleg).")
    c: str = Field(description="Condición: new_unbuilt|opened_unbuilt|built|junk_parts|accessory_only|unknown.")
    r: str = Field(description="Qué dice la caja (ej: 'Caja RG 1/144 Gundam Epyon Bandai' o 'PLAIOBOT Gurren Lagann Sentinel', <=70 chars).")
    k: str = Field(default="", description="Nombre oficial real del model kit visible en la caja (ej. 'RG 1/144 Tallgeese EW'), aunque m=false.")
    g: str = Field(default="", description="Grado/línea real visible en la caja (HG|RG|MG|PG|SD|FM|EG|30MM|OTHER) o vacío.")


class MarketTranslationItem(BaseModel):
    i: int = Field(description="Índice del título enviado.")
    n: str = Field(default="", description="Nombre estándar del model kit en español/internacional SIN caracteres japoneses (ej. 'HG 1/144 Geara Doga (Rezin Schnyder Custom)'). Vacío si ok=false.")
    g: str = Field(default="OTHER", description="Grado: HG|RG|MG|PG|EG|SD|FM|MGEX|MGSD|30MM|OTHER.")
    ok: bool = Field(default=True, description="True si es model kit individual oficial sin armar. False si es bootleg/compatible, pack de 2+ kits, arma/LED/decal/accesorio o figura armada.")


class MarketTranslationBatchResponse(BaseModel):
    items: list[MarketTranslationItem] = Field(default_factory=list)


def compute_listing_hash(kit_id: int, store_slug: str, listing: RawListing) -> str:
    raw = f"{kit_id}|{store_slug}|{listing.external_id}|{listing.title.strip().lower()}|{listing.seller_name.strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def compute_identity_key(store_slug: str, listing: RawListing) -> str:
    """Clave global independiente del kit buscado: identifica una publicación específica para reutilizarla en futuras búsquedas."""
    raw = f"{store_slug}|{listing.external_id}|{listing.title.strip().lower()}|{(listing.seller_name or '').strip().lower()}"
    return hashlib.sha1(raw.encode("utf-8")).hexdigest()


def _normalize_tokens(text: str) -> str:
    pre = str(text or "").replace("ν", " nu ").replace("Ν", " nu ")
    return re.sub(r"[\s\-_/・.:()（）\[\]【】]+", " ", pre.lower()).strip()


_PHONETIC_ALIASES: dict[str, tuple[str, ...]] = {
    "shi-ve": ("shi-ve", "shi-ve.a", "shiva", "シヴァ"),
    "shi-ve.a": ("shi-ve", "shi-ve.a", "shiva", "シヴァ"),
    "rud-ro": ("rud-ro", "rud-ro.a", "rudra", "ludra", "ルドラ"),
    "rud-ro.a": ("rud-ro", "rud-ro.a", "rudra", "ludra", "ルドラ"),
    "cal-re": ("cal-re", "cal-re.a", "calrea", "karura", "カルラ"),
    "cal-re.a": ("cal-re", "cal-re.a", "calrea", "karura", "カルラ"),
    "darilbalde": ("darilbalde", "daryl balde", "darylbalde", "ダリルバルデ"),
    "beguir-pente": ("beguir-pente", "beguir pente", "ベギルペンデ"),
    "beguir-beu": ("beguir-beu", "beguir beu", "ベギルベウ"),
}


def _expand_term_aliases(term: str, jp_tokens: list[str]) -> tuple[str, ...]:
    t = term.strip().lower()
    extras = list(_PHONETIC_ALIASES.get(t, (t,)))
    for sub_k, sub_vals in _PHONETIC_ALIASES.items():
        if sub_k in t and sub_k != t:
            extras.extend(sub_vals)
    if jp_tokens:
        extras.extend(jp_tokens)
    seen: list[str] = []
    for e in extras:
        if e and e not in seen:
            seen.append(e)
    return tuple(seen)


def _extract_kit_terms(kit: dict[str, Any]) -> list[tuple[str, ...]]:
    required = (
        json.loads(kit.get("required_keywords") or "[]")
        if isinstance(kit.get("required_keywords"), str)
        else (kit.get("required_keywords") or [])
    )
    queries_jp = (
        json.loads(kit.get("queries_jp") or "[]")
        if isinstance(kit.get("queries_jp"), str)
        else (kit.get("queries_jp") or [])
    )
    jp_joined = " ".join(str(q).lower() for q in queries_jp)
    jp_tokens = [t for t in _normalize_tokens(jp_joined).split() if any(ord(ch) > 127 for ch in t)]

    groups: list[tuple[str, ...]] = []
    if required:
        for req in required:
            r_low = str(req).strip().lower()
            if not r_low:
                continue
            if r_low in GENERIC_GRADE_SYNONYMS:
                groups.append(GENERIC_GRADE_SYNONYMS[r_low])
            else:
                groups.append(_expand_term_aliases(r_low, jp_tokens))
        return groups

    stop = {"1", "144", "100", "60", "ver", "version", "estándar", "estandar", "gundam", "bandai", "kit", "model"}
    name_tokens = [t for t in _normalize_tokens(str(kit.get("name") or "")).split() if len(t) >= 2 and t not in stop]
    for tok in name_tokens[:3]:
        if tok in GENERIC_GRADE_SYNONYMS:
            groups.append(GENERIC_GRADE_SYNONYMS[tok])
        else:
            groups.append(_expand_term_aliases(tok, jp_tokens))
    return groups


def heuristic_query_plan(name: str) -> QueryPlan:
    """Plan de búsqueda local sin gastar tokens si no hay IA o está temporalmente caída."""
    clean = " ".join((name or "").strip().split())
    low = clean.lower()
    grade = "OTHER"
    scale = "1/144"
    box_tier = "medium"
    excluded = ["decal", "水転写", "metal parts", "エッチング"]

    if re.search(r"\bpg\b|perfect grade", low):
        grade, scale, box_tier = "PG", "1/60", "xl"
        excluded += ["hg", "rg", "mg"]
    elif re.search(r"\bmg\b|master grade|mgex", low):
        grade, scale, box_tier = "MG", "1/100", "large"
        excluded += ["hg", "rg", "1/144"]
    elif re.search(r"\brg\b|real grade", low):
        grade, scale, box_tier = "RG", "1/144", "medium"
        excluded += ["mg", "1/100"]
    elif re.search(r"\bhg\w*\b|high grade", low):
        grade, scale, box_tier = "HG", "1/144", "small"
        excluded += ["mg", "1/100"]
    elif re.search(r"\bfm\b|full mechanics", low):
        grade, scale, box_tier = "FM", "1/100", "large"
    elif re.search(r"\bsd\b|mgsd", low):
        grade, scale, box_tier = "SD", "N/A", "small"
    elif "30mm" in low or "30ms" in low:
        grade, scale, box_tier = "30MM", "1/144", "small"

    stop = {"1", "144", "100", "60", "ver", "bandai", "model", "kit", "gundam"}
    req = [t for t in _normalize_tokens(clean).split() if len(t) >= 2 and t not in stop][:3]
    short_ar = re.sub(r"\b1/\d+\b", "", clean).strip()
    short_ar = " ".join(short_ar.split())

    # Formatear nombre oficial aproximado con grado + escala + Title Case
    rest = re.sub(r"^(?:hg\w*|rg|mg\w*|pg|fm|sd\w*|30mm|30ms)\s*(?:1/\d+\s*)?", "", clean, flags=re.I).strip()
    rest_title = " ".join(w.upper() if len(w) <= 3 and w.isalpha() and w.lower() in ("ew", "uc", "ff", "rx", "ms") else w.capitalize() for w in rest.split())
    prefix = f"{grade} {scale}" if grade != "OTHER" and scale != "N/A" else (grade if grade != "OTHER" else "")
    official = f"{prefix} {rest_title}".strip() if rest_title else clean

    return QueryPlan(
        official_name=official,
        mold_year=None,
        query_jp=official,
        query_en=official,
        query_ar=short_ar or official,
        grade=grade,  # type: ignore[arg-type]
        scale=scale,
        box_tier=box_tier,  # type: ignore[arg-type]
        required_keywords=req,
        excluded_keywords=excluded,
    )


def heuristic_evaluate(kit: dict[str, Any], listing: RawListing, store_region: str) -> ListingEvaluation:
    """Clasificación determinística rápida (genérica para cualquier kit, 0 tokens)."""
    title_low = listing.title.lower()
    title_norm = _normalize_tokens(listing.title)
    seller_low = listing.seller_name.lower()

    is_authentic = not any(m in title_low or m in seller_low for m in BOOTLEG_MARKERS)

    condition = listing.condition_hint
    if any(m in title_low for m in ACCESSORY_MARKERS):
        condition = "accessory_only"
    elif any(m in title_low for m in BUILT_OR_JUNK_MARKERS):
        condition = "junk_parts" if any(w in title_low for w in ("ジャンク", "junk", "repuesto", "パーツ", "incompleto")) else "built"
    elif condition == "unknown":
        condition = detect_condition_hint(listing.title)
        if condition == "unknown" and listing.seller_type == "official_shop":
            condition = "new_unbuilt"

    seller_type = listing.seller_type
    if seller_type == "unknown" and store_region == "JP":
        seller_type = detect_jp_seller_type(f"{listing.seller_name} {listing.title}")

    excluded = (
        json.loads(kit.get("excluded_keywords") or "[]")
        if isinstance(kit.get("excluded_keywords"), str)
        else (kit.get("excluded_keywords") or [])
    )
    for ex in excluded:
        ex_low = str(ex).strip().lower()
        if ex_low and (ex_low in title_low or ex_low in title_norm):
            return ListingEvaluation(
                is_match=False,
                is_authentic_bandai=is_authentic,
                condition=condition,
                seller_type=seller_type,
                confidence=0.92,
                reason=f"Excluido: '{ex}'",
            )

    # 4b. Detector de packs múltiples / bundles (ej. "(x2)" en Amazon JP o "2個セット") para no distorsionar precio unitario ni flete
    mp_match = detect_multipack(listing.title)
    if mp_match and not detect_multipack(str(kit.get("name") or "")):
        return ListingEvaluation(
            is_match=False,
            is_authentic_bandai=is_authentic,
            condition=condition,
            seller_type=seller_type,
            confidence=0.95,
            reason=f"Pack múltiple / lote ({mp_match}) — no es unidad individual",
        )

    # 4c. Detector genérico de serie/edición distinta (ej. 'GQ' de GQuuuuuuX vs HGUC Revive, 'The Origin', 'MGSD', 'Ver.Ka', etc.)
    kit_name_norm = f" {_normalize_tokens(str(kit.get('name') or ''))} "
    title_padded = f" {title_norm} "
    for marker in DISTINCT_VARIANT_MARKERS:
        m_norm = _normalize_tokens(marker)
        if not m_norm:
            continue
        in_title = f" {m_norm} " in title_padded
        in_kit = f" {m_norm} " in kit_name_norm
        if in_title and not in_kit:
            return ListingEvaluation(
                is_match=False,
                is_authentic_bandai=is_authentic,
                condition=condition,
                seller_type=seller_type,
                confidence=0.93,
                reason=f"Variante/edición distinta detectada: '{marker}'",
            )

    term_groups = _extract_kit_terms(kit)
    missing: list[str] = []
    missing_only_grade = True
    for group in term_groups:
        if not any(term in title_low or term in title_norm for term in group):
            missing.append(group[0])
            if group[0] not in GENERIC_GRADE_SYNONYMS:
                missing_only_grade = False

    if missing:
        # Si solo falta el grado (ej. título de catálogo ML sin 'RG'/'HG' pero con el Mobile Suit),
        # dejar confianza 0.84 para que Gemini + Visión de caja lo desempaten.
        # Si falta el nombre del Mobile Suit mismo (ej. Guntank/Zagan al buscar Heavyarms), rechazar en 0 tokens.
        return ListingEvaluation(
            is_match=False,
            is_authentic_bandai=is_authentic,
            condition=condition,
            seller_type=seller_type,
            confidence=0.84 if missing_only_grade else 0.90,
            reason=f"Faltan términos: {', '.join(missing)}",
        )

    if condition in ("built", "junk_parts", "accessory_only"):
        return ListingEvaluation(
            is_match=False,
            is_authentic_bandai=is_authentic,
            condition=condition,
            seller_type=seller_type,
            confidence=0.92,
            reason=f"Condición no válida: {condition}",
        )

    if not is_authentic:
        return ListingEvaluation(
            is_match=False,
            is_authentic_bandai=False,
            condition=condition,
            seller_type=seller_type,
            confidence=0.92,
            reason="Posible bootleg/alternativo",
        )

    return ListingEvaluation(
        is_match=True,
        is_authentic_bandai=True,
        condition=condition if condition != "unknown" else "new_unbuilt",
        seller_type=seller_type,
        confidence=0.86 if seller_type == "official_shop" else 0.75,
        reason="Coincidencia válida (reglas locales)",
    )


class AIClassifier:
    """Motor Gemini con caché persistente, generación de queries por plataforma y lotes compactos multi-tienda."""

    def __init__(self, db: Database, env_api_key: str = "") -> None:
        self.db = db
        self.env_api_key = env_api_key
        self.calls_made_in_run = 0
        self.tokens_used_in_run = 0
        self.circuit_open = False
        self.active_model_used = ""
        self.last_status_note = ""

    def _get_ai_config(self) -> dict[str, Any]:
        cfg = self.db.get_setting("ai")
        if not cfg.get("api_key") and self.env_api_key:
            cfg["api_key"] = self.env_api_key
        return cfg

    def _build_client(self, api_key: str, timeout_ms: int = 15_000):
        from google import genai

        try:
            return genai.Client(
                api_key=api_key,
                http_options={"timeout": timeout_ms, "retry_options": {"attempts": 1}},
            )
        except TypeError:
            return genai.Client(api_key=api_key, http_options={"timeout": timeout_ms})

    def _can_call_ai(self, cfg: dict[str, Any]) -> bool:
        if self.circuit_open or not cfg.get("enabled") or not cfg.get("api_key"):
            return False
        today = date.today().isoformat()
        calls_today = int(cfg.get("calls_today") or 0) if cfg.get("calls_today_date") == today else 0
        limit = int(cfg.get("daily_call_limit") or 200)
        return calls_today < limit

    def _record_usage(self, interaction: Any) -> None:
        usage = getattr(interaction, "usage", None)
        tok = int(getattr(usage, "total_tokens", 0) or 0) if usage else 0
        cfg = self.db.get_setting("ai")
        today = date.today().isoformat()
        same_day = cfg.get("calls_today_date") == today
        calls_today = int(cfg.get("calls_today") or 0) if same_day else 0
        tokens_today = int(cfg.get("tokens_today") or 0) if same_day else 0
        self.db.set_setting(
            "ai",
            {
                "calls_today": calls_today + 1,
                "tokens_today": tokens_today + tok,
                "calls_today_date": today,
            },
        )
        self.calls_made_in_run += 1
        self.tokens_used_in_run += tok

    def _invoke_with_fallback(
        self,
        input_payload: str | list[dict[str, Any]],
        schema: dict[str, Any],
        cfg: dict[str, Any],
    ) -> tuple[str | None, str]:
        timeout_ms = 30_000 if isinstance(input_payload, list) else 15_000
        try:
            client = self._build_client(cfg["api_key"], timeout_ms=timeout_ms)
        except ImportError:
            return None, "heuristic"

        primary = str(cfg.get("model") or "gemini-4-hydrogen")
        models = [primary] + [m for m in MODEL_FALLBACK_CHAIN if m != primary]
        last_err = ""

        for model_name in models:
            try:
                interaction = client.interactions.create(
                    model=model_name,
                    input=input_payload,
                    store=False,
                    response_format={
                        "type": "text",
                        "mime_type": "application/json",
                        "schema": schema,
                    },
                )
                self._record_usage(interaction)
                self.active_model_used = model_name
                self.last_status_note = f"OK ({model_name})"
                return interaction.output_text, model_name
            except Exception as exc:
                last_err = str(exc)
                logger.warning("Gemini (%s) falló (%s); intentando fallback...", model_name, last_err[:110])
                if any(code in last_err for code in ("401", "403", "API_KEY_INVALID")):
                    break

        self.circuit_open = True
        self.last_status_note = f"Fallback local ({last_err[:80]})"
        return None, "heuristic_fallback"

    # --- 1. Optimizador de textos de búsqueda por plataforma (cacheado permanentemente) ---
    @staticmethod
    def _sanitize_query_plan(plan: QueryPlan) -> QueryPlan:
        """Evita alucinaciones de código JAN y palabras genéricas tóxicas en excluded_keywords."""
        # Los LLMs inventan códigos de barras JAN-13 con frecuencia; dejar JAN solo para fuentes verificadas/manuales
        plan.jan_code = ""
        forbidden_excl = {
            "gundam",
            "gunpla",
            "bandai",
            "bandai spirits",
            "spirits",
            "model",
            "kit",
            "model kit",
            "plastic",
            "plastic model",
            "mobile suit",
            "seed",
            "seed freedom",
            "witch from mercury",
            "iron-blooded orphans",
            "ibo",
            "wfm",
            "uc",
            str(plan.grade or "").strip().lower(),
        }
        name_tokens = set(_normalize_tokens(plan.official_name or "").split())
        cleaned_excl: list[str] = []
        seen: set[str] = set()
        for kw in plan.excluded_keywords or []:
            k = str(kw or "").strip()
            k_low = k.lower()
            if not k or k_low in seen:
                continue
            if k_low in forbidden_excl:
                continue
            # No excluir palabras que forman parte del propio nombre oficial del kit
            if k_low in name_tokens and len(k_low) >= 3:
                continue
            seen.add(k_low)
            cleaned_excl.append(k)
        plan.excluded_keywords = cleaned_excl
        return plan

    async def optimize_search_queries_async(self, kit_name: str) -> tuple[QueryPlan, str]:
        return await asyncio.to_thread(self.optimize_search_queries, kit_name)

    def optimize_search_queries(self, kit_name: str) -> tuple[QueryPlan, str]:
        """Genera el mejor texto de búsqueda para JP, EN y AR usando 1 sola llamada cacheada en SQLite."""
        key = " ".join((kit_name or "").strip().lower().split())
        if not key:
            return heuristic_query_plan(kit_name), "heuristic"
        cache_key = f"v2:{key}"

        # 0. Si el kit existe en nuestro catálogo maestro Bandai (2.779 kits oficiales), usar su ficha real (0 tokens IA, cero alucinaciones de katakana)
        try:
            from pricehunter.services.catalog_service import CatalogService
            from pricehunter.services.market_index import canonicalize_title

            q_ck, _, q_g, _ = canonicalize_title(kit_name)
            cat_svc = CatalogService(self.db)
            cat_hits = cat_svc.search(kit_name, limit=5)
            exact_cat = next(
                (c for c in cat_hits if c["canonical_key"] == q_ck and (q_g == "OTHER" or c["grade"] == q_g)),
                None,
            )
            if exact_cat is not None and exact_cat.get("name_jp"):
                g_up = exact_cat["grade"]
                other_grades = [x for x in ("hg", "rg", "mg", "pg", "sd", "eg") if x != g_up.lower()]
                if g_up == "RG":
                    other_grades.append("1/100")
                elif g_up == "MG":
                    other_grades.append("1/144")
                other_grades.extend(["decal", "metal parts"])
                req_toks = [t for t in q_ck.split("|")[1:] if len(t) >= 2 and t != "jp"][:3]
                if g_up != "OTHER" and g_up.lower() not in req_toks:
                    req_toks.append(g_up.lower())
                cat_plan = QueryPlan(
                    official_name=exact_cat["name_en"],
                    mold_year=exact_cat.get("mold_year"),
                    selection_reason=f"Catálogo oficial Bandai ({exact_cat.get('mold_year') or 'Bandai'} · #{exact_cat.get('part_no') or exact_cat['source_id']})",
                    query_jp=exact_cat["name_jp"],
                    query_en=exact_cat["name_en"],
                    query_ar=exact_cat["query_ar"],
                    grade=g_up if g_up in ("HG", "RG", "MG", "PG", "FM", "SD", "EG", "30MM") else "OTHER",
                    scale=exact_cat["scale"],
                    box_tier=exact_cat["box_tier"],
                    jan_code=exact_cat.get("jan_code") or "",
                    required_keywords=req_toks[:4],
                    excluded_keywords=other_grades[:8],
                )
                return cat_plan, "catalog_bandai"
        except Exception:
            pass

        with self.db.connect() as conn:
            row = conn.execute("SELECT result_json, model_used FROM ai_query_cache WHERE query_key = ?", (cache_key,)).fetchone()
        if row:
            try:
                cached_plan = self._sanitize_query_plan(QueryPlan.model_validate_json(row["result_json"]))
                if cached_plan.official_name and cached_plan.selection_reason:
                    return cached_plan, f"cache:{row['model_used']}"
            except Exception:
                pass

        cfg = self._get_ai_config()
        if not self._can_call_ai(cfg):
            return heuristic_query_plan(kit_name), "heuristic"

        prompt = (
            f"Consulta del usuario sobre un model kit (plamo / Gunpla / mecha): '{kit_name.strip()}'.\n"
            "REGLAS IMPORTANTES:\n"
            "1. Identificá el FABRICANTE y LÍNEA REAL del model kit: puede ser Bandai (Gunpla HG/RG/MG/PG/FM, 30MM, Figure-rise) "
            "O de otros fabricantes oficiales de model kits como Sentinel (PLAIOBOT), Good Smile Company (MODEROID), Kotobukiya (HMM/Frame Arms/Megami Device), "
            "Tamiya, Hasegawa, Aoshima, Motor Nuclear, etc.\n"
            "2. NUNCA inventes ni alucines una línea ni un nombre ficticio ni fuerces a Bandai si el kit real no es Bandai "
            "(ej: 'Gurren Lagann' sin marca -> 'PLAIOBOT Tengen Toppa Gurren Lagann' de Sentinel o 'MODEROID Gurren Lagann' de Good Smile; nunca inventes nombres inexistentes).\n"
            "3. Si el usuario especifica marca, línea, grado o año (ej. 'PLAIOBOT Gurren Lagann', 'HG Aerial', 'MG Barbatos'), respetalo estrictamente. "
            "Si es genérico sin año, elegí el molde real más reciente y mejor valorado por la comunidad (ej. 'RX-78-2' -> 'RG 1/144 RX-78-2 Gundam Ver. 2.0' 2024; "
            "'HG RX-78-2' -> 'HGUC 1/144 RX-78-2 Gundam Revive' 2015; 'Aerial' -> 'HG 1/144 Gundam Aerial' 2022).\n"
            "4. Si no estás 100% seguro de un nombre de línea específico, mantené el nombre real buscado por el usuario limpio sin inventar prefijos.\n\n"
            "Devolvé el JSON del kit:\n"
            "- official_name: nombre oficial REAL del kit con línea/grado/escala reales (sin inventar).\n"
            "- mold_year: año real de lanzamiento (entero o null si no estás seguro).\n"
            "- selection_reason: frase corta en español explicando por qué se eligió ese kit/fabricante (<=90 chars).\n"
            "- query_jp: búsqueda corta en japonés real del kit para Suruga-ya/Mercari/JDirect.\n"
            "- query_en: búsqueda corta en inglés para HLJ/Amazon JP/Mandarake/Solaris.\n"
            "- query_ar: SOLO 2 o 3 palabras núcleo del nombre SIN escala ('1/144', '1/100') y SIN prefijos raros (ej: 'Gurren Lagann', 'RX-78-2', 'Gundam Epyon', 'Gundam Aerial'), porque Tiendanube/PrestaShop/WooCommerce fallan si una palabra sobra.\n"
            "- grade (HG/RG/MG/PG/FM/SD/30MM o OTHER si no es Gunpla), scale ('1/144', '1/100', '1/60' o 'N/A'), "
            "box_tier ('small' para HG 1/144 estándar como Aerial/Calibarn/Schwarzette/Immortal Justice, 'medium' para RG estándar o HG grandes, 'large' para MG estándar o RG grandes como Sazabi/Nu, 'xl' para PG/MG muy grandes), "
            "jan_code (dejalo siempre vacío ''), "
            "required_keywords (2-3 palabras clave reales del modelo), excluded_keywords (SOLO otras escalas/grados, decals, metal parts y variantes distintas como 'hi-nu'/'hi-ν' cuando se busca 'nu gundam'; NUNCA pongas 'gundam', 'bandai', 'gunpla' ni el nombre de la serie en excluded_keywords)."
        )
        text, model_used = self._invoke_with_fallback(prompt, QueryPlan.model_json_schema(), cfg)
        if text:
            try:
                plan = self._sanitize_query_plan(QueryPlan.model_validate_json(text))
                with self.db.connect() as conn:
                    conn.execute(
                        "INSERT OR REPLACE INTO ai_query_cache (query_key, result_json, model_used, created_at) VALUES (?, ?, ?, ?)",
                        (cache_key, plan.model_dump_json(), model_used, utcnow_iso()),
                    )
                return plan, model_used
            except Exception as exc:
                logger.warning("Error parseando QueryPlan de Gemini: %s", exc)

        return heuristic_query_plan(kit_name), "heuristic_fallback"

    # --- 2. Validación de listados (1 solo lote compacto multi-tienda por kit) ---
    def _get_cached(self, cache_hash: str) -> ListingEvaluation | None:
        with self.db.connect() as conn:
            row = conn.execute("SELECT * FROM ai_cache WHERE cache_hash = ?", (cache_hash,)).fetchone()
        if not row:
            return None
        return ListingEvaluation(
            is_match=bool(row["is_match"]),
            is_authentic_bandai=bool(row["is_authentic_bandai"]),
            condition=row["condition"],
            seller_type=row["seller_type"],
            confidence=float(row["confidence"]),
            reason=row["reason"],
        )

    def _save_cache(self, cache_hash: str, kit_id: int, ev: ListingEvaluation, model_used: str) -> None:
        if kit_id <= 0:
            return
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT OR REPLACE INTO ai_cache (
                    cache_hash, kit_id, is_match, is_authentic_bandai,
                    condition, seller_type, confidence, reason, model_used, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    cache_hash,
                    kit_id,
                    int(ev.is_match),
                    int(ev.is_authentic_bandai),
                    ev.condition,
                    ev.seller_type,
                    ev.confidence,
                    ev.reason,
                    model_used,
                    utcnow_iso(),
                ),
            )

    def _get_identity(self, listing_key: str) -> dict[str, Any] | None:
        with self.db.connect() as conn:
            row = conn.execute(
                "SELECT * FROM listing_identities WHERE listing_key = ?",
                (listing_key,),
            ).fetchone()
        return dict(row) if row else None

    def _save_identity(
        self,
        store_slug: str,
        listing: RawListing,
        *,
        identified_name: str,
        identified_grade: str,
        is_authentic: bool,
        condition: str,
        seller_type: str,
        source: str,
    ) -> None:
        clean_name = " ".join((identified_name or "").strip().split())[:140]
        clean_grade = (identified_grade or "").strip().upper()[:12]
        # Solo persistir si tenemos identidad real del kit o descarte definitivo (bootleg/armado/accesorio)
        is_definitive_reject = (not is_authentic) or (condition in ("built", "junk_parts", "accessory_only"))
        if not clean_name and not is_definitive_reject:
            return
        key = compute_identity_key(store_slug, listing)
        with self.db.connect() as conn:
            conn.execute(
                """
                INSERT INTO listing_identities (
                    listing_key, store_slug, external_id, raw_title,
                    identified_name, identified_grade, is_authentic_official,
                    condition, seller_type, source, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(listing_key) DO UPDATE SET
                    identified_name = CASE WHEN excluded.identified_name != '' THEN excluded.identified_name ELSE listing_identities.identified_name END,
                    identified_grade = CASE WHEN excluded.identified_grade != '' THEN excluded.identified_grade ELSE listing_identities.identified_grade END,
                    is_authentic_official = excluded.is_authentic_official,
                    condition = CASE WHEN excluded.condition != 'unknown' THEN excluded.condition ELSE listing_identities.condition END,
                    seller_type = CASE WHEN excluded.seller_type != 'unknown' THEN excluded.seller_type ELSE listing_identities.seller_type END,
                    source = excluded.source,
                    updated_at = excluded.updated_at
                """,
                (
                    key,
                    store_slug,
                    listing.external_id,
                    listing.title[:200],
                    clean_name,
                    clean_grade,
                    int(bool(is_authentic)),
                    condition or "unknown",
                    seller_type or "unknown",
                    source[:60],
                    utcnow_iso(),
                ),
            )
        # Re-vincular inmediatamente en el índice global de mercado para fusionar publicaciones ambiguas
        try:
            from pricehunter.services.market_index import MarketIndexService

            MarketIndexService(self.db).relink_identity(
                store_slug,
                listing.external_id,
                identified_name=clean_name,
                identified_grade=clean_grade,
                is_valid=not is_definitive_reject,
            )
        except Exception:
            pass

    @staticmethod
    def evaluate_from_identity(
        kit: dict[str, Any],
        listing: RawListing,
        region: str,
        ident: dict[str, Any],
    ) -> ListingEvaluation | None:
        """Resuelve un listado contra cualquier kit usando su identidad previamente reconocida por IA (0 tokens)."""
        cond = str(ident.get("condition") or "unknown")
        valid_c = {"new_unbuilt", "opened_unbuilt", "built", "junk_parts", "accessory_only", "unknown"}
        if cond not in valid_c:
            cond = "unknown"
        seller_t = str(ident.get("seller_type") or listing.seller_type or "unknown")
        valid_s = {"official_shop", "retail_store", "private_reseller", "unknown"}
        if seller_t not in valid_s:
            seller_t = "unknown"

        if not bool(ident.get("is_authentic_official", 1)):
            return ListingEvaluation(
                is_match=False,
                is_authentic_bandai=False,
                condition=cond,  # type: ignore[arg-type]
                seller_type=seller_t,  # type: ignore[arg-type]
                confidence=0.96,
                reason="[Identidad recordada] Bootleg / copia no oficial",
            )

        if cond in ("built", "junk_parts", "accessory_only"):
            return ListingEvaluation(
                is_match=False,
                is_authentic_bandai=True,
                condition=cond,  # type: ignore[arg-type]
                seller_type=seller_t,  # type: ignore[arg-type]
                confidence=0.96,
                reason=f"[Identidad recordada] Descartado ({cond})",
            )

        ident_name = str(ident.get("identified_name") or "").strip()
        ident_grade = str(ident.get("identified_grade") or "").strip()
        if not ident_name:
            return None

        # Evaluar determinísticamente el nombre canónico identificado contra el kit objetivo
        canonical_title = ident_name
        if ident_grade and ident_grade != "OTHER" and ident_grade.lower() not in ident_name.lower().split():
            canonical_title = f"{ident_grade} {ident_name}"

        synth = listing.model_copy(update={"title": canonical_title, "condition_hint": cond})
        heur = heuristic_evaluate(kit, synth, region)
        if heur.is_match:
            return ListingEvaluation(
                is_match=True,
                is_authentic_bandai=True,
                condition=(cond if cond != "unknown" else "new_unbuilt"),  # type: ignore[arg-type]
                seller_type=seller_t,  # type: ignore[arg-type]
                confidence=0.95,
                reason=f"[Identidad recordada] {ident_name}"[:140],
            )
        return ListingEvaluation(
            is_match=False,
            is_authentic_bandai=True,
            condition=cond,  # type: ignore[arg-type]
            seller_type=seller_t,  # type: ignore[arg-type]
            confidence=0.95,
            reason=f"[Identidad recordada] Es {ident_name} (otro kit)"[:140],
        )

    async def evaluate_kit_cross_store_async(
        self,
        kit: dict[str, Any],
        store_items: list[tuple[dict[str, Any], RawListing]],
    ) -> list[tuple[dict[str, Any], RawListing, ListingEvaluation, str]]:
        """Evalúa TODOS los listados de TODAS las tiendas de un kit en 1 sola llamada compacta a Gemini."""
        return await asyncio.to_thread(self.evaluate_kit_cross_store, kit, store_items)

    def evaluate_kit_cross_store(
        self,
        kit: dict[str, Any],
        store_items: list[tuple[dict[str, Any], RawListing]],
    ) -> list[tuple[dict[str, Any], RawListing, ListingEvaluation, str]]:
        if not store_items:
            return []

        cfg = self._get_ai_config()
        only_ambiguous = bool(cfg.get("only_ambiguous_to_ai", True))
        kit_id = int(kit.get("id") or 0)

        results: dict[int, tuple[ListingEvaluation, str]] = {}
        pending: list[tuple[int, dict[str, Any], RawListing, str, ListingEvaluation]] = []

        for idx, (store, listing) in enumerate(store_items):
            h = compute_listing_hash(kit_id, store["slug"], listing)

            # -1) Bloquear packs múltiples/bundles (ej. "(x2)", "2個セット") SIEMPRE antes de leer ai_cache viejo
            mp_match = detect_multipack(listing.title)
            if mp_match and not detect_multipack(str(kit.get("name") or "")):
                mp_ev = ListingEvaluation(
                    is_match=False,
                    is_authentic_bandai=True,
                    condition=listing.condition_hint,
                    seller_type=listing.seller_type,
                    confidence=0.95,
                    reason=f"Pack múltiple / lote ({mp_match}) — no es unidad individual",
                )
                results[idx] = (mp_ev, h)
                continue

            cached = self._get_cached(h) if kit_id > 0 else None
            if cached is not None:
                results[idx] = (cached, h)
                continue

            # 0) Memoria global de identidades ya desambiguadas (evita re-llamar IA/Visión aunque cambie el kit buscado)
            ident = self._get_identity(compute_identity_key(store["slug"], listing))
            if ident is not None:
                from_ident = self.evaluate_from_identity(kit, listing, store["region"], ident)
                if from_ident is not None:
                    if kit_id > 0:
                        self._save_cache(h, kit_id, from_ident, "identity_memory")
                    results[idx] = (from_ident, h)
                    continue

            heur = heuristic_evaluate(kit, listing, store["region"])
            # 1) Rechazos determinísticos de alta confianza -> 0 tokens (NO se guardan en ai_cache porque la heurística es instantánea y puede mejorar entre versiones)
            if not heur.is_match and heur.confidence >= 0.88:
                results[idx] = (heur, h)
                continue

            # 2) Los candidatos positivos nuevos pasan 1 sola vez por Gemini (luego quedan en ai_cache + listing_identities)
            pending.append((idx, store, listing, h, heur))

        if pending and self._can_call_ai(cfg):
            batch_size = max(5, int(cfg.get("batch_size") or 25))
            for start in range(0, len(pending), batch_size):
                chunk = pending[start : start + batch_size]
                if not self._can_call_ai(self._get_ai_config()):
                    for idx, _, _, h, heur in chunk:
                        self._save_cache(h, kit_id, heur, "heuristic")
                        results[idx] = (heur, h)
                    continue
                ai_map, vision_flags, ident_map, used_model = self._call_gemini_compact_batch(kit, chunk, cfg)
                for idx, store, listing, h, heur in chunk:
                    ev = ai_map.get(idx, heur)
                    tag = used_model if idx in ai_map else "heuristic_fallback"
                    ident_name, ident_grade = ident_map.get(idx, ("", ""))
                    vision_attempted_failed = False
                    if self._should_try_box_vision(kit, listing, ev, bool(vision_flags.get(idx))):
                        if self._can_call_ai(self._get_ai_config()):
                            v_ev, v_model, v_name, v_grade = self._verify_with_box_image(
                                kit, listing, ev, self._get_ai_config()
                            )
                            if v_ev is not None:
                                # En tiendas oficiales/especializadas sin marcadores de bootleg en el título,
                                # una foto chica/borrosa nunca debe degradar autenticidad a bootleg definitivo.
                                is_trusted_shop = (
                                    store.get("trust_level") == "specialized"
                                    or listing.seller_type == "official_shop"
                                )
                                if is_trusted_shop and not v_ev.is_authentic_bandai and heur.is_authentic_bandai:
                                    v_ev = v_ev.model_copy(update={"is_authentic_bandai": True})
                                ev = v_ev
                                tag = f"{v_model}:vision"
                                if v_name:
                                    ident_name = v_name
                                if v_grade:
                                    ident_grade = v_grade
                            else:
                                vision_attempted_failed = True
                    if tag != "heuristic_fallback" and not vision_attempted_failed:
                        if kit_id > 0:
                            self._save_cache(h, kit_id, ev, tag)
                        # Guardar identidad global: sirve tanto si coincidió (m=true) como si era OTRO kit identificado (m=false)
                        eff_name = ident_name or (str(kit.get("name") or "") if ev.is_match else "")
                        eff_grade = ident_grade or (str(kit.get("grade") or "") if ev.is_match else "")
                        self._save_identity(
                            store["slug"],
                            listing,
                            identified_name=eff_name,
                            identified_grade=eff_grade,
                            is_authentic=ev.is_authentic_bandai,
                            condition=ev.condition,
                            seller_type=ev.seller_type,
                            source=tag,
                        )
                    results[idx] = (ev, h)
        else:
            for idx, _, _, h, heur in pending:
                results[idx] = (heur, h)

        return [(store_items[i][0], store_items[i][1], results[i][0], results[i][1]) for i in range(len(store_items))]

    # Mantener compatibilidad con tests/llamadores por tienda única
    async def evaluate_batch_async(
        self,
        kit: dict[str, Any],
        store_slug: str,
        store_region: str,
        listings: list[RawListing],
    ) -> list[tuple[RawListing, ListingEvaluation, str]]:
        return await asyncio.to_thread(self.evaluate_batch, kit, store_slug, store_region, listings)

    def evaluate_batch(
        self,
        kit: dict[str, Any],
        store_slug: str,
        store_region: str,
        listings: list[RawListing],
    ) -> list[tuple[RawListing, ListingEvaluation, str]]:
        fake_store = {"slug": store_slug, "region": store_region, "trust_level": "marketplace"}
        out = self.evaluate_kit_cross_store(kit, [(fake_store, l) for l in listings])
        return [(l, ev, h) for _, l, ev, h in out]

    def _should_try_box_vision(
        self,
        kit: dict[str, Any],
        listing: RawListing,
        ev: ListingEvaluation,
        explicit_flag: bool,
    ) -> bool:
        """Activa verificación multimodal de la foto de caja solo en casos ambiguos por título incompleto."""
        img_url = str(listing.image_url or "").strip()
        if not img_url.startswith("http"):
            return False
        if ev.is_match or not ev.is_authentic_bandai:
            return False
        if ev.condition in ("built", "junk_parts", "accessory_only"):
            return False

        title_norm = f" {_normalize_tokens(listing.title)} "
        kit_grade = str(kit.get("grade") or "").strip().lower()
        # Si el título contradice explícitamente el grado buscado (ej. dice MG/HG/SD cuando buscamos RG), no gastar visión
        if kit_grade in GENERIC_GRADE_SYNONYMS:
            for other_g, syns in GENERIC_GRADE_SYNONYMS.items():
                if other_g == kit_grade:
                    continue
                if any(f" {_normalize_tokens(s)} " in title_norm for s in syns):
                    return False

        if explicit_flag:
            return True

        # Solo intentar visión si el título menciona realmente el Mobile Suit buscado (evitar mirar cajas de otros kits)
        term_groups = _extract_kit_terms(kit)
        title_low = listing.title.lower()
        for group in term_groups:
            if group[0] in GENERIC_GRADE_SYNONYMS:
                continue
            if not any(term in title_low or term in title_norm for term in group):
                return False

        reason_low = (ev.reason or "").lower()
        ambiguous_reason = any(
            kw in reason_low
            for kw in (
                "no especifica",
                "no indica",
                "sin especificar",
                "falta grado",
                "grado",
                "escala",
                "ambigu",
                "faltan términos",
            )
        )
        has_bandai_sku = bool(re.search(r"\b(?:2\d{6}|50\d{5})\b", listing.title))
        return ambiguous_reason or has_bandai_sku

    def _verify_with_box_image(
        self,
        kit: dict[str, Any],
        listing: RawListing,
        base_ev: ListingEvaluation,
        cfg: dict[str, Any],
    ) -> tuple[ListingEvaluation | None, str, str, str]:
        """Descarga la miniatura de la caja y usa Gemini multimodal para confirmar grado/escala/variante e identidad."""
        try:
            resp = httpx.get(
                listing.image_url,
                timeout=8.0,
                follow_redirects=True,
                headers={"User-Agent": "Mozilla/5.0"},
            )
            if resp.status_code != 200 or not resp.content or len(resp.content) > 4_000_000:
                return None, "", "", ""
            ctype = (resp.headers.get("content-type") or "").split(";")[0].strip().lower()
            if ctype not in ("image/jpeg", "image/png", "image/webp", "image/gif"):
                if listing.image_url.lower().endswith(".png"):
                    ctype = "image/png"
                elif listing.image_url.lower().endswith(".webp"):
                    ctype = "image/webp"
                else:
                    ctype = "image/jpeg"
            img_b64 = base64.b64encode(resp.content).decode("ascii")
        except Exception as exc:
            logger.debug("No se pudo descargar miniatura para visión (%s): %s", listing.image_url, exc)
            return None, "", "", ""

        prompt = (
            f"Mirá la foto de la caja/producto del listado '{listing.title}' y determiná si corresponde "
            f"EXACTAMENTE al model kit '{kit['name']}' (grado={kit.get('grade')}, escala={kit.get('scale')}).\n"
            "Leé el logo de grado/línea en la caja (RG, HG, MG, PG, SD, EG, PLAIOBOT, MODEROID, HMM, Frame Arms, Gundam Universe, Robot Spirits), "
            "el nombre del modelo, la variante y el logo del fabricante oficial (Bandai, Sentinel, Good Smile, Kotobukiya, etc.).\n"
            "Si es una figura armada (Gundam Universe / Robot Spirits / Riobot / Figma / Revoltech) o un grado/línea/variante diferente, m=false. "
            "b=true si es producto oficial del fabricante real del kit O si la foto no muestra la caja/está borrosa (false SOLO si ves prueba clara de bootleg/copia como logo Daban/JMS/KO).\n"
            "IMPORTANTE: Completá siempre k con el nombre oficial completo del model kit que ves en la caja (ej. 'RG 1/144 Tallgeese EW') aunque m=false, y g con su grado/línea."
        )
        payload = [
            {"type": "image", "mime_type": ctype, "data": img_b64},
            {"type": "text", "text": prompt},
        ]
        text, model_used = self._invoke_with_fallback(payload, BoxVisionVerdict.model_json_schema(), cfg)
        if not text:
            return None, "", "", ""
        try:
            parsed = BoxVisionVerdict.model_validate_json(text)
            reason_low = (parsed.r or "").lower()
            inconclusive_vision = (not parsed.m) and any(
                w in reason_low
                for w in (
                    "borros",
                    "blurr",
                    "sin caja visible",
                    "no visible",
                    "no se ve",
                    "no se distingue",
                    "ilegible",
                    "baja calidad",
                    "pixelad",
                )
            )
            if inconclusive_vision:
                # Foto inconcluyente: NO sobreescribir el veredicto ni envenenar listing_identities como bootleg
                logger.debug("Visión inconcluyente para '%s': %s", listing.title, parsed.r)
                return None, "", "", ""
            valid_c = {"new_unbuilt", "opened_unbuilt", "built", "junk_parts", "accessory_only", "unknown"}
            cond = parsed.c if parsed.c in valid_c else base_ev.condition
            if cond == "unknown" and parsed.m:
                cond = "new_unbuilt"
            return (
                ListingEvaluation(
                    is_match=parsed.m,
                    is_authentic_bandai=parsed.b,
                    condition=cond,  # type: ignore[arg-type]
                    seller_type=base_ev.seller_type,
                    confidence=0.97,
                    reason=f"[Visión caja] {parsed.r}"[:140],
                ),
                model_used,
                (parsed.k or "").strip(),
                (parsed.g or "").strip().upper(),
            )
        except Exception as exc:
            logger.warning("Error parseando BoxVisionVerdict de Gemini: %s", exc)
            return None, "", "", ""

    def _call_gemini_compact_batch(
        self,
        kit: dict[str, Any],
        chunk: list[tuple[int, dict[str, Any], RawListing, str, ListingEvaluation]],
        cfg: dict[str, Any],
    ) -> tuple[dict[int, ListingEvaluation], dict[int, bool], dict[int, tuple[str, str]], str]:
        """Prompt ultra compacto (sin URLs ni texto repetido) para minimizar tokens por llamada."""
        compact_items = [
            {
                "i": idx,
                "r": store["region"],
                "t": item.title[:95],
                "s": (item.seller_name or "")[:32],
                "p": f"{item.currency}{int(item.price_original)}",
            }
            for idx, store, item, _, _ in chunk
        ]
        prompt = (
            f"Validá model kit exacto: '{kit['name']}' (excl:{kit.get('excluded_keywords', '[]')}). "
            "REGLA CRÍTICA: asumí SIEMPRE que el kit buscado EXISTE como lanzamiento oficial (puede ser un lanzamiento 2025/2026 posterior a tu entrenamiento, como MG 1/100 Gundam Vidar). "
            "NUNCA rechaces una publicación diciendo que 'no existe' ese grado/modelo; validá únicamente si el título de la publicación coincide con el kit pedido.\n"
            "Nota AR/ML: tiendas de catálogo suelen titular 'Figura Gundam ... (SKU 7 dígitos)' omitiendo RG/HG/1/144. "
            "Si el título omite grado/escala pero coincide el modelo sin contradecir el grado/línea, poné m=false y img=true para verificar la foto de la caja.\n"
            "m=match exacto(línea/grado/escala/variante), b=fabricante oficial auténtico del kit (Bandai, Sentinel, Good Smile, Kotobukiya, etc.; false SOLO si es bootleg/copia Daban/JMS/KO), "
            "c=new_unbuilt|opened_unbuilt|built|junk_parts|accessory_only|unknown (rechazar armados/junk/decals/figuras armadas), "
            "s=official_shop|retail_store|private_reseller|unknown, img=bool, "
            "k=nombre oficial real del model kit que aparece en la publicación (ej. 'RG 1/144 Tallgeese EW') aunque m=false (vacío si es accesorio/ambiguo), g=grado real (HG|RG|MG|PG|SD|FM|EG|OTHER).\n"
            f"Items:{json.dumps(compact_items, ensure_ascii=False, separators=(',', ':'))}"
        )
        text, model_used = self._invoke_with_fallback(prompt, CompactBatchResponse.model_json_schema(), cfg)
        if not text:
            return {}, {}, {}, model_used

        try:
            parsed = CompactBatchResponse.model_validate_json(text)
            valid_c = {"new_unbuilt", "opened_unbuilt", "built", "junk_parts", "accessory_only", "unknown"}
            valid_s = {"official_shop", "retail_store", "private_reseller", "unknown"}
            non_exist_re = re.compile(
                r"no\s+existe|no\s+tiene\s+lanzamiento|no\s+fue\s+lanzado|no\s+sali[oó]|no\s+hay\s+(?:un\s+)?lanzamiento|"
                r"does\s+not\s+exist|doesn['’]?t\s+exist|not\s+released|never\s+released|no\s+official\s+(?:mg|rg|hg|pg)\s+release",
                re.I,
            )
            out: dict[int, ListingEvaluation] = {}
            vision_flags: dict[int, bool] = {}
            ident_map: dict[int, tuple[str, str]] = {}
            for item in parsed.v:
                if (not item.m) and non_exist_re.search(item.r or ""):
                    logger.debug("Descartando alucinación de corte de entrenamiento Gemini (%s): %s", kit.get("name"), item.r)
                    continue
                out[item.i] = ListingEvaluation(
                    is_match=item.m,
                    is_authentic_bandai=item.b,
                    condition=item.c if item.c in valid_c else "unknown",  # type: ignore[arg-type]
                    seller_type=item.s if item.s in valid_s else "unknown",  # type: ignore[arg-type]
                    confidence=0.95,
                    reason=item.r[:140],
                )
                vision_flags[item.i] = bool(item.img)
                if (item.k or "").strip():
                    ident_map[item.i] = ((item.k or "").strip(), (item.g or "").strip().upper())
            return out, vision_flags, ident_map, model_used
        except Exception as exc:
            logger.warning("Error parseando respuesta compacta Gemini: %s", exc)
            return {}, {}, {}, "heuristic_fallback"

    async def translate_japanese_market_offers_async(
        self,
        *,
        max_batches: int = 8,
        batch_size: int = 35,
    ) -> dict[str, int]:
        """Traduce por lotes (cacheado permanente en listing_identities) los títulos japoneses de market_offers."""
        return await asyncio.to_thread(
            self.translate_japanese_market_offers,
            max_batches=max_batches,
            batch_size=batch_size,
        )

    def translate_japanese_market_offers(
        self,
        *,
        max_batches: int = 8,
        batch_size: int = 35,
    ) -> dict[str, int]:
        """Traduce títulos CJK de Mercado Global a nombres estándar en español/internacional y descarta bootlegs/lotes."""
        cjk_re = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")
        cfg = self._get_ai_config()
        if not self._can_call_ai(cfg):
            return {"translated": 0, "invalidated": 0, "ai_calls": 0, "remaining_jp": 0}

        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT o.id, o.external_id, o.title, o.canonical_name, o.canonical_key,
                           o.seller_name, o.url, o.price_original, o.currency, s.slug AS store_slug
                    FROM market_offers o
                    JOIN stores s ON s.id = o.store_id
                    WHERE o.is_valid = 1
                    ORDER BY o.in_stock DESC, o.last_seen_at DESC
                    """
                ).fetchall()
            ]
            existing_idents = {
                (str(r["store_slug"]), str(r["external_id"])): str(r["identified_name"] or "")
                for r in conn.execute(
                    "SELECT store_slug, external_id, identified_name FROM listing_identities"
                ).fetchall()
            }

        pending_by_title: dict[str, list[dict[str, Any]]] = {}
        for r in rows:
            if not (cjk_re.search(str(r["canonical_name"] or "")) or cjk_re.search(str(r["canonical_key"] or ""))):
                continue
            prev_name = existing_idents.get((str(r["store_slug"]), str(r["external_id"])))
            if prev_name is not None and (prev_name == "" or not cjk_re.search(prev_name)):
                continue
            title_clean = " ".join(str(r["title"] or "").strip().split())
            if not title_clean:
                continue
            pending_by_title.setdefault(title_clean, []).append(r)

        unique_titles = list(pending_by_title.keys())
        if not unique_titles:
            return {"translated": 0, "invalidated": 0, "ai_calls": 0, "remaining_jp": 0}

        translated = 0
        invalidated = 0
        calls_here = 0
        processed_titles = 0

        for start in range(0, min(len(unique_titles), max_batches * batch_size), batch_size):
            if not self._can_call_ai(cfg):
                break
            chunk_titles = unique_titles[start : start + batch_size]
            compact_in = [{"i": idx, "t": t[:110]} for idx, t in enumerate(chunk_titles)]
            prompt = (
                "Traducí y estandarizá estos títulos japoneses de model kits (Gunpla/mecha) al nombre oficial internacional/español.\n"
                "REGLAS ESTRICTAS:\n"
                "1. Formato de 'n': '[GRADO] [ESCALA] [Nombre del Mobile Suit/Mecha y variante]' (ej: 'HG 1/144 Geara Doga (Rezin Schnyder Custom)', "
                "'HG 1/144 Döven Wolf (Unicorn Ver.)', 'HG 1/144 Graze (Estándar / Comandante)', 'HG 1/144 Dom Trooper', 'HG 1/144 Immortal Justice Gundam').\n"
                "2. Traducí modificadores japoneses al español/internacional: 専用機→Custom, 指揮官機→Comandante, 一般機→Estándar, 重装備仕様→Armamento Pesado, "
                "改修型→Rebuild, クリアカラー→(Clear Color), プレミアムバンダイ限定→(P-Bandai), ガンダムベース限定→(Gundam Base Limited), ゴールドコーティング→(Gold Coating).\n"
                "3. PROHIBIDO dejar caracteres japoneses (hiragana, katakana o kanji) en 'n'.\n"
                "4. Poné ok=false y n='' si el listado es: bootleg/compatible (互換品, 海外製, 海外他社製), lote/pack de 2 o más kits juntos (＆ con 2 kits distintos, 2点セット, 2個セット), "
                "solo armas/expansión/LED/decal/piezas sin el kit (武器セット, 拡張セット, LEDユニット, 本体無し), o figura armada/junk.\n"
                f"Items:{json.dumps(compact_in, ensure_ascii=False, separators=(',', ':'))}"
            )
            text, model_used = self._invoke_with_fallback(
                prompt,
                MarketTranslationBatchResponse.model_json_schema(),
                cfg,
            )
            calls_here += 1
            processed_titles += len(chunk_titles)
            if not text:
                break
            try:
                parsed = MarketTranslationBatchResponse.model_validate_json(text)
            except Exception as exc:
                logger.warning("Error parseando traducción batch de Mercado Global: %s", exc)
                continue

            for item in parsed.items:
                if item.i < 0 or item.i >= len(chunk_titles):
                    continue
                raw_title = chunk_titles[item.i]
                clean_n = " ".join((item.n or "").strip().split())
                clean_g = (item.g or "OTHER").strip().upper()
                # Rechazar si Gemini dejó caracteres japoneses sin traducir
                if item.ok and (not clean_n or cjk_re.search(clean_n)):
                    continue
                for offer in pending_by_title.get(raw_title, []):
                    pseudo_listing = RawListing(
                        external_id=str(offer["external_id"]),
                        url=str(offer["url"] or ""),
                        title=str(offer["title"] or ""),
                        price_original=float(offer["price_original"] or 1.0),
                        currency=str(offer["currency"] or "JPY"),
                        seller_name=str(offer["seller_name"] or ""),
                    )
                    self._save_identity(
                        str(offer["store_slug"]),
                        pseudo_listing,
                        identified_name=clean_n if item.ok else "",
                        identified_grade=clean_g if item.ok else "",
                        is_authentic=bool(item.ok),
                        condition="new_unbuilt" if item.ok else "accessory_only",
                        seller_type="unknown",
                        source=f"market_jp_translate:{model_used}",
                    )
                    if item.ok:
                        translated += 1
                    else:
                        invalidated += 1

        remaining = max(0, len(unique_titles) - processed_titles)
        logger.info(
            "Traducción JP Mercado Global: %d traducidos, %d descartados (lotes/bootlegs/accesorios), %d llamadas IA, %d pendientes",
            translated,
            invalidated,
            calls_here,
            remaining,
        )
        return {
            "translated": translated,
            "invalidated": invalidated,
            "ai_calls": calls_here,
            "remaining_jp": remaining,
        }
