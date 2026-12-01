"""AZ <-> EN term glossaries for cross-lingual query expansion.

A glossary is a ``dict[str, list[str]]`` (term -> equivalent terms, symmetric). The index never
hardcodes one: callers inject it (``HybridIndex(glossary=...)``). Two generic sources are provided:

* ``default_industrial_glossary()`` — general maintenance / production vocabulary (not tied to any
  dataset; no equipment ids, no site names).
* ``glossary_from_canonical_schema(path)`` — derived from the canonical data model's column
  synonyms (English column names <-> Azerbaijani synonyms), so the glossary grows with the schema.

Users can add plant-specific pairs (e.g. from ``meta.entity_aliases``) with ``merge_glossaries``.
"""
from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Iterable

from .textnorm import AZ_STRONG_CHARS, AZ_WEAK_CHARS

log = logging.getLogger(__name__)

Glossary = dict[str, list[str]]

# General industrial vocabulary (EN, AZ variants). Kept deliberately domain-generic.
_INDUSTRIAL_PAIRS: list[tuple[str, list[str]]] = [
    ("pump", ["nasos"]),
    ("compressor", ["kompressor"]),
    ("conveyor", ["konveyer"]),
    ("belt", ["lent", "kəmər"]),
    ("bearing", ["podşipnik", "rulman", "yataq"]),
    ("vibration", ["vibrasiya", "titrəmə"]),
    ("temperature", ["temperatur"]),
    ("pressure", ["təzyiq"]),
    ("failure", ["nasazlıq", "imtina", "sıradan çıxma"]),
    ("fault", ["nasazlıq", "qüsur"]),
    ("breakdown", ["qəza", "sıradan çıxma"]),
    ("maintenance", ["texniki xidmət"]),
    ("repair", ["təmir"]),
    ("replace", ["dəyişdirmək", "əvəz etmək"]),
    ("replacement", ["dəyişdirilmə", "əvəzlənmə"]),
    ("root cause", ["kök səbəb"]),
    ("cause", ["səbəb"]),
    ("incident", ["insident", "hadisə"]),
    ("accident", ["qəza", "bədbəxt hadisə"]),
    ("shutdown", ["dayanma", "dayandırılma"]),
    ("stop", ["dayanma"]),
    ("trip", ["qəza dayanması", "avtomatik dayanma"]),
    ("downtime", ["dayanma müddəti", "boşdayanma"]),
    ("shift", ["növbə"]),
    ("night shift", ["gecə növbəsi"]),
    ("day shift", ["gündüz növbəsi"]),
    ("shift log", ["növbə jurnalı"]),
    ("leak", ["sızma"]),
    ("leakage", ["sızma"]),
    ("seal", ["kipləşdirici"]),
    ("mechanical seal", ["mexaniki kipləşdirici"]),
    ("valve", ["klapan", "ventil"]),
    ("filter", ["filtr"]),
    ("strainer", ["süzgəc", "filtr"]),
    ("oil", ["yağ"]),
    ("lubrication", ["yağlama"]),
    ("grease", ["sürtkü", "yağlama"]),
    ("cooler", ["soyuducu"]),
    ("cooling", ["soyutma"]),
    ("fan", ["ventilyator"]),
    ("motor", ["mühərrik"]),
    ("sensor", ["sensor", "datçik"]),
    ("alarm", ["həyəcan siqnalı", "xəbərdarlıq"]),
    ("warning", ["xəbərdarlıq"]),
    ("limit", ["hədd"]),
    ("threshold", ["hədd"]),
    ("maximum", ["maksimum", "ən yüksək"]),
    ("minimum", ["minimum", "ən aşağı"]),
    ("inspection", ["yoxlama", "baxış"]),
    ("check", ["yoxlama", "yoxlamaq"]),
    ("defect", ["qüsur", "brak"]),
    ("quality", ["keyfiyyət"]),
    ("production", ["istehsal"]),
    ("line", ["xətt"]),
    ("equipment", ["avadanlıq"]),
    ("machine", ["maşın", "dəzgah"]),
    ("spare part", ["ehtiyat hissə"]),
    ("work order", ["iş sifarişi"]),
    ("technician", ["texnik", "usta"]),
    ("operator", ["operator"]),
    ("supervisor", ["növbə rəisi", "rəhbər"]),
    ("safety", ["təhlükəsizlik"]),
    ("procedure", ["prosedur"]),
    ("standard operating procedure", ["standart əməliyyat proseduru"]),
    ("step", ["addım"]),
    ("corrective action", ["düzəldici tədbir"]),
    ("preventive", ["profilaktik"]),
    ("lockout", ["bloklama", "kilidləmə"]),
    ("energy source", ["enerji mənbəyi"]),
    ("impeller", ["işçi çarx"]),
    ("cavitation", ["kavitasiya"]),
    ("suction", ["sorma"]),
    ("discharge", ["boşaltma", "vurma"]),
    ("flow", ["axın", "sərf"]),
    ("speed", ["sürət"]),
    ("current", ["cərəyan"]),
    ("voltage", ["gərginlik"]),
    ("tension", ["gərginlik"]),
    ("overheating", ["qızma", "həddindən artıq qızma"]),
    ("cleaning", ["təmizləmə", "təmizlik"]),
    ("clean", ["təmizləmək"]),
    ("interval", ["interval", "dövrilik"]),
    ("operating hours", ["iş saatı"]),
    ("hours", ["saat"]),
    ("report", ["hesabat"]),
    ("timeline", ["xronologiya"]),
    ("restart", ["yenidən işə salma"]),
    ("packaging", ["qablaşdırma"]),
    ("product", ["məhsul"]),
    ("loss", ["itki"]),
    ("delay", ["gecikmə"]),
    ("customer", ["müştəri"]),
    ("order", ["sifariş"]),
    ("heat exchanger", ["istilik dəyişdiricisi"]),
    ("gasket", ["araqat"]),
    ("noise", ["küy", "səs"]),
    ("jam", ["tıxanma"]),
    ("clogged", ["tıxanmış"]),
    ("specification", ["texniki göstərici", "spesifikasiya"]),
    ("manual", ["təlimat", "kitabça"]),
]


def build_glossary(pairs: Iterable[tuple[str, Iterable[str]]]) -> Glossary:
    """Make a symmetric glossary from (term, equivalents) pairs (case-insensitive keys)."""
    g: dict[str, set[str]] = {}
    for term, eqs in pairs:
        t = term.strip().lower()
        if not t:
            continue
        for e in eqs:
            e2 = e.strip().lower()
            if not e2 or e2 == t:
                continue
            g.setdefault(t, set()).add(e2)
            g.setdefault(e2, set()).add(t)
    return {k: sorted(v) for k, v in g.items()}


def merge_glossaries(*gs: Glossary) -> Glossary:
    pairs: list[tuple[str, list[str]]] = []
    for g in gs:
        pairs.extend((k, v) for k, v in g.items())
    return build_glossary(pairs)


def default_industrial_glossary() -> Glossary:
    return build_glossary(_INDUSTRIAL_PAIRS)


def _is_az(term: str) -> bool:
    return any(c in AZ_STRONG_CHARS or c in AZ_WEAK_CHARS for c in term.lower())


def glossary_from_canonical_schema(path: Path | None = None) -> Glossary:
    """Pair each canonical column/entity English name with its Azerbaijani synonyms."""
    import yaml

    if path is None:
        path = Path(__file__).resolve().parents[1] / "semantic" / "canonical_schema.yaml"
    raw = Path(path).read_text(encoding="utf-8")
    try:
        data = yaml.safe_load(raw) or {}
    except yaml.YAMLError:
        # tolerate "key:{...}" (missing space after colon) flow mappings, then give up gracefully
        try:
            data = yaml.safe_load(re.sub(r"^(\s*[\w-]+):\{", r"\1: {", raw, flags=re.M)) or {}
        except yaml.YAMLError as e:
            log.warning("canonical schema not parseable for glossary (%s); skipping", e)
            return {}
    pairs: list[tuple[str, list[str]]] = []
    for ent_name, ent in (data.get("entities") or {}).items():
        for col, spec in (ent.get("columns") or {}).items():
            syns = [str(s) for s in (spec or {}).get("synonyms", []) or []]
            az = [s.replace("_", " ") for s in syns if _is_az(s)]
            if not az:
                continue
            en_name = col[:-3] if col.endswith("_id") else col
            en_terms = {en_name.replace("_", " ")}
            en_terms |= {s.replace("_", " ") for s in syns if not _is_az(s) and len(s) > 3 and "_" not in s}
            for en in en_terms:
                pairs.append((en, az))
    return build_glossary(pairs)
