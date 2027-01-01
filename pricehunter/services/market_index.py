"""Índice global de mercado (Catálogo Histórico Unificado) con canonicalización anti-duplicados y delta-snapshots."""

from __future__ import annotations

import json
import logging
import re
import unicodedata
from datetime import datetime, timedelta, timezone
from typing import Any

from pricehunter.connectors.ar_stores import MercadoLibreARConnector
from pricehunter.db.database import Database, utcnow_iso
from pricehunter.db.models import RawListing
from pricehunter.services.bandai_msrp import extract_jan_code, is_valid_ean13

logger = logging.getLogger(__name__)

# Sub-grados y líneas normalizados a su grado canónico
_GRADE_PATTERNS: tuple[tuple[str, str, re.Pattern[str]], ...] = (
    ("PG", "1/60", re.compile(r"\b(?:pg|perfect\s+grade|pgu)\b", re.I)),
    ("MGEX", "1/100", re.compile(r"\bmgex\b", re.I)),
    ("MGSD", "N/A", re.compile(r"\bmgsd\b", re.I)),
    ("MG", "1/100", re.compile(r"\b(?:mg|master\s+grade)\b", re.I)),
    ("FM", "1/100", re.compile(r"\b(?:fm|full\s+mechanics|re/100|re\s*1/100)\b", re.I)),
    ("RG", "1/144", re.compile(r"\b(?:rg|real\s+grade)\b", re.I)),
    (
        "HG",
        "1/144",
        re.compile(
            r"\b(?:hguc|hgce|hgcc|hgac|hgi-?bo|hgage|hgrc|hggb|hgpg|hgbc|hgseed|hg00|hgtwfm|hgwfm|hgbf|hgbd(?::r)?|hgbdr|hggq|hgfc|hgaw|hgx|hg|high\s+grade)\b",
            re.I,
        ),
    ),
    ("EG", "1/144", re.compile(r"\b(?:eg|entry\s+grade)\b", re.I)),
    ("FG", "1/144", re.compile(r"\b(?:fg|first\s+grade)\b", re.I)),
    ("SD", "N/A", re.compile(r"\b(?:sdex|sdcs|sdw|bb\s*senshi|sd)\b", re.I)),
    ("30MM", "1/144", re.compile(r"\b(?:30mm|30ms|30mf)\b", re.I)),
    ("PLAIOBOT", "N/A", re.compile(r"\bplaiobot\b", re.I)),
    ("MODEROID", "N/A", re.compile(r"\bmoderoid\b", re.I)),
    ("HMM", "1/72", re.compile(r"\bhmm\b", re.I)),
)

# Subtítulos de series que algunos vendedores ponen y otros omiten
_SERIES_SUBTITLE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\bendless\s+waltz\b", re.I), " ew "),
    (re.compile(r"\bthe\s+witch\s+from\s+mercury\b", re.I), " "),
    (re.compile(r"\bwitch\s+from\s+mercury\b", re.I), " "),
    (re.compile(r"\biron[\s\-]+blooded\s+orphans\b", re.I), " "),
    (re.compile(r"\bseed\s+freedom\b", re.I), " "),
    (re.compile(r"\bseed\s+destiny\b", re.I), " "),
    (re.compile(r"\bgundam\s+seed\b", re.I), " "),
    (re.compile(r"\bgundam\s+wing\b", re.I), " "),
    (re.compile(r"\bchar['’]?s\s+counterattack\b", re.I), " "),
    (re.compile(r"\bmobile\s+suit\s+gundam\b", re.I), " "),
    (re.compile(r"\bmobile\s+suit\b", re.I), " "),
    (re.compile(r"\bcolor[\s\-]+coded\b", re.I), " "),
    (re.compile(r"\bplastic\s+model(?:\s+kit)?\b", re.I), " "),
    (re.compile(r"\bmodel\s+kit\b", re.I), " "),
    (re.compile(r"\bpara\s+armar\b", re.I), " "),
    (re.compile(r"\bsin\s+armar\b", re.I), " "),
    (re.compile(r"\bpremium\s+bandai\b", re.I), " p-bandai "),
    (re.compile(r"\bhi[\s\-]+nu\b", re.I), " hi-nu "),
    (re.compile(r"\bex[\s\-]+standard\b", re.I), " ex-standard "),
    (re.compile(r"\boo(?=\s+(?:raiser|gundam|qan))\b", re.I), " 00 "),
    (re.compile(r"\b1[\-:/](?:144|100|60|72|48)\b", re.I), " "),
    (re.compile(r"\b\d+\s*cm\b", re.I), " "),
    (re.compile(r"\bver\.?\s*ka\b", re.I), " verka "),
    (re.compile(r"\b(?:ver\.?\s*)?2\.0\b", re.I), " ver20 "),
    (re.compile(r"\b(?:ver\.?\s*)?1\.5\b", re.I), " ver15 "),
    (re.compile(r"\b(?:ver\.?\s*)?3\.0\b", re.I), " ver30 "),
    (re.compile(r"\bzaku\s+2\b", re.I), " zaku ii "),
    (re.compile(r"\b\d+\+\s*notation\b", re.I), " "),
    (re.compile(r"\bside[\s\-]*f\b", re.I), " fukuoka "),
)

_FILLER_TOKENS = {
    "bandai", "spirits", "spirit", "bandaispirits", "namco", "hobby", "gunpla", "gundam", "gudam", "model", "kit",
    "plamo", "plastic", "maqueta", "figura", "figuras", "figur", "muneco", "juguete", "piezas",
    "original", "nuevo", "nueva", "japon", "jap", "jp", "japan", "importado", "sellado",
    "envio", "gratis", "stock", "disponible", "coleccion", "coleccionable", "collection",
    "unbuilt", "new", "scale", "escala", "action", "figure", "ver", "version", "modelo",
    "estandar", "standard", "edicion", "edition", "exclusiva", "exclusivo",
    "exclusive", "limited", "limitada", "limitado", "molde", "moderno", "revive",
    "3l", "notation", "indicated", "0083", "uc", "nt",
    "hg", "hguc", "hgce", "hgcc", "hgac", "hgibo", "hgi-bo", "hgage", "hgrc", "hggb", "hgpg", "hgbc",
    "hgseed", "hg00", "hgtwfm", "hgwfm", "hgbf", "hgbd", "hgbdr", "hggq", "hgfc", "hgaw", "rg", "mg", "mgex", "mgsd", "pg", "pgu",
    "sd", "sdex", "sdcs", "eg", "fg", "fm", "re", "high", "real", "master",
    "perfect", "entry", "first", "full", "mechanics", "grade", "super", "deformed",
    "1/144", "1/100", "1/60", "1/72", "1:144", "1:100", "1:60", "144", "100", "60",
    "de", "la", "el", "en", "con", "para", "del", "the", "of", "and", "set",
    "sentinel", "good", "smile", "kotobukiya", "tamiya", "hasegawa", "aoshima",
    "plaiobot", "moderoid", "hmm", "no", "num", "n",
    # Romanización japonesa de subtítulos de series (Solaris JP) y relleno ES
    "kidou", "senshi", "butouden", "shin", "shinseiki", "senki", "suisei", "majo",
    "tekketsu", "orphans", "naka", "pocket", "sensou", "accion",
}

# Suits de Gundam Wing cuyos moldes MG/RG/PG retail son únicamente diseño EW (algunos vendedores ponen "EW" y otros lo omiten).
# NO incluye Wing / Wing Zero porque sí tienen versiones TV vs EW completamente distintas.
_EW_ONLY_SUITS = {"epyon", "deathscythe", "heavyarms", "sandrock", "shenlong", "tallgeese", "altron", "nataku"}

# Códigos de catálogo puros (ej. oz-13ms, xxxg-01h, xvx-016, asw-g-08, msn-04) que pueden omitirse si el nombre está presente.
# NO incluye códigos con sufijos de variante especial como msn-04ff (ff) o rx-78-2 cuando no hay otro nombre.
_GENERIC_MODEL_CODE_RE = re.compile(
    r"^(?:oz|xxxg|xvx|asw|zgmf|stts|gn|gnr|gnt|gat|zgm|rms|rgm|amx|msz|rx|ms|msm|msn|ymx|gf13|gny|cb|svms|eb|v08|edm|md|cfp|gnx|rge|age|xvm|agx|fa|lm|rtx|tx|wd|mbf|rb|gx)[\-]?[a-z0-9\-]*\d[a-z0-9\-]*$",
    re.I,
)
_VARIANT_CODE_KEEP_RE = re.compile(r"(?:04ff|93ff|ff$|f91|rx-78|ms-06[sc]?$|gp0\d)", re.I)

# Descarte rápido de accesorios/herramientas/figuras prearmadas/bootlegs que no son model kits oficiales
_NOISE_PATTERNS = (
    "decal", "calcoman", "water slide", "水転写", "action base", "stand base",
    "nipper", "alicate", "pinza", "gundam marker", "marcador", "pintura",
    "tamiya cement", "pegamento", "panel line", "lija", "pincel", "cutter",
    "metal parts", "etching", "エッチング", "led unit", "solo caja", "manual",
    "alternativo", "generico", "imitacion", "bootleg", "daban", "tipo bandai",
    "estilo bandai", "sin caja", "replica", "gao gao", "dragon momoko",
    "robot damashii", "robot spirits", "metal robot", "metal build", "gundam universe", "gundam infinity",
    "fix figuration", "g.f.f.m.c", "hcm pro", "nxedge", "chogokin",
    "gashapon", "tamashii nations", "s.h.figuarts", "figuarts", "banpresto",
    "vibration stars", "warhammer", "games workshop", "funko", "nendoroid",
    "figma", "pop up parade", "expansion parts", "expansion set", "option parts",
    "effect parts", "effect set", "builders parts", "manipulators", "hdm-", "lotecito",
    "gundam weapons", "hobby japan", "model graphix",
    "改造パーツ", "改造キット", "3dプリント", "ガレージキット", "レジンキット",
    "互換品", "海外製", "海外他社製", "本体無し", "本体なし",
    "武器セット", "拡張セット", "拡張パーツ", "ledユニット", "発光ユニット", "デカール",
)

_CJK_RE = re.compile(r"[\u3040-\u30ff\u4e00-\u9fff]")


def has_cjk(text: str) -> bool:
    return bool(_CJK_RE.search(str(text or "")))

_EDITION_GUARD_TOKENS = (
    "clear color", "solid clear", "mechanical clear", "special coating",
    "titanium finish", "cross contrast", "ichiban kuji", "ichibankuji",
    "effect set", "fin funnel effect", "hws", "rx-93ff", "msn-04ff", "side-f",
)


def _strip_accents(text: str) -> str:
    return unicodedata.normalize("NFKD", str(text or "")).encode("ascii", "ignore").decode("ascii")


def is_accessory_or_tool(title: str) -> bool:
    low = _strip_accents(title).lower()
    raw_low = (title or "").lower()
    return any(w in low or w in raw_low for w in _NOISE_PATTERNS)


# Siglas y tokens que deben conservar mayúsculas / formato oficial en el nombre estandarizado
_UPPERCASE_TOKENS = {
    "gm", "ew", "uc", "ms", "msv", "gto", "nt", "cca", "ibo", "wfm", "hws", "fa",
    "zz", "f91", "gp01", "gp02", "gp03", "gp04", "ex", "sd", "sdcs", "sdex", "mgsd",
    "mgex", "hg", "rg", "mg", "pg", "eg", "fg", "fm", "ii", "iii", "iv", "vi", "vii",
    "viii", "ix", "xi", "xii", "mk", "mk-ii", "mk-iii", "rx", "z", "x", "v", "g",
    "30mm", "30ms", "30mf", "hmm", "eva", "ac",
}
_SPECIAL_CASE_TOKENS = {
    "verka": "Ver.Ka",
    "ver.ka": "Ver.Ka",
    "ver20": "Ver. 2.0",
    "ver.2.0": "Ver. 2.0",
    "2.0": "2.0",
    "ver15": "Ver. 1.5",
    "ver.1.5": "Ver. 1.5",
    "ver30": "Ver. 3.0",
    "ver.3.0": "Ver. 3.0",
    "ex-standard": "EX-Standard",
    "hi-nu": "Hi-Nu",
    "hi-v": "Hi-Nu",
    "shi-ve.a": "Shi-ve.A",
    "rud-ro.a": "Rud-ro.A",
    "cal-re.a": "Cal-re.A",
    "gquuuuuux": "GQuuuuuuX",
    "mk-ii": "Mk-II",
    "mk-iii": "Mk-III",
    "mkii": "Mk-II",
    "p-bandai": "P-Bandai",
}

_DISPLAY_NOISE_PATTERNS: tuple[tuple[re.Pattern[str], str], ...] = (
    (re.compile(r"\(\s*\d{6,8}\s*\)", re.I), " "),
    (re.compile(r"\(\s*3l\s*\)", re.I), " "),
    (re.compile(r"\b\d+\+\s*notation\b", re.I), " "),
    (re.compile(r"(?:^|\s)(?:#|no\.?\s*)\d{1,3}\b\s*[-–:|]?", re.I), " "),
    (re.compile(r"(?<!p-)\b(?:bandai\s+spirits|bandai\s+namco|bandai\s+hobby|bandai)\b", re.I), " "),
    (re.compile(r"\b(?:mobile\s+suit\s+gundam|mobile\s+suit)\b", re.I), " "),
    (re.compile(r"\b(?:shin\s+)?kidou\s+(?:senshi|senki|shinseiki|butouden)\s+(?:g\s+)?gundam\b", re.I), " "),
    (re.compile(r"\b(?:suisei\s+no\s+majo|tekketsu\s+no\s+orphans|pocket\s+no\s+naka\s+no\s+sensou)\b", re.I), " "),
    (re.compile(r"\b(?:figura\s+de\s+acci[oó]n|de\s+acci[oó]n)\b", re.I), " "),
    (re.compile(r"\b(?:the\s+)?witch\s+from\s+mercury\b", re.I), " "),
    (re.compile(r"\biron[\s\-]+blooded\s+orphans\b", re.I), " "),
    (re.compile(r"\b(?:gundam\s+)?seed\s+freedom\b", re.I), " "),
    (re.compile(r"\b(?:gundam\s+)?seed\s+destiny\b", re.I), " "),
    (re.compile(r"\bgundam\s+seed\b", re.I), " "),
    (re.compile(r"\bgundam\s+wing\b", re.I), " "),
    (re.compile(r"\bchar['’]?s\s+counterattack\b", re.I), " "),
    (re.compile(r"\bendless\s+waltz\b", re.I), " EW "),
    (re.compile(r"\b(?:color[\s\-]+(?:coded|separated)|plastic\s+model(?:\s+kits?)?|model\s+kits?|action\s+figures?)\b", re.I), " "),
    (re.compile(r"\b(?:gunpla|plamo|maqueta|figuras?|muneco|para\s+armar|sin\s+armar|original|nuevo|nueva|importado|disponible|en\s+stock|scale|escala|kits?)\b", re.I), " "),
    (re.compile(r"\b1\s*[:/]\s*(?:144|100|60|72|48)\b", re.I), " "),
    (
        re.compile(
            r"\b(?:hguc|hgce|hgcc|hgac|hgi-?bo|hgage|hgrc|hggb|hgpg|hgbc|hgseed|hg00|hgtwfm|hgwfm|hgbf|hgbd(?::r)?|hgbdr|hggq|hgfc|hgaw|hgx|hg|high\s+grade|"
            r"rg|real\s+grade|mgex|mgsd|mg|master\s+grade|pgu|pg|perfect\s+grade|"
            r"full\s+mechanics|fm|entry\s+grade|eg|first\s+grade|fg|sdex|sdcs|sdw|sd)\b",
            re.I,
        ),
        " ",
    ),
    (re.compile(r"\bver\.?\s*ka\b", re.I), " Ver.Ka "),
    (re.compile(r"\b(?:ver\.?\s*)?2\.0\b", re.I), " Ver. 2.0 "),
    (re.compile(r"\b(?:ver\.?\s*)?1\.5\b", re.I), " Ver. 1.5 "),
    (re.compile(r"\b(?:ver\.?\s*)?3\.0\b", re.I), " Ver. 3.0 "),
    (re.compile(r"\bver\.?(?=\s*$)", re.I), " "),
    (re.compile(r"\bex[\s\-]+standard\b", re.I), " EX-Standard "),
)


def extract_grade_and_scale(title: str) -> tuple[str, str]:
    raw = str(title or "")
    m_sc = re.search(r"\b1\s*[:/]\s*(144|100|60|72|48)\b", raw)
    explicit_scale = f"1/{m_sc.group(1)}" if m_sc else ""

    matches: list[tuple[str, str, str]] = []
    for g_code, def_scale, pat in _GRADE_PATTERNS:
        m = pat.search(raw)
        if m:
            matches.append((g_code, def_scale, m.group(0).lower()))

    if not matches:
        return "OTHER", explicit_scale or "N/A"

    # Si aparecen grados contradictorios (ej. typo de tienda "BANDAI MG 1/144 HGUC GM SNIPER II"),
    # priorizar el grado físicamente compatible con la escala explícita (1/144 -> HG/RG/EG, 1/100 -> MG/FM)
    # y sub-grados específicos (HGUC/HGCE/MGEX/MGSD) sobre siglas genéricas sueltas.
    chosen_grade, chosen_scale = matches[0][0], matches[0][1]
    if len(matches) > 1:
        specific_subgrades = {
            "hguc", "hgce", "hgcc", "hgac", "hgibo", "hgi-bo", "hgage", "hgrc", "hggb",
            "hgpg", "hgbc", "hgseed", "hg00", "hgtwfm", "hgwfm", "hgbf", "hgbd", "hgbd:r",
            "hgbdr", "hggq", "mgex", "mgsd", "sdcs", "sdex", "pgu",
        }

        def _rank(item: tuple[str, str, str]) -> tuple[int, int]:
            g_c, d_sc, tok = item
            scale_ok = 1 if (explicit_scale and d_sc == explicit_scale) else 0
            is_spec = 1 if tok in specific_subgrades else 0
            return (scale_ok, is_spec)

        best = max(matches, key=_rank)
        chosen_grade, chosen_scale = best[0], best[1]

    final_scale = explicit_scale or chosen_scale or "N/A"
    return chosen_grade or "OTHER", final_scale


def _format_gunpla_word(word: str) -> str:
    clean = word.strip()
    if not clean:
        return ""
    # Conservar signos envolventes como paréntesis o corchetes
    lead = ""
    trail = ""
    while clean and clean[0] in "([\"'":
        lead += clean[0]
        clean = clean[1:]
    while clean and clean[-1] in ")]\"',:;!?.":
        trail = clean[-1] + trail
        clean = clean[:-1]
    if not clean:
        return lead + trail

    low = clean.lower()
    if low in _SPECIAL_CASE_TOKENS:
        return f"{lead}{_SPECIAL_CASE_TOKENS[low]}{trail}"
    if low in _UPPERCASE_TOKENS:
        return f"{lead}{clean.upper()}{trail}"
    # Códigos alfanuméricos tipo RX-78-2, RX-79G, MSN-04, ASW-G-08, ZGMF-X10A, MS-06S
    if re.match(r"^[a-z]{1,4}\-?[0-9][a-z0-9\-]*$", low) or (
        "-" in clean and any(ch.isdigit() for ch in clean)
    ):
        return f"{lead}{clean.upper()}{trail}"
    # Mantener guiones con capitalización por segmento (ej. "Hi-Nu", "Strike-Freedom", "Beguir-Pente")
    if "-" in clean:
        parts = [_format_gunpla_word(p) for p in clean.split("-")]
        return f"{lead}{'-'.join(parts)}{trail}"
    # Palabra normal
    return f"{lead}{clean[0].upper()}{clean[1:].lower()}{trail}"


def standardize_display_name(raw_title: str, grade: str, scale: str) -> str:
    """Estandariza el título de tienda al formato uniforme '[GRADO] [ESCALA] [Nombre limpio]' (0 tokens IA)."""
    raw = " ".join(str(raw_title or "").strip().split())
    if not raw:
        return ""

    # Si el título es mayormente japonés/CJK sin suficientes caracteres latinos, limpiar mínimo y devolver
    latin_chars = len(re.findall(r"[A-Za-z]", raw))
    cjk_chars = len(re.findall(r"[\u3040-\u30ff\u4e00-\u9fff]", raw))
    if cjk_chars > 4 and latin_chars < 4:
        prefix = f"{grade} {scale}" if grade != "OTHER" and scale != "N/A" else (grade if grade != "OTHER" else "")
        return f"{prefix} {raw}".strip()[:120]

    body = raw
    for pat, repl in _DISPLAY_NOISE_PATTERNS:
        body = pat.sub(repl, body)
    # Limpiar puntuación huérfana y espacios múltiples
    body = re.sub(r"[\|\·/]+", " ", body)
    body = re.sub(r"\s*[-–—]+\s*(?=$|\s*[-–—])", " ", body)
    body = re.sub(r"(?:^|\s)[-–—]+\s+", " ", body)
    body = re.sub(r"\(\s*\)", " ", body)
    body = re.sub(r"\s{2,}", " ", body).strip(" -–—,:;·|/")

    # Formatear palabra por palabra y quitar duplicados consecutivos (ej. "Gundam Gundam")
    formatted_words: list[str] = []
    for w in body.split():
        fw = _format_gunpla_word(w)
        if not fw:
            continue
        if formatted_words and formatted_words[-1].lower() == fw.lower():
            continue
        formatted_words.append(fw)

    # Si "Gundam" aparece repetido en el título (ej. "Gundam EX-Standard RX-78-2 Gundam"), quitar el primero redundante
    gundam_idxs = [idx for idx, w in enumerate(formatted_words) if w.lower() == "gundam"]
    if len(gundam_idxs) > 1 and gundam_idxs[0] == 0:
        formatted_words.pop(0)

    clean_body = " ".join(formatted_words).strip(" -–—,:;·|/")
    if len(clean_body) < 2:
        clean_body = raw

    if grade and grade != "OTHER":
        prefix = f"{grade} {scale}" if (scale and scale != "N/A") else grade
        # Evitar repetir el grado si ya quedó al inicio
        if not clean_body.lower().startswith(grade.lower() + " "):
            return f"{prefix} {clean_body}".strip()[:120]
    return clean_body[:120]


def canonicalize_title(title: str, *, grade_hint: str = "") -> tuple[str, str, str, str]:
    """Genera (canonical_key, canonical_name, grade, scale) determinístico para agrupar el mismo kit entre tiendas."""
    raw = " ".join(str(title or "").strip().split())
    grade, scale = extract_grade_and_scale(raw)
    if grade == "OTHER" and grade_hint and grade_hint.upper() != "OTHER":
        grade = grade_hint.upper()

    # Normalizar letra griega ν/Ν (RG Hi-Ν / RX-93 ν Gundam) y apóstrofes tipográficos antes de pasar a ASCII
    pre = (
        raw.replace("Hi-ν", "Hi-Nu")
        .replace("Hi-Ν", "Hi-Nu")
        .replace("hi-ν", "hi-nu")
        .replace("ν", " nu ")
        .replace("Ν", " nu ")
        .replace("’", "'")
        .replace("‘", "'")
        .replace("´", "'")
    )
    work = _strip_accents(pre)
    # Quitar SKUs Bandai de 6-7 dígitos (2655094, 5065588), números de índice (#38, No. 234) y años entre paréntesis
    work = re.sub(r"\b(?:2\d{6}|50\d{5}|\d{6,8})\b", " ", work)
    work = re.sub(r"(?:#|no\.?\s*)\d{1,3}\b", " ", work, flags=re.I)
    work = re.sub(r"\(\s*(?:19|20)\d{2}\s*\)", " ", work)

    for pat, repl in _SERIES_SUBTITLE_PATTERNS:
        work = pat.sub(repl, work)

    # Quitar posesivos ('s) tras limpiar subtítulos como "Char's Counterattack" para que "Char’s" == "Char's" == "Char"
    work = re.sub(r"['`]s\b", " ", work, flags=re.I)

    # Normalizar caracteres manteniendo guiones dentro de códigos (ej. rx-78-2, msn-04ff)
    work = re.sub(r"[^a-zA-Z0-9\-]+", " ", work.lower())
    raw_tokens = [t.strip("-") for t in work.split() if t.strip("-")]

    # Filtrar tokens genéricos / ruido (conservar "00" porque identifica a 00 Gundam / 00 Raiser)
    meaningful: list[str] = []
    seen_tok: set[str] = set()
    for tok in raw_tokens:
        if tok in _FILLER_TOKENS:
            continue
        if tok.isdigit() and len(tok) <= 3 and tok != "00":
            continue
        if len(tok) == 1 and tok not in ("v", "x", "z", "f", "g"):
            continue
        if tok not in seen_tok:
            seen_tok.add(tok)
            meaningful.append(tok)

    # Normalizar "V Gundam RX-93" (sin ff) -> "nu" para fusionar "EG 1/144 V Gundam RX-93" con "EG 1/144 Nu Gundam"
    if "rx-93" in meaningful and "v" in meaningful and "nu" not in meaningful and "hi-nu" not in meaningful:
        meaningful = ["nu" if t == "v" else t for t in meaningful]

    # Separar códigos de catálogo genéricos vs palabras de nombre del Mobile Suit
    non_code_words = [t for t in meaningful if not _GENERIC_MODEL_CODE_RE.match(t)]
    if non_code_words:
        # Si ya hay nombre propio (ej. "epyon", "sazabi", "heavyarms", "aerial"), quitar prefijos redundantes como oz-13ms/msn-04
        # pero conservar códigos con variante especial (msn-04ff, f91, etc.)
        kept = [
            t for t in meaningful
            if (not _GENERIC_MODEL_CODE_RE.match(t)) or bool(_VARIANT_CODE_KEEP_RE.search(t))
        ]
        # Si ya figura "char" + "zaku", quitar código redundante ms-06s para unir "MS-06S Char's Zaku II" y "Char's Zaku II"
        if "char" in kept and "zaku" in kept and "ms-06s" in kept:
            kept = [t for t in kept if t != "ms-06s"]
    else:
        kept = meaningful

    # Si no quedaron tokens latinos (ej. título 100% en japonés sin identidad previa), usar tokens JP limpios
    if not kept:
        clean_jp = re.sub(
            r"【[^】]{1,20}】|送料無料|即決|新品未開封品?|新品未組立品?|新品未使用|未組立品?|未開封|ガンプラ|プラモデル|バンダイスピリッツ|バンダイナムコ|機動戦士ガンダム",
            " ",
            raw,
        )
        clean_jp = re.sub(r"(?:^|\s)(?:新品|バンダイ|ガンダム)(?=\s|$)", " ", clean_jp)
        clean_jp = re.sub(r"\s{2,}", " ", clean_jp).strip(" -–—,:;·|/")
        jp_chunks = re.findall(r"[\u3040-\u30ff\u4e00-\u9fffー]+", clean_jp or raw)
        jp_stop = {
            "ガンプラ", "ガンダム", "バンダイ", "バンダイナムコ", "バンダイスピリッツ",
            "プラモデル", "プラモ", "未組立", "未組立品", "新品", "未開封", "新品未開封",
            "新品未組立", "新品未使用", "機動戦士", "機動戦士ガンダム", "送料無料", "即決",
            "中古", "訳あり", "スケール",
        }
        jp_clean = sorted({c for c in jp_chunks if len(c) >= 2 and c not in jp_stop})
        if jp_clean:
            key = f"{grade.lower()}|jp|{'|'.join(jp_clean[:4])}"
            return key, (clean_jp or raw)[:120], grade, scale
        fallback = re.sub(r"[^a-z0-9]+", "-", _strip_accents(raw).lower()).strip("-")[:60] or "unknown"
        return f"{grade.lower()}|{fallback}", (clean_jp or raw)[:120], grade, scale

    # En suits de Wing donde el único molde MG/RG/PG es diseño EW (Epyon, Deathscythe, Tallgeese, etc.),
    # quitar el token redundante "ew" para que "MG Gundam Epyon EW Ver." y "MG Gundam Epyon" se fusionen en una sola fila.
    if grade in ("MG", "RG", "PG") and "ew" in kept and "wing" not in kept and any(s in kept for s in _EW_ONLY_SUITS):
        kept = [t for t in kept if t != "ew"]

    # En Gundam 00, "00" a veces aparece como nombre de serie junto a otro MS distinto (ej. "RG Exia Gundam 00").
    # Conservar "00" cuando es el propio 00 Gundam / 00 Raiser / 00 Qan[T] / 00 Diver / 00 Sky / SD 00 EX-Standard.
    _00_OWN_TOKENS = {"raiser", "qan", "qant", "seven", "sword", "xn", "sky", "diver", "command", "ex-standard"}
    if "00" in kept and len(kept) >= 2 and not any(t in _00_OWN_TOKENS for t in kept):
        kept = [t for t in kept if t != "00"]

    # Orden alfabético estable: "RG Gundam Epyon" == "Epyon RG 1/144 Bandai" -> "rg|epyon"
    sorted_tokens = sorted(kept)[:6]
    key = f"{grade.lower()}|{'|'.join(sorted_tokens)}"

    # Construir nombre estandarizado uniforme '[GRADO] [ESCALA] [Nombre limpio]'
    clean_display = standardize_display_name(raw, grade, scale)
    if len(clean_display) < 4:
        clean_display = raw
    return key, clean_display[:120], grade, scale


class MarketIndexService:
    """Persiste el catálogo histórico unificado de todas las tiendas (0 tokens IA, solo delta-snapshots)."""

    def __init__(self, db: Database) -> None:
        self.db = db

    @staticmethod
    def _to_ars_base(price_original: float, currency: str, fx: dict[str, Any]) -> float:
        cur = str(currency or "ARS").upper()
        if cur == "ARS":
            return round(float(price_original), 2)
        ars_per_usd = float(fx.get("ars_per_usd_mep") or 1200.0)
        if cur == "USD":
            return round(float(price_original) * ars_per_usd, 2)
        jpy_per_usd = float(fx.get("jpy_per_usd") or 152.0)
        ars_per_jpy = float(fx.get("ars_per_jpy_mep") or (ars_per_usd / jpy_per_usd))
        return round(float(price_original) * ars_per_jpy, 2)

    def ingest_store_items(
        self,
        store: dict[str, Any],
        items: list[RawListing],
        *,
        fx: dict[str, Any] | None = None,
        is_complete_catalog: bool = False,
    ) -> dict[str, int]:
        """Guarda/actualiza todos los ítems de una tienda en market_offers + delta-snapshots en market_price_history."""
        if not items:
            return {"upserted": 0, "snapshots": 0}

        fx_eff = fx or self.db.get_latest_fx()
        store_id = int(store["id"])
        store_slug = str(store["slug"])
        now = utcnow_iso()

        with self.db.connect() as conn:
            # Cargar identidades conocidas para esta tienda (Tier 1)
            ident_rows = conn.execute(
                """
                SELECT external_id, identified_name, identified_grade, is_authentic_official, condition
                FROM listing_identities
                WHERE store_slug = ?
                """,
                (store_slug,),
            ).fetchall()
            ident_by_ext = {str(r["external_id"]): dict(r) for r in ident_rows}

            # Cargar kits activos de Watchlist para vincular títulos JP/EN/AR al mismo canonical_key (Tier 2)
            wl_kits = [dict(r) for r in conn.execute("SELECT id, name, grade, scale, msrp_jpy, jan_code, queries_jp, queries_en, queries_ar, required_keywords, excluded_keywords FROM kits").fetchall()]
            wl_canonical: list[tuple[dict[str, Any], str, str, str, str]] = []
            for k in wl_kits:
                ck, _, cg, cs = canonicalize_title(str(k["name"]), grade_hint=str(k.get("grade") or ""))
                wl_canonical.append((k, ck, str(k["name"]), cg, str(k.get("scale") or cs)))

            existing_rows = conn.execute(
                "SELECT id, external_id, price_ars_base, in_stock, canonical_key FROM market_offers WHERE store_id = ?",
                (store_id,),
            ).fetchall()
            existing_by_ext = {str(r["external_id"]): dict(r) for r in existing_rows}

            upserted = 0
            snapshots = 0
            seen_ext_ids: list[str] = []

            from pricehunter.services.catalog_service import CatalogService

            catalog_svc = CatalogService(self.db)
            catalog_res = catalog_svc.load_resolver()
            jans_to_enrich: list[tuple[str, str, str]] = []

            for item in items:
                if not item.title or item.price_original <= 0:
                    continue
                ext_id = str(item.external_id)
                seen_ext_ids.append(ext_id)
                ars_base = self._to_ars_base(item.price_original, item.currency, fx_eff)
                item_jan = extract_jan_code(item.url, item.title, ext_id)

                ident = ident_by_ext.get(ext_id)
                from pricehunter.services.ai_classifier import detect_multipack

                is_valid = (not is_accessory_or_tool(item.title)) and (not detect_multipack(item.title))

                # Tier 1: identidad confirmada por Gemini (texto o Visión)
                if ident is not None:
                    ident_valid = bool(ident["is_authentic_official"]) and ident["condition"] not in (
                        "built",
                        "junk_parts",
                        "accessory_only",
                    )
                    if not ident_valid:
                        is_valid = False
                    ident_name = str(ident.get("identified_name") or "").strip()
                    ident_grade = str(ident.get("identified_grade") or "").strip()
                    if ident_name:
                        ck, _, grade, scale = canonicalize_title(ident_name, grade_hint=ident_grade)
                        cname = ident_name
                    else:
                        ck, cname, grade, scale = canonicalize_title(item.title)
                else:
                    # Tier 2: si coincide claramente con un kit de Watchlist (exigiendo coincidencia de grado para no mezclar OTHER/figuras)
                    item_grade_raw, _ = extract_grade_and_scale(item.title)
                    matched_wl = None
                    if is_valid and item.in_stock:
                        low_t = _strip_accents(item.title).lower()
                        raw_t_low = item.title.lower()
                        for wk, wck, wname, wgrade, wscale in wl_canonical:
                            # Si el kit de Watchlist tiene grado concreto (RG/MG/HG), NO absorber ítems sin grado ("OTHER")
                            if wgrade != "OTHER" and item_grade_raw != wgrade:
                                continue
                            # No mezclar ediciones limitadas (Clear Color, Special Coating, Ichiban Kuji, HWS, RX-93ff) en el kit estándar
                            wname_low = _strip_accents(wname).lower()
                            if any(ed in low_t and ed not in wname_low for ed in _EDITION_GUARD_TOKENS):
                                continue
                            q_ar = ""
                            try:
                                qa_list = json.loads(wk.get("queries_ar") or "[]")
                                q_ar = qa_list[0] if qa_list else ""
                            except Exception:
                                pass
                            if MercadoLibreARConnector.match_catalog_for_kit([item], wk, query_ar=q_ar, max_results=1):
                                # Respetar excluded_keywords del kit (ej. no meter Special Coating / Clear Color en el kit estándar)
                                raw_excl = wk.get("excluded_keywords") or "[]"
                                try:
                                    excl_list = json.loads(raw_excl) if isinstance(raw_excl, str) else list(raw_excl)
                                except Exception:
                                    excl_list = []
                                if any(
                                    (ex_l := _strip_accents(str(ex)).lower().strip())
                                    and (ex_l in low_t or str(ex).lower().strip() in raw_t_low)
                                    for ex in excl_list
                                    if len(str(ex).strip()) >= 3
                                ):
                                    continue
                                # Piso anti-bootleg en ML AR: descartar si vale menos de 12x MSRP en yenes (ej. RG ¥3.500 < $42.000)
                                wk_msrp = int(wk.get("msrp_jpy") or 0)
                                if store_slug == "mercadolibre_ar" and wk_msrp >= 2000 and ars_base < wk_msrp * 12.0:
                                    is_valid = False
                                    break
                                matched_wl = (wck, wname, wgrade, wscale)
                                break
                    if matched_wl:
                        ck, cname, grade, scale = matched_wl
                    else:
                        # Tier 2.5: Catálogo maestro Bandai (partNo 7 dígitos, JAN-13, nameJp exacto o canonical_key — 0 IA)
                        cat_hit, _cat_src = (
                            catalog_res.resolve(item.title, url=item.url, external_id=ext_id, jan_code=item_jan)
                            if is_valid and not catalog_res.empty
                            else (None, "")
                        )
                        if cat_hit is not None:
                            ck = str(cat_hit["canonical_key"])
                            cname = str(cat_hit["name_en"])
                            grade = str(cat_hit["grade"] or "OTHER")
                            scale = str(cat_hit["scale"] or "N/A")
                            if not item_jan and cat_hit.get("jan_code"):
                                item_jan = str(cat_hit["jan_code"])
                            elif item_jan and not cat_hit.get("jan_code"):
                                jans_to_enrich.append((ck, str(cat_hit.get("part_no") or ""), item_jan))
                        else:
                            # Tier 3: normalizador determinístico Gunpla/Plamo (0 tokens IA)
                            ck, cname, grade, scale = canonicalize_title(item.title)
                        # Piso mínimo anti-bootleg en ML AR para grados RG/MG/PG sin kit en Watchlist
                        if store_slug == "mercadolibre_ar":
                            if grade == "RG" and ars_base < 55000:
                                is_valid = False
                            elif grade == "MG" and ars_base < 85000:
                                is_valid = False
                            elif grade == "PG" and ars_base < 180000:
                                is_valid = False

                if is_valid and item_jan and not catalog_res.empty:
                    cat_ck_hit = catalog_res.by_canonical.get(ck)
                    if cat_ck_hit and not cat_ck_hit.get("jan_code"):
                        jans_to_enrich.append((ck, str(cat_ck_hit.get("part_no") or ""), item_jan))

                prev = existing_by_ext.get(ext_id)
                price_changed = False
                stock_changed = False
                prev_price_to_store: float | None = None
                last_change_at: str | None = None

                if prev is not None:
                    old_price = float(prev["price_ars_base"])
                    old_stock = int(prev["in_stock"])
                    if old_price > 0 and abs(ars_base - old_price) / old_price >= 0.01:
                        price_changed = True
                        prev_price_to_store = old_price
                        last_change_at = now
                    if int(item.in_stock) != old_stock:
                        stock_changed = True

                conn.execute(
                    """
                    INSERT INTO market_offers (
                        store_id, external_id, canonical_key, canonical_name, grade, scale,
                        title, url, proxy_url, image_url, seller_name,
                        price_original, currency, price_ars_base, prev_price_ars,
                        in_stock, is_valid, jan_code, first_seen_at, last_seen_at, last_price_change_at
                    ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                    ON CONFLICT(store_id, external_id) DO UPDATE SET
                        canonical_key = excluded.canonical_key,
                        canonical_name = CASE
                            WHEN length(excluded.canonical_name) >= 4 THEN excluded.canonical_name
                            ELSE market_offers.canonical_name
                        END,
                        grade = CASE WHEN excluded.grade != 'OTHER' THEN excluded.grade ELSE market_offers.grade END,
                        scale = CASE WHEN excluded.scale != 'N/A' THEN excluded.scale ELSE market_offers.scale END,
                        title = excluded.title,
                        url = excluded.url,
                        proxy_url = excluded.proxy_url,
                        image_url = CASE WHEN excluded.image_url != '' THEN excluded.image_url ELSE market_offers.image_url END,
                        seller_name = excluded.seller_name,
                        price_original = excluded.price_original,
                        currency = excluded.currency,
                        price_ars_base = excluded.price_ars_base,
                        prev_price_ars = CASE WHEN excluded.prev_price_ars IS NOT NULL THEN excluded.prev_price_ars ELSE market_offers.prev_price_ars END,
                        in_stock = excluded.in_stock,
                        is_valid = excluded.is_valid,
                        jan_code = CASE WHEN excluded.jan_code != '' THEN excluded.jan_code ELSE market_offers.jan_code END,
                        last_seen_at = excluded.last_seen_at,
                        last_price_change_at = CASE WHEN excluded.last_price_change_at IS NOT NULL THEN excluded.last_price_change_at ELSE market_offers.last_price_change_at END
                    """,
                    (
                        store_id,
                        ext_id,
                        ck,
                        cname,
                        grade,
                        scale,
                        item.title[:220],
                        item.url,
                        item.proxy_url,
                        item.image_url,
                        item.seller_name,
                        item.price_original,
                        item.currency,
                        ars_base,
                        prev_price_to_store,
                        int(item.in_stock),
                        int(is_valid),
                        item_jan,
                        now,
                        now,
                        last_change_at,
                    ),
                )
                upserted += 1

                # Delta-snapshot: guardar historial SOLO si es nuevo, cambió precio >=1% o cambió stock
                if prev is None or price_changed or stock_changed:
                    offer_row = conn.execute(
                        "SELECT id FROM market_offers WHERE store_id = ? AND external_id = ?",
                        (store_id, ext_id),
                    ).fetchone()
                    if offer_row:
                        conn.execute(
                            """
                            INSERT INTO market_price_history (
                                offer_id, canonical_key, store_id, price_original, currency,
                                price_ars_base, in_stock, captured_at
                            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                            """,
                            (
                                int(offer_row["id"]),
                                ck,
                                store_id,
                                item.price_original,
                                item.currency,
                                ars_base,
                                int(item.in_stock),
                                now,
                            ),
                        )
                        snapshots += 1

            # Si fue un catálogo completo (ej. Gemu / WooCommerce / Gunpla AR), marcar faltantes como sin stock.
            # Si fue barrido parcial (ej. ML / Mandarake / Solaris), caducar ofertas no vistas hace >72h.
            if is_complete_catalog and seen_ext_ids:
                placeholders = ",".join("?" for _ in seen_ext_ids)
                conn.execute(
                    f"UPDATE market_offers SET in_stock = 0 WHERE store_id = ? AND in_stock = 1 AND external_id NOT IN ({placeholders})",
                    [store_id, *seen_ext_ids],
                )
            elif not is_complete_catalog and seen_ext_ids:
                cutoff = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat()
                conn.execute(
                    "UPDATE market_offers SET in_stock = 0 WHERE store_id = ? AND in_stock = 1 AND last_seen_at < ?",
                    (store_id, cutoff),
                )

        # Persistir JAN-13 descubiertos en el catálogo maestro (fuera del lock principal)
        for e_ck, e_pno, e_jan in jans_to_enrich:
            catalog_svc.enrich_entry(canonical_key=e_ck, part_no=e_pno, jan_code=e_jan)

        return {"upserted": upserted, "snapshots": snapshots}

    def relink_identity(
        self,
        store_slug: str,
        external_id: str,
        *,
        identified_name: str,
        identified_grade: str,
        is_valid: bool,
    ) -> int:
        """Re-vincula en market_offers una publicación ambigua apenas Gemini descubre qué kit real es (fusiona duplicados)."""
        from pricehunter.services.ai_classifier import detect_multipack

        with self.db.connect() as conn:
            st = conn.execute("SELECT id FROM stores WHERE slug = ?", (store_slug,)).fetchone()
            if not st:
                return 0
            store_id = int(st["id"])
            offer = conn.execute(
                "SELECT id, title FROM market_offers WHERE store_id = ? AND external_id = ?",
                (store_id, external_id),
            ).fetchone()
            if not offer:
                return 0
            raw_title = str(offer["title"] or "")
            eff_valid = (
                bool(is_valid)
                and (not is_accessory_or_tool(identified_name))
                and (not is_accessory_or_tool(raw_title))
                and (not detect_multipack(raw_title))
            )
            if not eff_valid:
                cur = conn.execute(
                    "UPDATE market_offers SET is_valid = 0 WHERE id = ?",
                    (int(offer["id"]),),
                )
                return cur.rowcount
            if not identified_name:
                return 0
            ck, _, grade, scale = canonicalize_title(identified_name, grade_hint=identified_grade)
            cur = conn.execute(
                """
                UPDATE market_offers
                SET canonical_key = ?, canonical_name = ?, grade = ?, scale = ?, is_valid = 1
                WHERE id = ?
                """,
                (ck, identified_name[:120], grade, scale, int(offer["id"])),
            )
            if cur.rowcount > 0:
                conn.execute(
                    "UPDATE market_price_history SET canonical_key = ? WHERE offer_id = ?",
                    (ck, int(offer["id"])),
                )
            return cur.rowcount

    def backfill_from_caches(self) -> dict[str, int]:
        """Puebla market_offers a partir de todos los cachés de tiendas y ML ya guardados en SQLite (0 HTTP)."""
        fx = self.db.get_latest_fx()
        total_upserted = 0
        total_snapshots = 0
        with self.db.connect() as conn:
            stores = [dict(r) for r in conn.execute("SELECT * FROM stores").fetchall()]
            cat_rows = {
                str(r["key"]): str(r["value_json"])
                for r in conn.execute(
                    "SELECT key, value_json FROM app_settings WHERE key LIKE 'store_catalog_cache_%' OR key = 'ml_sweep_cache'"
                ).fetchall()
            }

        for st in stores:
            raw_json = cat_rows.get("ml_sweep_cache") if st["slug"] == "mercadolibre_ar" else cat_rows.get(f"store_catalog_cache_{st['id']}")
            if not raw_json:
                continue
            try:
                payload = json.loads(raw_json) or {}
                raw_items = [RawListing(**x) for x in (payload.get("items") or [])]
                if not raw_items:
                    continue
                res = self.ingest_store_items(
                    st,
                    raw_items,
                    fx=fx,
                    is_complete_catalog=bool(payload.get("is_complete", False)),
                )
                total_upserted += res["upserted"]
                total_snapshots += res["snapshots"]
            except Exception as exc:
                logger.debug("Error backfill mercado para %s: %s", st["slug"], exc)

        self.recanonicalize_all()
        return {"upserted": total_upserted, "snapshots": total_snapshots}

    def recanonicalize_all(self) -> int:
        """Re-estandariza claves canónicas, JAN-13 y filtro de ruido en market_offers + market_price_history (0 HTTP)."""
        from pricehunter.services.ai_classifier import detect_multipack
        from pricehunter.services.catalog_service import CatalogService

        catalog_svc = CatalogService(self.db)
        catalog_res = catalog_svc.load_resolver()
        updated = 0
        with self.db.connect() as conn:
            ident_map = {
                (str(r["store_slug"]), str(r["external_id"])): (
                    str(r["identified_name"] or "").strip(),
                    str(r["identified_grade"] or "").strip(),
                    bool(r["is_authentic_official"])
                    and str(r["condition"] or "") not in ("built", "junk_parts", "accessory_only"),
                )
                for r in conn.execute(
                    """
                    SELECT store_slug, external_id, identified_name, identified_grade, is_authentic_official, condition
                    FROM listing_identities
                    WHERE identified_name != ''
                       OR is_authentic_official = 0
                       OR condition IN ('built', 'junk_parts', 'accessory_only')
                    ORDER BY updated_at ASC
                    """
                ).fetchall()
            }
            rows = conn.execute(
                """
                SELECT o.id, o.external_id, o.title, o.url, o.canonical_key, o.canonical_name,
                       o.grade, o.scale, o.is_valid, o.jan_code, s.slug AS store_slug
                FROM market_offers o
                JOIN stores s ON s.id = o.store_id
                """
            ).fetchall()
            wl_keys = {
                canonicalize_title(str(r["name"]), grade_hint=str(r["grade"] or ""))[0]: str(r["name"])
                for r in conn.execute("SELECT name, grade FROM kits").fetchall()
            }
            for r in rows:
                title_str = str(r["title"] or "")
                url_str = str(r["url"] or "")
                ext_str = str(r["external_id"] or "")
                cur_jan = str(r["jan_code"] or "").strip()
                new_jan = cur_jan if is_valid_ean13(cur_jan) else extract_jan_code(url_str, title_str, ext_str)

                ident = ident_map.get((str(r["store_slug"]), ext_str))
                if ident:
                    if ident[0]:
                        new_ck, clean_disp, new_grade, new_scale = canonicalize_title(ident[0], grade_hint=ident[1])
                        new_name = wl_keys.get(new_ck) or (clean_disp if not has_cjk(clean_disp) else ident[0])
                    else:
                        new_ck, new_name, new_grade, new_scale = canonicalize_title(title_str)
                    new_valid = int(ident[2] and (not is_accessory_or_tool(title_str)) and (not detect_multipack(title_str)))
                else:
                    new_valid = int(
                        bool(r["is_valid"])
                        and (not is_accessory_or_tool(title_str))
                        and (not detect_multipack(title_str))
                    )
                    cat_hit, _ = (
                        catalog_res.resolve(title_str, url=url_str, external_id=ext_str, jan_code=new_jan)
                        if new_valid and not catalog_res.empty
                        else (None, "")
                    )
                    if cat_hit is not None:
                        new_ck = str(cat_hit["canonical_key"])
                        new_name = wl_keys.get(new_ck) or str(cat_hit["name_en"])
                        new_grade = str(cat_hit["grade"] or "OTHER")
                        new_scale = str(cat_hit["scale"] or "N/A")
                        if not new_jan and cat_hit.get("jan_code"):
                            new_jan = str(cat_hit["jan_code"])
                    else:
                        new_ck, new_name, new_grade, new_scale = canonicalize_title(title_str)
                        if new_ck in wl_keys:
                            new_name = wl_keys[new_ck]
                if (
                    new_ck != r["canonical_key"]
                    or new_name[:120] != r["canonical_name"]
                    or new_grade != r["grade"]
                    or new_scale != r["scale"]
                    or new_valid != int(r["is_valid"])
                    or new_jan != cur_jan
                ):
                    conn.execute(
                        "UPDATE market_offers SET canonical_key = ?, canonical_name = ?, grade = ?, scale = ?, is_valid = ?, jan_code = ? WHERE id = ?",
                        (new_ck, new_name[:120], new_grade, new_scale, new_valid, new_jan, int(r["id"])),
                    )
                    conn.execute(
                        "UPDATE market_price_history SET canonical_key = ? WHERE offer_id = ?",
                        (new_ck, int(r["id"])),
                    )
                    updated += 1

            # Caducar ofertas viejas (>72h sin reaparecer) de tiendas que SÍ escanearon en las últimas 72h
            cutoff = (datetime.now(timezone.utc) - timedelta(hours=72)).isoformat()
            cur_exp = conn.execute(
                """
                UPDATE market_offers
                SET in_stock = 0
                WHERE in_stock = 1
                  AND last_seen_at < ?
                  AND EXISTS (
                      SELECT 1 FROM market_offers newer
                      WHERE newer.store_id = market_offers.store_id
                        AND newer.last_seen_at >= ?
                  )
                """,
                (cutoff, cutoff),
            )
            updated += cur_exp.rowcount
        if not catalog_res.empty:
            catalog_svc.backfill_jans_and_msrp_from_db()
        return updated

    def list_grouped(
        self,
        *,
        q: str = "",
        region: str = "",
        grade: str = "",
        only_in_stock: bool = True,
        only_drops: bool = False,
        limit: int = 120,
    ) -> dict[str, Any]:
        """Devuelve el catálogo global deduplicado por canonical_key con mejores precios AR/JP y bajadas."""
        with self.db.connect() as conn:
            rows = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT mo.*, s.name AS store_name, s.slug AS store_slug, s.region AS store_region
                    FROM market_offers mo
                    JOIN stores s ON s.id = mo.store_id
                    WHERE mo.is_valid = 1 AND s.enabled = 1
                    ORDER BY mo.price_ars_base ASC
                    """
                ).fetchall()
            ]
            wl_names = {
                canonicalize_title(str(r["name"]), grade_hint=str(r["grade"] or ""))[0]: int(r["id"])
                for r in conn.execute("SELECT id, name, grade FROM kits").fetchall()
            }
            cat_meta = {
                str(r["canonical_key"]): dict(r)
                for r in conn.execute(
                    "SELECT canonical_key, jan_code, part_no, mold_year, msrp_jpy, name_jp FROM gunpla_catalog WHERE canonical_key != ''"
                ).fetchall()
            }

        groups: dict[str, dict[str, Any]] = {}
        for r in rows:
            if only_in_stock and not r["in_stock"]:
                continue
            ck = str(r["canonical_key"])
            cm = cat_meta.get(ck) or {}
            g = groups.get(ck)
            if g is None:
                g = {
                    "canonical_key": ck,
                    "name": r["canonical_name"],
                    "grade": r["grade"] or "OTHER",
                    "scale": r["scale"] or "N/A",
                    "image_url": r["image_url"] or "",
                    "jan_code": str(r.get("jan_code") or "") or str(cm.get("jan_code") or ""),
                    "part_no": str(cm.get("part_no") or ""),
                    "mold_year": cm.get("mold_year"),
                    "msrp_jpy": int(cm.get("msrp_jpy") or 0),
                    "name_jp": str(cm.get("name_jp") or ""),
                    "watchlist_kit_id": wl_names.get(ck),
                    "offers": [],
                    "best_ar": None,
                    "best_jp": None,
                    "stores_count": 0,
                    "in_stock_count": 0,
                    "best_drop_pct": None,
                    "last_seen_at": r["last_seen_at"],
                }
                groups[ck] = g

            # Preferir siempre un nombre limpio sin caracteres japoneses (CJK) si alguna oferta del grupo lo tiene
            if has_cjk(g["name"]) and r["canonical_name"] and not has_cjk(r["canonical_name"]):
                g["name"] = r["canonical_name"]
            if not g["jan_code"] and r.get("jan_code"):
                g["jan_code"] = str(r["jan_code"])
            if not g["image_url"] and r["image_url"]:
                g["image_url"] = r["image_url"]
            if g["grade"] == "OTHER" and r["grade"] and r["grade"] != "OTHER":
                g["grade"] = r["grade"]
            if r["last_seen_at"] and r["last_seen_at"] > (g["last_seen_at"] or ""):
                g["last_seen_at"] = r["last_seen_at"]

            drop_pct = None
            if r["prev_price_ars"] and float(r["prev_price_ars"]) > float(r["price_ars_base"]):
                drop_pct = round((1.0 - float(r["price_ars_base"]) / float(r["prev_price_ars"])) * 100.0, 1)
                if g["best_drop_pct"] is None or drop_pct > g["best_drop_pct"]:
                    g["best_drop_pct"] = drop_pct

            offer_summary = {
                "offer_id": int(r["id"]),
                "store_id": int(r["store_id"]),
                "store_name": r["store_name"],
                "store_slug": r["store_slug"],
                "region": r["store_region"],
                "title": r["title"],
                "url": r["url"],
                "proxy_url": r["proxy_url"],
                "price_original": float(r["price_original"]),
                "currency": r["currency"],
                "price_ars_base": float(r["price_ars_base"]),
                "prev_price_ars": float(r["prev_price_ars"]) if r["prev_price_ars"] is not None else None,
                "drop_pct": drop_pct,
                "in_stock": bool(r["in_stock"]),
                "last_seen_at": r["last_seen_at"],
            }
            g["offers"].append(offer_summary)
            if offer_summary["in_stock"]:
                g["in_stock_count"] += 1
                if r["store_region"] == "AR":
                    if g["best_ar"] is None or offer_summary["price_ars_base"] < g["best_ar"]["price_ars_base"]:
                        g["best_ar"] = offer_summary
                elif r["store_region"] == "JP":
                    if g["best_jp"] is None or offer_summary["price_ars_base"] < g["best_jp"]["price_ars_base"]:
                        g["best_jp"] = offer_summary

        q_low = _strip_accents(q).lower().strip()
        grade_up = (grade or "").strip().upper()
        reg_up = (region or "").strip().upper()

        result_list: list[dict[str, Any]] = []
        for g in groups.values():
            g["stores_count"] = len({o["store_id"] for o in g["offers"]})
            if reg_up == "AR" and g["best_ar"] is None:
                continue
            if reg_up == "JP" and g["best_jp"] is None:
                continue
            if grade_up and g["grade"] != grade_up:
                continue
            if only_drops and (g["best_drop_pct"] is None or g["best_drop_pct"] < 1.0):
                continue
            if q_low:
                hay = _strip_accents(
                    f"{g['name']} {g['canonical_key']} " + " ".join(o["title"] for o in g["offers"][:5])
                ).lower()
                if not all(tok in hay for tok in q_low.split()):
                    continue
            result_list.append(g)

        # Ordenar: primero los que bajaron de precio, luego más tiendas / mejor precio AR
        result_list.sort(
            key=lambda x: (
                0 if (x["best_drop_pct"] or 0) >= 3.0 else 1,
                -(x["best_drop_pct"] or 0),
                -x["stores_count"],
                (x["best_ar"]["price_ars_base"] if x["best_ar"] else 9e12),
                x["name"].lower(),
            )
        )

        total_offers = sum(len(g["offers"]) for g in groups.values())
        drops_count = sum(1 for g in groups.values() if (g["best_drop_pct"] or 0) >= 1.0)
        return {
            "total_models": len(groups),
            "filtered_models": len(result_list),
            "total_offers": total_offers,
            "drops_count": drops_count,
            "items": result_list[: max(1, min(int(limit), 300))],
        }

    def get_canonical_history(self, canonical_key: str) -> dict[str, Any]:
        """Devuelve ofertas activas e historial delta de precios de un modelo canónico."""
        with self.db.connect() as conn:
            offers = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT mo.*, s.name AS store_name, s.slug AS store_slug, s.region AS store_region
                    FROM market_offers mo
                    JOIN stores s ON s.id = mo.store_id
                    WHERE mo.canonical_key = ? AND mo.is_valid = 1 AND s.enabled = 1
                    ORDER BY mo.in_stock DESC, mo.price_ars_base ASC
                    """,
                    (canonical_key,),
                ).fetchall()
            ]
            history = [
                dict(r)
                for r in conn.execute(
                    """
                    SELECT h.offer_id, h.captured_at, h.price_original, h.currency, h.price_ars_base,
                           h.in_stock, s.name AS store_name, s.region AS store_region, mo.title AS offer_title
                    FROM market_price_history h
                    JOIN stores s ON s.id = h.store_id
                    LEFT JOIN market_offers mo ON mo.id = h.offer_id
                    WHERE h.canonical_key = ? AND s.enabled = 1 AND (mo.id IS NULL OR mo.is_valid = 1)
                    ORDER BY h.captured_at ASC LIMIT 300
                    """,
                    (canonical_key,),
                ).fetchall()
            ]
        name = offers[0]["canonical_name"] if offers else canonical_key
        grade = offers[0]["grade"] if offers else "OTHER"
        scale = offers[0]["scale"] if offers else "N/A"
        return {
            "canonical_key": canonical_key,
            "name": name,
            "grade": grade,
            "scale": scale,
            "offers": offers,
            "history": history,
        }
