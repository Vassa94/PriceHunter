"""Catálogo maestro oficial de Gunpla (Bandai Hobby / gunpla-db) para enlazado 0-tokens y autocompletado."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from pricehunter.db.database import Database, utcnow_iso
from pricehunter.services.bandai_msrp import extract_bandai_part_no, extract_jan_code, is_valid_ean13
from pricehunter.services.market_index import (
    canonicalize_title,
    extract_grade_and_scale,
    has_cjk,
    is_accessory_or_tool,
)

logger = logging.getLogger(__name__)

GUNPLA_DB_URL = "https://raw.githubusercontent.com/stevenla/gunpla-db/master/src/lib/data/products.json"

_BRAND_TO_GRADE: dict[str, str] = {
    "HG": "HG",
    "RG": "RG",
    "MG": "MG",
    "MGEX": "MGEX",
    "MGSD": "MGSD",
    "PG": "PG",
    "EG": "EG",
    "ENTRY GRADE": "EG",
    "FULL MECHANICS": "FM",
    "RE/100": "FM",
    "SD": "SD",
    "BB戦士": "SD",
    "SDガンダム": "SD",
    "30MM": "30MM",
    "30MS": "30MM",
    "30MF": "30MM",
}

_JP_NOISE_STRIP_RE = re.compile(
    r"【[^】]{1,24}】|送料無料|即決|新品未開封品?|新品未組立品?|新品未使用|未組立品?|未開封|ガンプラ|プラモデル|"
    r"バンダイスピリッツ|バンダイナムコ|機動戦士ガンダム|新機動戦記ガンダムW|水星の魔女|鉄血のオルフェンズ|"
    r"逆襲のシャア|SEED\s*FREEDOM|SEED\s*DESTINY|復讐のレクイエム|"
    r"\b(?:hguc|hgce|hgcc|hgac|hgi-?bo|hgage|hgrc|hggb|hgtwfm|hgwfm|hgbf|hgbd(?::r)?|hgbdr|hggq|hgfc|hg|rg|mgex|mgsd|mg|pg|eg|fm|sd|bandai|spirits|1\s*[:/]\s*(?:144|100|60|72))\b",
    re.I,
)
_JP_PUNCT_RE = re.compile(r"[\s\-_/・.:()（）\[\]【】「」『』＜＞<>、。,!！?？★☆◆◇■□※+＋&＆]+")

# Marcadores de edición especial en japonés que impiden enlazar un kit limitado con el kit estándar
_JP_EDITION_MARKERS = (
    "クリアカラー",
    "クリア",
    "スペシャルコーティング",
    "チタニウム",
    "メタリック",
    "ゴールドコーティング",
    "パーメットスコア",
    "ガンダムベース限定",
    "一番くじ",
    "メカニカルコア",
    "アイアンブラッドコーティング",
    "エクストラフィニッシュ",
    "メッキ",
    "リサーキュレーション",
    "エコプラ",
    "apex legends",
)


def _normalize_jp_core(text: str) -> str:
    """Normaliza un título japonés para comparación exacta por katakana/kanji sin relleno de subasta."""
    s = unicodedata.normalize("NFKC", str(text or ""))
    s = _JP_NOISE_STRIP_RE.sub(" ", s)
    s = _JP_PUNCT_RE.sub("", s).lower()
    return s


def _normalize_brand(brand: str, name_en: str) -> tuple[str, str]:
    grade, scale = extract_grade_and_scale(name_en)
    if grade != "OTHER":
        return grade, scale
    b_up = str(brand or "").strip().upper()
    for prefix, mapped in _BRAND_TO_GRADE.items():
        if b_up == prefix or b_up.startswith(prefix):
            default_scale = {
                "PG": "1/60",
                "MG": "1/100",
                "MGEX": "1/100",
                "FM": "1/100",
                "RG": "1/144",
                "HG": "1/144",
                "EG": "1/144",
                "30MM": "1/144",
            }.get(mapped, "N/A")
            return mapped, scale if scale != "N/A" else default_scale
    return grade, scale


def _parse_year(release_date: str) -> int | None:
    m = re.match(r"^(19\d{2}|20\d{2})", str(release_date or "").strip())
    return int(m.group(1)) if m else None


def guess_box_tier(grade: str, name_en: str = "") -> str:
    g = (grade or "").upper()
    low = (name_en or "").lower()
    if g in ("PG", "MGEX"):
        return "xl"
    if g in ("MG", "FM"):
        return "xl" if any(w in low for w in ("sazabi", "sinanju", "hi-nu", "nu gundam", "ver.ka", "ex-s", "fazz", "zz", "psycho")) else "large"
    if g == "RG":
        return "large" if any(w in low for w in ("sazabi", "hi-nu", "nu gundam", "zeong", "unicorn full armor")) else "medium"
    if g in ("HG", "EG", "SD", "30MM"):
        return "large" if any(w in low for w in ("psycho", "kshatriya", "xi gundam", "penelope", "nightingale", "destroy", "neo zeong")) else "small"
    return "medium"


class CatalogResolver:
    """Índice en memoria (O(1)) sobre gunpla_catalog para resolver ofertas durante un lote de ingesta."""

    def __init__(self, rows: list[dict[str, Any]]) -> None:
        self.by_part_no: dict[str, dict[str, Any]] = {}
        self.by_jan: dict[str, dict[str, Any]] = {}
        self.by_canonical: dict[str, dict[str, Any]] = {}
        self.by_jp_grade: dict[tuple[str, str], dict[str, Any]] = {}
        self.jp_entries_by_grade: dict[str, list[tuple[str, dict[str, Any]]]] = {}

        for r in rows:
            part_no = str(r.get("part_no") or "").strip()
            jan = str(r.get("jan_code") or "").strip()
            ck = str(r.get("canonical_key") or "").strip()
            grade = str(r.get("grade") or "OTHER").upper()
            name_jp = str(r.get("name_jp") or "").strip()

            if part_no and len(part_no) == 7:
                self.by_part_no.setdefault(part_no, r)
            if jan and is_valid_ean13(jan):
                self.by_jan.setdefault(jan, r)
            if ck:
                # Preferir el kit retail estándar (más nuevo o sin 'limited'/'clear'/'coating')
                prev = self.by_canonical.get(ck)
                if prev is None or (prev.get("mold_year") or 0) < (r.get("mold_year") or 0):
                    self.by_canonical[ck] = r
            if name_jp and has_cjk(name_jp):
                jp_core = _normalize_jp_core(name_jp)
                if len(jp_core) >= 4:
                    self.by_jp_grade.setdefault((grade, jp_core), r)
                    self.jp_entries_by_grade.setdefault(grade, []).append((jp_core, r))

        # Ordenar por longitud descendente para que un nombre más específico (ej. Aerial Rebuild) gane sobre Aerial
        for g_key, lst in self.jp_entries_by_grade.items():
            lst.sort(key=lambda pair: len(pair[0]), reverse=True)

    @property
    def empty(self) -> bool:
        return not (self.by_part_no or self.by_jan or self.by_canonical)

    def resolve(
        self,
        title: str,
        *,
        url: str = "",
        external_id: str = "",
        jan_code: str = "",
    ) -> tuple[dict[str, Any] | None, str]:
        """Devuelve (catalog_row, match_source) con prioridad: part_no -> jan_code -> name_jp -> canonical_key."""
        if self.empty:
            return None, ""

        # 1. Match determinístico por Bandai partNo de 7 dígitos (Kinderland, Crossover, ML)
        pno = extract_bandai_part_no(title, url)
        if pno and pno in self.by_part_no:
            return self.by_part_no[pno], "catalog_part_no"

        # 2. Match determinístico por código de barras JAN-13 (Plaza Japan, Hadouken, HLJ)
        jan = jan_code or extract_jan_code(url, title, external_id)
        if jan and jan in self.by_jan:
            return self.by_jan[jan], "catalog_jan"

        # 3. Match determinístico por nombre japonés oficial (Yahoo! Auctions / Mandarake)
        if has_cjk(title):
            t_grade, _ = extract_grade_and_scale(title)
            t_core = _normalize_jp_core(title)
            t_low = unicodedata.normalize("NFKC", title).lower()
            t_editions = {m for m in _JP_EDITION_MARKERS if m in t_low}

            if t_grade != "OTHER" and len(t_core) >= 4:
                exact = self.by_jp_grade.get((t_grade, t_core))
                if exact is not None:
                    e_low = unicodedata.normalize("NFKC", str(exact.get("name_jp") or "")).lower()
                    e_editions = {m for m in _JP_EDITION_MARKERS if m in e_low}
                    if t_editions == e_editions:
                        return exact, "catalog_jp_exact"

                # Contención ordenada del más largo al más corto (con guarda estricta de edición especial)
                for jp_core, cand in self.jp_entries_by_grade.get(t_grade, []):
                    if len(jp_core) < 5:
                        continue
                    if jp_core in t_core:
                        e_low = unicodedata.normalize("NFKC", str(cand.get("name_jp") or "")).lower()
                        e_editions = {m for m in _JP_EDITION_MARKERS if m in e_low}
                        if t_editions != e_editions:
                            continue
                        return cand, "catalog_jp_match"

        # 4. Match por canonical_key (títulos en inglés/español)
        ck, _, _, _ = canonicalize_title(title)
        if ck in self.by_canonical:
            return self.by_canonical[ck], "catalog_canonical"

        return None, ""


class CatalogService:
    """Administra la tabla maestra gunpla_catalog (descarga, búsqueda, enlazado y enriquecimiento JAN/MSRP)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    def count(self) -> int:
        with self.db.connect() as conn:
            return int(conn.execute("SELECT COUNT(*) AS c FROM gunpla_catalog").fetchone()["c"])

    def get_status(self) -> dict[str, Any]:
        with self.db.connect() as conn:
            row = conn.execute(
                """
                SELECT COUNT(*) AS total,
                       SUM(CASE WHEN jan_code != '' THEN 1 ELSE 0 END) AS with_jan,
                       SUM(CASE WHEN msrp_jpy > 0 THEN 1 ELSE 0 END) AS with_msrp
                FROM gunpla_catalog
                """
            ).fetchone()
            meta_row = conn.execute(
                "SELECT value_json FROM app_settings WHERE key = 'gunpla_catalog_meta'"
            ).fetchone()
        meta = {}
        if meta_row:
            try:
                meta = json.loads(meta_row["value_json"]) or {}
            except Exception:
                meta = {}
        return {
            "total": int(row["total"] or 0),
            "with_jan": int(row["with_jan"] or 0),
            "with_msrp": int(row["with_msrp"] or 0),
            "last_sync_at": meta.get("last_sync_at"),
            "source_url": meta.get("source_url") or GUNPLA_DB_URL,
        }

    def is_stale(self, max_age_days: int = 7) -> bool:
        st = self.get_status()
        if st["total"] == 0 or not st.get("last_sync_at"):
            return True
        try:
            dt = datetime.fromisoformat(str(st["last_sync_at"]).replace("Z", "+00:00"))
            return (datetime.now(timezone.utc) - dt) > timedelta(days=max_age_days)
        except Exception:
            return True

    def load_resolver(self) -> CatalogResolver:
        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT id, source_id, part_no, jan_code, canonical_key,
                           name_en, name_jp, grade, scale, mold_year, msrp_jpy, series
                    FROM gunpla_catalog
                    """
                ).fetchall()
            ]
        return CatalogResolver(rows)

    def ingest_products_payload(self, products: list[dict[str, Any]]) -> dict[str, int]:
        """Carga/actualiza una lista de productos (formato gunpla-db products.json) en SQLite."""
        now = utcnow_iso()
        upserted = 0
        with self.db.connect() as conn:
            for item in products:
                source_id = str(item.get("id") or "").strip()
                raw_en = " ".join(str(item.get("nameEn") or "").strip().split())
                raw_jp = " ".join(str(item.get("nameJp") or "").strip().split())
                if not source_id or not (raw_en or raw_jp):
                    continue
                grade, scale = _normalize_brand(str(item.get("brand") or ""), raw_en or raw_jp)
                ck, clean_en, c_grade, c_scale = canonicalize_title(raw_en or raw_jp, grade_hint=grade)
                if c_grade != "OTHER":
                    grade = c_grade
                if c_scale != "N/A":
                    scale = c_scale
                display_en = clean_en if (clean_en and not has_cjk(clean_en)) else (raw_en or raw_jp)
                part_no = re.sub(r"[^0-9]", "", str(item.get("partNo") or ""))[:7]
                release_date = str(item.get("releaseDate") or "").strip()
                mold_year = _parse_year(release_date)
                series = " ".join(str(item.get("series") or "").strip().split())[:120]
                jan = str(item.get("janCode") or "").strip()
                if jan and not is_valid_ean13(jan):
                    jan = ""
                msrp = int(item.get("msrpJpy") or 0)

                conn.execute(
                    """
                    INSERT INTO gunpla_catalog (
                        source_id, part_no, jan_code, canonical_key, name_en, name_jp,
                        grade, scale, mold_year, msrp_jpy, series, release_date, updated_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(source_id) DO UPDATE SET
                        part_no = CASE WHEN excluded.part_no != '' THEN excluded.part_no ELSE gunpla_catalog.part_no END,
                        jan_code = CASE WHEN gunpla_catalog.jan_code != '' THEN gunpla_catalog.jan_code ELSE excluded.jan_code END,
                        canonical_key = excluded.canonical_key,
                        name_en = excluded.name_en,
                        name_jp = CASE WHEN excluded.name_jp != '' THEN excluded.name_jp ELSE gunpla_catalog.name_jp END,
                        grade = excluded.grade,
                        scale = excluded.scale,
                        mold_year = COALESCE(excluded.mold_year, gunpla_catalog.mold_year),
                        msrp_jpy = CASE WHEN gunpla_catalog.msrp_jpy > 0 THEN gunpla_catalog.msrp_jpy ELSE excluded.msrp_jpy END,
                        series = excluded.series,
                        release_date = excluded.release_date,
                        updated_at = excluded.updated_at
                    """,
                    (
                        source_id,
                        part_no,
                        jan,
                        ck,
                        display_en[:140],
                        raw_jp[:140],
                        grade,
                        scale,
                        mold_year,
                        msrp,
                        series,
                        release_date,
                        now,
                    ),
                )
                upserted += 1

            conn.execute(
                """
                INSERT INTO app_settings (key, value_json, updated_at)
                VALUES ('gunpla_catalog_meta', ?, ?)
                ON CONFLICT(key) DO UPDATE SET value_json = excluded.value_json, updated_at = excluded.updated_at
                """,
                (
                    json.dumps(
                        {"last_sync_at": now, "source_url": GUNPLA_DB_URL, "count": upserted},
                        ensure_ascii=False,
                    ),
                    now,
                ),
            )

        enriched = self.backfill_jans_and_msrp_from_db()
        return {"upserted": upserted, "enriched_from_db": enriched}

    async def sync_from_remote(
        self,
        *,
        client: httpx.AsyncClient | None = None,
        url: str = GUNPLA_DB_URL,
    ) -> dict[str, int]:
        """Descarga products.json de gunpla-db (787 KB) y actualiza gunpla_catalog."""
        owns = client is None
        http = client or httpx.AsyncClient(timeout=25.0, follow_redirects=True)
        try:
            resp = await http.get(url, headers={"User-Agent": "PriceHunter/0.1"})
            resp.raise_for_status()
            payload = resp.json()
            if not isinstance(payload, list):
                raise ValueError("Formato inesperado de products.json")
            res = self.ingest_products_payload(payload)
            logger.info(
                "Catálogo maestro Bandai sincronizado: %d modelos (%d enriquecidos con JAN/MSRP local)",
                res["upserted"],
                res["enriched_from_db"],
            )
            return res
        finally:
            if owns:
                await http.aclose()

    def enrich_entry(
        self,
        *,
        canonical_key: str = "",
        part_no: str = "",
        jan_code: str = "",
        msrp_jpy: int = 0,
    ) -> int:
        """Persiste JAN-13 y/o MSRP verificado en gunpla_catalog para reutilizarlo en futuras búsquedas."""
        clean_jan = jan_code if is_valid_ean13(jan_code) else ""
        clean_msrp = int(msrp_jpy or 0)
        if not clean_jan and clean_msrp <= 0:
            return 0
        if not canonical_key and not part_no:
            return 0

        with self.db.connect() as conn:
            if part_no:
                cur = conn.execute(
                    """
                    UPDATE gunpla_catalog
                    SET jan_code = CASE WHEN ? != '' THEN ? ELSE jan_code END,
                        msrp_jpy = CASE WHEN ? > 0 AND msrp_jpy = 0 THEN ? ELSE msrp_jpy END,
                        updated_at = ?
                    WHERE part_no = ?
                    """,
                    (clean_jan, clean_jan, clean_msrp, clean_msrp, utcnow_iso(), part_no),
                )
                if cur.rowcount > 0:
                    return cur.rowcount
            if canonical_key:
                cur = conn.execute(
                    """
                    UPDATE gunpla_catalog
                    SET jan_code = CASE WHEN ? != '' AND jan_code = '' THEN ? ELSE jan_code END,
                        msrp_jpy = CASE WHEN ? > 0 AND msrp_jpy = 0 THEN ? ELSE msrp_jpy END,
                        updated_at = ?
                    WHERE canonical_key = ?
                    """,
                    (clean_jan, clean_jan, clean_msrp, clean_msrp, utcnow_iso(), canonical_key),
                )
                return cur.rowcount
        return 0

    def backfill_jans_and_msrp_from_db(self) -> int:
        """Copia todos los JAN-13 y MSRP ya verificados en kits y market_offers hacia gunpla_catalog (0 HTTP)."""
        updated = 0
        with self.db.connect() as conn:
            # 1. Desde Watchlist (kits)
            for k in conn.execute("SELECT name, grade, jan_code, msrp_jpy FROM kits").fetchall():
                jan = str(k["jan_code"] or "").strip()
                msrp = int(k["msrp_jpy"] or 0)
                if not jan and msrp <= 0:
                    continue
                ck, _, _, _ = canonicalize_title(str(k["name"]), grade_hint=str(k["grade"] or ""))
                if ck:
                    cur = conn.execute(
                        """
                        UPDATE gunpla_catalog
                        SET jan_code = CASE WHEN ? != '' THEN ? ELSE jan_code END,
                            msrp_jpy = CASE WHEN ? > 0 THEN ? ELSE msrp_jpy END
                        WHERE canonical_key = ?
                        """,
                        (jan if is_valid_ean13(jan) else "", jan if is_valid_ean13(jan) else "", msrp, msrp, ck),
                    )
                    updated += cur.rowcount

            # 2. Desde ofertas ya capturadas en market_offers (Plaza Japan / Hadouken / HLJ)
            for mo in conn.execute(
                "SELECT id, canonical_key, url, title, external_id, jan_code FROM market_offers WHERE is_valid = 1"
            ).fetchall():
                jan = str(mo["jan_code"] or "").strip() or extract_jan_code(
                    str(mo["url"] or ""), str(mo["title"] or ""), str(mo["external_id"] or "")
                )
                if not jan or not is_valid_ean13(jan):
                    continue
                if not mo["jan_code"]:
                    conn.execute("UPDATE market_offers SET jan_code = ? WHERE id = ?", (jan, int(mo["id"])))
                pno = extract_bandai_part_no(str(mo["title"] or ""), str(mo["url"] or ""))
                if pno:
                    cur = conn.execute(
                        "UPDATE gunpla_catalog SET jan_code = ? WHERE part_no = ? AND jan_code = ''",
                        (jan, pno),
                    )
                    if cur.rowcount > 0:
                        updated += cur.rowcount
                        continue
                ck = str(mo["canonical_key"] or "")
                if ck:
                    cur = conn.execute(
                        "UPDATE gunpla_catalog SET jan_code = ? WHERE canonical_key = ? AND jan_code = ''",
                        (jan, ck),
                    )
                    updated += cur.rowcount
        return updated

    def search(self, query: str, limit: int = 12) -> list[dict[str, Any]]:
        """Búsqueda instantánea local sobre los 2.779 kits oficiales por nombre EN/JP, partNo o JAN."""
        q = " ".join(str(query or "").strip().split())
        if not q:
            return []

        q_digits = re.sub(r"[^0-9]", "", q)
        with self.db.connect() as conn:
            # Match exacto por JAN-13 o partNo de 7 dígitos
            if len(q_digits) == 13 and is_valid_ean13(q_digits):
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM gunpla_catalog WHERE jan_code = ? LIMIT ?",
                        (q_digits, limit),
                    ).fetchall()
                ]
                if rows:
                    return self._format_search_results(rows)
            if len(q_digits) == 7:
                rows = [
                    dict(r)
                    for r in conn.execute(
                        "SELECT * FROM gunpla_catalog WHERE part_no = ? LIMIT ?",
                        (q_digits, limit),
                    ).fetchall()
                ]
                if rows:
                    return self._format_search_results(rows)

            tokens = [t for t in re.split(r"[\s/\-()]+", q.lower()) if len(t) >= 2]
            if not tokens:
                tokens = [q.lower()]

            clauses = []
            params: list[Any] = []
            for tok in tokens[:6]:
                like = f"%{tok}%"
                clauses.append(
                    "(lower(name_en) LIKE ? OR lower(name_jp) LIKE ? OR lower(canonical_key) LIKE ? OR part_no LIKE ? OR jan_code LIKE ?)"
                )
                params.extend([like, like, like, like, like])

            sql = f"""
                SELECT * FROM gunpla_catalog
                WHERE {' AND '.join(clauses)}
                ORDER BY
                    CASE WHEN lower(name_en) LIKE ? THEN 0 ELSE 1 END,
                    CASE WHEN jan_code != '' THEN 0 ELSE 1 END,
                    COALESCE(mold_year, 0) DESC,
                    length(name_en) ASC
                LIMIT ?
            """
            params.append(f"%{q.lower()}%")
            params.append(max(1, min(int(limit), 30)))
            rows = [dict(r) for r in conn.execute(sql, params).fetchall()]

        return self._format_search_results(rows)

    @staticmethod
    def _format_search_results(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
        out: list[dict[str, Any]] = []
        for r in rows:
            grade = str(r.get("grade") or "OTHER")
            scale = str(r.get("scale") or "N/A")
            name_en = str(r.get("name_en") or "")
            name_jp = str(r.get("name_jp") or "")
            # Construir query AR limpia (2-3 palabras núcleo sin escala ni grado)
            ar_clean = re.sub(
                r"\b(?:hguc|hgce|hg|rg|mgex|mgsd|mg|pg|eg|fm|sd|1/144|1/100|1/60|bandai|mobile\s+suit)\b",
                " ",
                name_en,
                flags=re.I,
            )
            ar_clean = " ".join(ar_clean.split()).strip(" -–—()")
            out.append(
                {
                    "id": int(r["id"]),
                    "source_id": str(r["source_id"]),
                    "part_no": str(r.get("part_no") or ""),
                    "jan_code": str(r.get("jan_code") or ""),
                    "canonical_key": str(r.get("canonical_key") or ""),
                    "name_en": name_en,
                    "name_jp": name_jp,
                    "grade": grade,
                    "scale": scale,
                    "mold_year": r.get("mold_year"),
                    "msrp_jpy": int(r.get("msrp_jpy") or 0),
                    "series": str(r.get("series") or ""),
                    "release_date": str(r.get("release_date") or ""),
                    "box_tier": guess_box_tier(grade, name_en),
                    "query_ar": ar_clean[:50] or name_en[:50],
                }
            )
        return out
