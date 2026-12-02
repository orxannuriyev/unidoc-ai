"""Offline semantic router: question -> :class:`Understanding` (deterministic, generic).

No question->answer matching. The router combines

* language detection (az / en / ru) from script, letters and function words;
* intent classification over a fixed taxonomy with a bilingual cue lexicon (EN/AZ/RU) matched
  after diacritic folding and Azerbaijani suffix stripping (``semantic.layer.az_stem_candidates``),
  plus the domain vocabulary of the semantic layer glossary (which tables / metrics the
  question is about);
* entity extraction through the knowledge graph (ids, labels, master aliases, name tails),
  never auto-resolving ambiguous names;
* time-window resolution with ``semantic.timeparse`` anchored at the data ``as_of``;
* metric detection through the semantic layer (KPI aliases EN/AZ);
* follow-up handling from conversation memory ("and the other line?" / "bəs digər xətt?").

Intent cues are language, not data: nothing here depends on a dataset.
"""
from __future__ import annotations

import re
from typing import Any, Literal

from pydantic import BaseModel, Field

from nexus.documents.textnorm import fold

__all__ = ["INTENTS", "EntityMention", "Understanding", "detect_language", "route", "classify_intent"]

INTENTS = (
    "kpi_query", "lookup", "root_cause", "impact", "timeline", "relationship", "document_question",
    "anomaly", "risk_forecast", "what_if", "comparison", "data_quality", "clarify", "out_of_scope",
    "unsupported", "data_gap",  # data_gap: asked about data no source carries; risk_forecast / what_if questions are recognised, then answered with a scoped refusal
)

# ----------------------------------------------------------------------------- lexicon
# phrases are matched on folded text (ə->e, ı->i, ş->s, ç->c, ö->o, ü->u, ğ->g) with word
# boundaries; single words also match their AZ/EN inflections via stem candidates.
_CUES: dict[str, list[tuple[str, float]]] = {
    "root_cause": [
        ("why", 3), ("root cause", 3), ("what caused", 3), ("cause of", 2.5), ("caused", 2), ("reason", 2),
        ("reasons", 2), ("how come", 2), ("explain", 1), ("due to", 1),
        ("niye", 3), ("ne ucun", 3), ("nece oldu ki", 2), ("sebeb", 2.5), ("sebebi", 2.5), ("kok sebeb", 3),
        ("sebeb oldu", 3), ("izah", 1),
        ("pochemu", 3), ("prichina", 2.5),
    ],
    "impact": [
        ("impact", 3), ("affect", 2.5), ("affected", 2.5), ("consequence", 2.5), ("consequences", 2.5),
        ("revenue at risk", 3), ("financial", 2), ("loss", 2), ("losses", 2), ("lost", 1.5), ("cost us", 2.5),
        ("exposure", 2.5), ("downstream effect", 3), ("business impact", 3), ("how much did", 1.5),
        ("tesir", 3), ("tesiri", 3), ("netice", 1.5), ("itki", 2.5), ("zerer", 2.5), ("maliyye", 2),
        ("vliyanie", 3), ("ushcherb", 3), ("poteri", 2.5),
    ],
    "timeline": [
        ("timeline", 3), ("chronology", 3), ("sequence of events", 3), ("what happened", 2.5), ("history", 2),
        ("events", 1.5), ("when did", 1.5), ("step by step", 1.5),
        ("xronologiya", 3), ("ardicilliq", 2.5), ("ne bas verdi", 2.5), ("ne bas verib", 2.5), ("tarixce", 2),
        ("hadiseler", 1.5), ("ne vaxt", 1.5),
        ("khronologiya", 3), ("chto sluchilos", 2.5),
    ],
    "relationship": [
        ("depend", 2.5), ("depends", 2.5), ("dependency", 3), ("dependencies", 3), ("upstream", 3),
        ("downstream", 3), ("connected", 2.5), ("connection", 2), ("relationship", 3), ("related to", 2),
        ("linked", 2), ("path between", 3), ("feeds", 2.5), ("supplies", 2), ("what is connected", 3),
        ("asili", 3), ("asililiq", 3), ("elaqe", 2.5), ("elaqeli", 2.5), ("bagli", 2.5), ("qidalandirir", 2.5),
        ("svyaz", 2.5), ("zavisit", 2.5),
    ],
    "document_question": [
        ("manual", 3), ("sop", 3), ("procedure", 3), ("instruction", 2.5), ("instructions", 2.5), ("document", 2.5),
        ("documents", 2.5), ("documentation", 2.5), ("incident report", 3), ("report say", 3), ("according to", 2),
        ("how to", 2), ("how do i", 2), ("how should", 2), ("guideline", 2.5), ("shift log", 3), ("notes", 1.5),
        ("telimat", 3), ("prosedur", 3), ("sened", 2.5), ("senedler", 2.5), ("hesabat", 2), ("nece etmek", 2), ("qeydler", 1.5), ("novbe jurnali", 3),
        ("instruktsiya", 3), ("reglament", 3), ("dokument", 2.5),
    ],
    "anomaly": [
        ("anomaly", 3), ("anomalies", 3), ("abnormal", 3), ("unusual", 2.5), ("spike", 2.5), ("spikes", 2.5),
        ("outlier", 3), ("outliers", 3), ("deviation", 2), ("exceed", 2), ("exceeded", 2), ("exceedance", 2.5),
        ("out of range", 2.5), ("strange", 2), ("trend", 1),
        ("anomaliya", 3), ("qeyri adi", 3), ("kenarlasma", 2.5), ("sapma", 2), ("asma", 1.5),
        ("otkloneniye", 2),
    ],
    "risk_forecast": [
        ("risk", 3), ("risks", 3), ("at risk", 3), ("likely", 2), ("likelihood", 2.5), ("predict", 3),
        ("prediction", 3), ("forecast", 3), ("next week", 2), ("next month", 2), ("will", 1), ("probability", 2.5),
        ("prioritize", 2.5), ("prioritise", 2.5), ("priority", 2), ("which maintenance", 2), ("going to fail", 3),
        ("risk", 3), ("riski", 3), ("proqnoz", 3), ("ehtimal", 2.5), ("gelen hefte", 2), ("gelen ay", 2),
        ("prioritet", 2.5), ("ustunluk", 2),
        ("prognoz", 3), ("veroyatnost", 2.5),
        ("tomorrow", 3), ("will fail", 3), ("will break", 3), ("will stop", 3), ("next failure", 3),
        ("sabah", 3), ("xarab olacaq", 3), ("dayanacaq", 3), ("sinacaq", 3), ("gelecekde", 2.5), ("olacaq", 1.5),
    ],
    "what_if": [
        ("what if", 4), ("what would happen", 4), ("scenario", 3), ("simulate", 3), ("simulation", 3),
        ("suppose", 3), ("hypothetical", 3), ("if we", 2.5), ("would it", 1.5), ("increase by", 1.5),
        ("reduce by", 1.5),
        ("eger", 2.5), ("ne olar", 3), ("ne olardi", 3), ("ssenari", 3), ("ferz edek", 3), ("simulyasiya", 3),
        ("chto esli", 4), ("stsenariy", 3),
    ],
    "comparison": [
        ("compare", 3), ("comparison", 3), ("versus", 3), ("vs", 3), ("top", 2), ("worst", 2.5), ("best", 2.5),
        ("highest", 2.5), ("lowest", 2.5), ("most", 2), ("least", 2), ("rank", 2.5), ("ranking", 2.5),
        ("which line", 1.5), ("which equipment", 1.5), ("which machine", 1.5), ("by line", 1.5),
        ("by equipment", 1.5), ("per line", 1.5), ("breakdown by", 2),
        ("muqayise", 3), ("en cox", 2.5), ("en az", 2.5), ("en yuksek", 2.5), ("en asagi", 2.5), ("en pis", 2.5),
        ("en yaxsi", 2.5), ("sirala", 2.5), ("hansi xett", 1.5), ("xetler uzre", 1.5), ("uzre", 0.5),
        ("sravni", 3), ("bolshe vsego", 2.5),
    ],
    "data_quality": [
        ("data quality", 4), ("missing data", 3.5), ("missing values", 3.5), ("duplicates", 3), ("duplicate", 2.5),
        ("completeness", 3), ("data gap", 3), ("data gaps", 3), ("quality of the data", 4), ("quality score", 3),
        ("pending alias", 3), ("unmapped", 3),
        ("melumat keyfiyyeti", 4), ("data keyfiyyeti", 4), ("catismayan melumat", 3.5), ("bosluq", 2),
        ("dublikat", 3), ("tamliq", 3),
        ("kachestvo dannykh", 4), ("propuski", 3),
    ],
    "lookup": [
        ("list", 2), ("show", 1.5), ("which", 1), ("what are", 1.5), ("how many", 2), ("count", 2),
        ("give me", 1), ("find", 1), ("details", 1.5),
        ("siyahi", 2), ("goster", 1.5), ("hansi", 1), ("nece", 1.5), ("necedir", 1.5), ("sayi", 2), ("tap", 1),
        ("spisok", 2), ("pokazhi", 1.5), ("skolko", 2),
    ],
    "kpi_query": [
        ("what was", 1), ("what is", 1), ("how much", 1.5), ("value of", 1), ("rate", 0.5),
        ("ne qeder", 1.5), ("nedir", 1), ("ne idi", 1), ("olub", 0.5),
        ("kakoy", 1),
    ],
}

#: off-domain cue words (only used when nothing industrial was recognised)
_OFF_DOMAIN = ["weather", "poem", "joke", "recipe", "movie", "football", "president", "capital of", "song",
               "hava", "seir", "lətifə", "zarafat", "yemek", "film", "futbol", "prezident", "paytaxt",
               "pogoda", "anekdot", "stikh"]

_TREND = ["trend", "over time", "daily", "weekly", "monthly", "by day", "by week", "by month", "per day", "per week",
          "per month", "gundelik", "heftelik", "ayliq", "gunler uzre", "dinamika", "dinamikasi",
          # "how did X change", "X-in dəyişməsi": a question about change over time
          "change over", "changed over", "how has", "evolve", "evolved", "development of",
          "nece deyisib", "nece deyisdi", "deyismesi", "deyisme dinamikasi",
          "day by day", "week by week", "month by month", "gun-gun", "hefte-hefte", "ay-ay"]
_GRAIN = {"day": ["daily", "by day", "per day", "day by day", "gundelik", "gunler uzre", "gun-gun", "gunbegun"],
          "week": ["weekly", "by week", "per week", "week by week", "heftelik", "hefteler uzre", "hefte-hefte", "heftebehefte"],
          "month": ["monthly", "by month", "per month", "month by month", "ayliq", "aylar uzre", "ay-ay", "aybaay"]}
_DIM_WORDS = {"line": ["line", "lines", "xett", "xetti", "xettler", "xetler", "xet", "liniya"],
              "equipment": ["equipment", "machine", "machines", "asset", "assets", "avadanliq", "avadanliqlar", "masin", "qurgu"],
              "site": ["site", "sites", "plant", "plants", "factory", "zavod", "zavodlar", "muessise"],
              "product": ["product", "products", "sku", "mehsul", "mehsullar"]}
_FOLLOWUP_START = re.compile(r"^\s*(and|what about|how about|same for|also|then|ve|bes|bəs|elece|həmçinin|hemcinin|a|i|"
                             r"a chto|i dlya)\b", re.I)
# references back to the previous answer ("about this", "bu barədə", "həmin dayanma") mark a follow-up anywhere in the text
_FOLLOWUP_REF = re.compile(r"\b(bu barədə|bu barede|bununla|bunun|onun|həmin|hemin|o dayanma|bu dayanma|about (this|that|it)|"
                           r"(this|that|the same) (stop|event|incident|line|machine|order|failure)|it was|for it)\b", re.I)
_OTHER_WORDS = ["other", "another", "the rest", "digər", "diger", "başqa", "basqa", "o biri", "drugoy", "drugaya", "drugie"]

_AZ_LETTERS = set("əğışçöüƏĞİŞÇÖÜ")
_AZ_WORDS = {"niye", "nə", "ne", "ve", "bes", "ucun", "dunen", "olub", "edir", "hansi", "nece", "harada", "bu", "ve",
             "uzre", "ile", "olan", "gore", "dayandi", "istehsal", "xett", "son", "oten", "keçen", "kecen", "hefte",
             "zavod", "neden", "mi", "mu", "bəs"}


class EntityMention(BaseModel):
    text: str
    span: list[int] = Field(default_factory=list)
    status: str
    node_id: str | None = None
    cls: str | None = None
    matched_on: str | None = None
    candidates: list[dict[str, Any]] = Field(default_factory=list)


class Understanding(BaseModel):
    question: str
    language: Literal["az", "en", "ru"] = "en"
    intent: str = "lookup"
    intent_scores: dict[str, float] = Field(default_factory=dict)
    secondary_intents: list[str] = Field(default_factory=list)
    entities: list[EntityMention] = Field(default_factory=list)
    resolved: list[str] = Field(default_factory=list, description="graph node ids")
    ambiguous: list[EntityMention] = Field(default_factory=list)
    time_window: dict[str, Any] | None = None
    time_explicit: bool = False
    as_of: str | None = None
    metrics: list[str] = Field(default_factory=list)
    glossary_terms: list[str] = Field(default_factory=list)
    tables: list[str] = Field(default_factory=list)
    group_by: list[str] = Field(default_factory=list)
    time_grain: str | None = None
    followup: bool = False
    carried_over: list[str] = Field(default_factory=list)
    needs_clarification: bool = False
    clarification: dict[str, Any] | None = None
    notes: list[str] = Field(default_factory=list)
    scenario: dict[str, Any] | None = Field(default=None, description="what-if scenario parsed from the question")
    missing_concept: str | None = Field(default=None, description="asked-about data the canonical model does not carry")
    value_filters: dict[str, list[str]] = Field(default_factory=dict,
                                                description="table -> SQL predicates from glossary value terms (alias t)")
    measure: dict[str, Any] | None = Field(default=None, description="dynamic measure (analytics/measures.py) when no "
                                                                      "governed KPI answers the question")
    compare: dict[str, Any] | None = Field(default=None, description="comparison period (window dict) for change questions")
    value_terms: dict[str, dict[str, list[str]]] = Field(default_factory=dict, description="glossary value term -> table -> predicates")

    def dims(self) -> dict[str, list[str]]:
        """Resolved entities as KPI filter dimensions (raw ids)."""
        out: dict[str, list[str]] = {}
        m = {"Site": "site", "ProductionLine": "line", "Equipment": "equipment", "Product": "product"}
        for nid in self.resolved:
            cls, _, raw = nid.partition(":")
            if cls in m:
                out.setdefault(m[cls], []).append(raw)
        return out


# ----------------------------------------------------------------------------- helpers


def detect_language(text: str) -> Literal["az", "en", "ru"]:
    if not text:
        return "en"
    cyr = sum(1 for ch in text if "Ѐ" <= ch <= "ӿ")
    lat = sum(1 for ch in text if ch.isalpha() and ch.isascii())
    if cyr > lat:
        return "ru"
    if any(ch in _AZ_LETTERS for ch in text):
        return "az"
    words = set(re.findall(r"[a-z]+", fold(text)))
    if len(words & _AZ_WORDS) >= 1 and not ({"the", "what", "why", "how", "is", "was", "did", "of"} & words):
        return "az"
    return "en"


def _translit_ru(text: str) -> str:
    try:
        from nexus.ingest.text import transliterate

        return transliterate(text)
    except Exception:  # noqa: BLE001
        return text


_AZ_HYPHEN_SUFFIX = re.compile(
    r"\b([A-Za-z]{2,8})[-‐–]\s?(sı|si|su|sü|nın|nin|nun|nün|ın|in|un|ün|nı|ni|nu|nü|ya|yə|da|də|dan|dən|la|lə|lar|lər)\b")


def _norm(text: str) -> str:
    t = fold(text)
    if any("Ѐ" <= ch <= "ӿ" for ch in t):
        t = fold(_translit_ru(t))
    t = re.sub(r"[^\w\s%-]", " ", t)
    return re.sub(r"\s+", " ", t).strip().lower()


def _stem_set(norm: str) -> set[str]:
    from nexus.semantic.layer import az_stem_candidates

    out: set[str] = set()
    for w in norm.split():
        out |= az_stem_candidates(w) if len(w) > 3 else {w}
    return out


def _phrase_hit(norm: str, stems: set[str], phrase: str) -> bool:
    p = _norm(phrase)
    if not p:
        return False
    if " " in p:
        return re.search(rf"(?<!\w){re.escape(p)}(?!\w)", norm) is not None
    return p in stems or re.search(rf"(?<!\w){re.escape(p)}(?!\w)", norm) is not None


def classify_intent(question: str, *, glossary_hits: int = 0, has_metric: bool = False,
                    has_entities: bool = False) -> tuple[str, dict[str, float]]:
    norm = _norm(question)
    stems = _stem_set(norm)
    scores: dict[str, float] = {}
    for intent, cues in _CUES.items():
        s = 0.0
        for phrase, w in cues:
            if w and _phrase_hit(norm, stems, phrase):
                s += w
        if s:
            scores[intent] = s
    if has_metric:
        scores["kpi_query"] = scores.get("kpi_query", 0) + 3.0
    in_domain = glossary_hits > 0 or has_metric or has_entities
    if not in_domain:
        if any(_phrase_hit(norm, stems, w) for w in _OFF_DOMAIN) or not scores or set(scores) <= {"lookup", "kpi_query"}:
            return "out_of_scope", scores
    if not scores:
        return ("lookup" if in_domain else "out_of_scope"), scores
    # precedence for ties: specific analytical intents beat generic ones
    order = ["what_if", "root_cause", "impact", "risk_forecast", "anomaly", "data_quality", "relationship",
             "timeline", "document_question", "comparison", "kpi_query", "lookup"]
    best = max(scores.items(), key=lambda kv: (kv[1], -order.index(kv[0]) if kv[0] in order else -99))[0]
    if has_metric and best == "kpi_query" and scores.get("comparison", 0) >= 2:
        best = "comparison"  # "rank lines by downtime": a grouped governed metric
    if best == "lookup" and has_metric:
        best = "kpi_query"
    return best, scores


# ----------------------------------------------------------------------------- main entry


def route(ctx: Any, question: str, *, history: list[dict[str, Any]] | None = None, as_of: Any = None) -> Understanding:
    """Understand ``question`` (deterministic). ``history`` = previous turns from ConversationStore."""
    from nexus.agent.tools import data_as_of, extract_entities, _semantic
    from nexus.semantic.timeparse import parse_time_expressions

    lang = detect_language(question)
    # Azerbaijani case suffixes written after a hyphen ("OEE-si", "MTTR-in") belong to the word before them
    question = _AZ_HYPHEN_SUFFIX.sub(r"\1 ", question)
    u = Understanding(question=question, language=lang)
    anchor = as_of or data_as_of(ctx)
    u.as_of = str(anchor) if anchor else None
    norm = _norm(question)

    # --- semantic layer: glossary terms, tables, metrics
    try:
        sem = _semantic(ctx)
        hits = sem.glossary_lookup(question)
    except Exception:  # noqa: BLE001
        sem, hits = None, []
    for h in hits:
        u.glossary_terms.append(h.term_id)
        if h.metric and h.metric not in u.metrics and h.kind == "metric":
            u.metrics.append(h.metric)
        for t in h.tables:
            if t not in u.tables:
                u.tables.append(t)
    u.glossary_terms = list(dict.fromkeys(u.glossary_terms))

    # --- entities (graph)
    mentions: list[dict[str, Any]] = []
    try:
        mentions = extract_entities(ctx, question)
    except Exception as e:  # noqa: BLE001 - no graph: router still works on metrics/time
        u.notes.append(f"entity extraction unavailable: {e}")
    for m in mentions:
        em = EntityMention(**{k: m.get(k) for k in EntityMention.model_fields if k in m})
        u.entities.append(em)
        if em.status == "resolved" and em.node_id:
            if em.node_id not in u.resolved:
                u.resolved.append(em.node_id)
            if em.matched_on == "partial_name":
                u.notes.append(f"'{em.text}' matched by partial name to {em.node_id}")
        else:
            u.ambiguous.append(em)

    # --- time
    try:
        trs = parse_time_expressions(question, anchor)
    except Exception:  # noqa: BLE001
        trs = []
    if trs:
        tr = trs[0]
        u.time_window = {"start": tr.start.isoformat(), "end": tr.end.isoformat(), "label": tr.label,
                         "text": tr.text, "grain": tr.grain}
        u.time_explicit = True
        _localize_window(ctx, u)

    # --- grouping / grain
    stems = _stem_set(norm)
    for grain, words in _GRAIN.items():
        if any(_phrase_hit(norm, stems, w) for w in words):
            u.time_grain = grain
            break
    if u.time_grain is None and any(_phrase_hit(norm, stems, w) for w in _TREND):
        u.time_grain = "day" if (u.time_window and u.time_window.get("grain") in ("week", "rolling", "day")) else "week"

    # --- follow-up carry-over (before intent: entities may come from memory)
    prev = (history or [])[-1] if history else None
    is_followup = bool(prev) and (bool(_FOLLOWUP_START.match(question)) or bool(_FOLLOWUP_REF.search(question)) or len(norm.split()) <= 4
                                  or any(_phrase_hit(norm, stems, w) for w in _OTHER_WORDS))
    if prev and is_followup:
        u.followup = True
        _apply_followup(ctx, u, prev, norm, stems)

    if not u.metrics and sem is not None:
        # quantity questions about a measurable entity ("downtime trend", "total scrap by line") use the
        # governed metric of the same name
        pre, pre_scores = classify_intent(question, glossary_hits=len(hits), has_entities=bool(u.entities))
        quantitative = u.time_grain is not None or pre in ("kpi_query", "comparison") or "kpi_query" in pre_scores
        if quantitative and pre not in ("root_cause", "what_if", "risk_forecast", "impact", "data_quality"):
            for h in hits:
                term = next((g for g in sem.glossary if g.id == h.term_id), None)
                name = (term.metric if term is not None and term.metric else h.term_id)
                if name in sem.metrics and name not in u.metrics:
                    u.metrics.append(name)
    # --- dynamic measures: what the data can calculate even without a predefined KPI
    use_dynamic = _dynamic_measure(ctx, sem, question, u, hits, trs)
    intent, scores = classify_intent(question, glossary_hits=len(hits), has_metric=bool(u.metrics) or use_dynamic,
                                     has_entities=bool(u.entities))
    if use_dynamic and intent not in ("kpi_query", "comparison"):
        intent = "kpi_query"
    if u.followup and prev and (intent in ("out_of_scope", "lookup") or not scores):
        if prev.get("intent") and prev["intent"] not in ("clarify", "out_of_scope"):
            intent = prev["intent"]
            u.carried_over.append("intent")
    # "monthly OEE trend": a governed metric over time grains is a KPI series, not anomaly detection, unless the
    # question carries real anomaly cues (the bare word "trend" scores 1)
    if intent == "anomaly" and u.time_grain and u.metrics and scores.get("anomaly", 0) <= 1.0:
        intent = "kpi_query"
    # "which orders did the stop put at risk?" is about realised exposure (past tense), not a forecast
    if intent == "risk_forecast" and _tense(norm) == "past" and not any(
            _phrase_hit(norm, stems, w) for w in ("proqnoz", "forecast", "predict", "probability", "ehtimal", "likely", "prognoz")):
        intent = "impact"
        u.notes.append("risk wording in past tense: treated as realised impact")
    # an explicit business parameter ("cost of one downtime hour on BKU-L1"): read it, never compute a substitute
    if sem is not None and intent not in ("what_if", "risk_forecast"):
        fp = _financial_parameter(sem, norm, stems)
        if fp:
            intent = "lookup"
            u.metrics = []
            u.tables = ["financial_parameter"]
            pred = [f"t.parameter = '{fp}'"]
            scoped = [n.split(":", 1)[1].replace("'", "") for n in u.resolved if n.split(":", 1)[0] in ("ProductionLine", "Site", "Equipment")]
            if scoped:
                pred.append("(t.scope IN (" + ", ".join(f"'{x}'" for x in scoped) + ") OR t.scope = '*')")
            u.value_filters["financial_parameter"] = pred
            u.notes.append(f"business parameter {fp}")
    # data the platform does not hold (energy, emissions, ...): say so instead of answering from unrelated tables
    if not u.metrics and intent not in ("what_if", "risk_forecast"):
        from nexus.agent.integrity import detect_missing_concept

        concept = detect_missing_concept(norm, [])
        if concept:
            u.missing_concept = concept
            intent = "data_gap"
            u.measure, u.compare = None, None
            u.notes.append(f"asked about '{concept}' data, which no loaded source carries")
    # a bare follow-up ("and the other line?") asks the same kind of question about a new subject
    if u.followup and prev and prev.get("intent") not in (None, "clarify", "out_of_scope", "unsupported"):
        own_scores = {k: v for k, v in classify_intent(question)[1].items() if k not in ("lookup", "kpi_query")}
        if not own_scores and intent != prev["intent"]:
            intent = prev["intent"]
            u.carried_over.append("intent")
    u.intent = intent
    u.intent_scores = scores
    u.secondary_intents = [k for k, v in sorted(scores.items(), key=lambda kv: -kv[1]) if k != intent and v >= 2][:3]

    if u.intent in ("what_if", "risk_forecast"):
        # forecasting / simulation are deliberately out of the product scope: the platform explains what happened,
        # why, and what it affected. Answer with a scoped refusal instead of a guessed forecast.
        u.intent_scores = scores
        u.intent = "unsupported"
    # glossary value terms ("late", "unplanned", "corrective") -> SQL predicates for list / ranking queries
    as_of_date = str(u.as_of)[:10] if u.as_of else None
    for h in hits:
        if h.kind != "value":
            continue
        for tgt in h.targets:
            try:
                pred = tgt.predicate(alias="t", as_of_date=as_of_date)
            except Exception:  # noqa: BLE001
                pred = None
            if pred and "{" not in pred:
                u.value_filters.setdefault(tgt.table, []).append(pred)
                u.value_terms.setdefault(h.term_id, {}).setdefault(tgt.table, []).append(pred)
    # comparison dimension
    if u.intent in ("comparison", "kpi_query") and (u.intent == "comparison" or "comparison" in scores):
        for dim, words in _DIM_WORDS.items():
            if any(_phrase_hit(norm, stems, w) for w in words):
                ids_of_dim = [n for n in u.resolved if _dim_of(n) == dim]
                if len(ids_of_dim) != 1:
                    u.group_by = [dim]
                break
        if not u.group_by:
            # "compare BKU-L1 and BKU-L2": two or more named entities of one kind are the comparison dimension
            dims_named: dict[str, int] = {}
            for nid in u.resolved:
                d = _dim_of(nid)
                if d:
                    dims_named[d] = dims_named.get(d, 0) + 1
            multi = [d for d, c in dims_named.items() if c >= 2]
            if multi:
                u.group_by = [multi[0]]

    # --- clarification
    if u.ambiguous and u.intent != "out_of_scope":
        amb = [m for m in u.ambiguous if m.status == "ambiguous" and m.candidates]
        if amb:
            m = amb[0]
            u.needs_clarification = True
            u.clarification = {
                "reason": "ambiguous_entity", "text": m.text,
                "question": _clarify_text(lang, m.text, len(m.candidates)),
                "options": [{"node_id": c["node_id"], "label": c.get("label"), "id": c.get("id"),
                             "context": c.get("context")} for c in m.candidates[:10]],
            }
            u.intent_scores.setdefault("clarify", 0.0)
    return u


_AGG_AZ = {"avg": "orta", "max": "maksimum", "min": "minimum"}
_NON_MEASURE_INTENTS = ("what_if", "risk_forecast", "impact", "relationship", "document_question", "data_quality",
                        "timeline", "anomaly")
_RCA_TABLES = ("downtime_event", "failure", "maintenance_work_order", "sensor_reading")


def _scope_tz(ctx: Any, u: Understanding) -> str | None:
    try:
        from nexus.analytics.kpi import scope_timezones

        dims = u.dims()
        con = ctx.connect()
        try:
            tzs = scope_timezones(con, site=dims.get("site"), line=dims.get("line"), equipment=dims.get("equipment"))
        finally:
            con.close()
        return tzs[0] if tzs and len(tzs) == 1 else None
    except Exception:  # noqa: BLE001
        return None


def _dynamic_measure(ctx: Any, sem: Any, question: str, u: Understanding, hits: list[Any], trs: list[Any]) -> bool:
    """Set ``u.measure`` / ``u.compare``. Returns True when the question is answered by a dynamic measure.

    A question is only out of scope when the data cannot answer it — not because no KPI was predefined: when no
    governed metric matches, the measure catalog derived from the schema is consulted. Governed KPIs keep
    precedence (their formulas carry domain logic), except when the question asks for an average / extreme of a
    column, which a governed total does not answer."""
    if sem is None:
        return False
    try:
        from nexus.analytics import measures as M

        mq = M.understand(sem, question, u)
    except Exception as e:  # noqa: BLE001 - optional capability; never breaks routing
        u.notes.append(f"measure resolution skipped: {e}")
        return False
    if not mq:
        return False
    pre, _ = classify_intent(question, glossary_hits=len(hits), has_metric=bool(u.metrics), has_entities=bool(u.entities))
    dyn = mq.get("params")
    use = False
    if dyn and not u.metrics and dyn.get("agg") in ("count", "sum"):
        # a condition that defines a governed KPI ("late" -> late_orders) uses that KPI's own definition
        for h in hits:
            term = next((g for g in sem.glossary if g.id == h.term_id), None)
            md = sem.metrics.get(term.metric) if term is not None and term.metric else None
            if md is not None and md.fact_table == dyn["table"]:
                u.metrics = [term.metric]
                dyn = None
                break
    if dyn and mq.get("quantitative") and pre not in _NON_MEASURE_INTENTS:
        if pre == "root_cause" and (dyn["table"] in _RCA_TABLES or u.resolved):
            use = False          # stops / failures keep the root-cause investigation
        elif not u.metrics:
            use = True
        elif dyn.get("agg") in ("avg", "max", "min"):
            md = sem.metrics.get(u.metrics[0])
            if md is not None and md.unit != "ratio":
                use = True
                u.notes.append(f"'{u.metrics[0]}' cəmi göstəricidir; sual {_AGG_AZ.get(dyn['agg'], dyn['agg'])} dəyəri soruşur — datadan çıxarılan ölçü istifadə olundu"
                               if u.language == "az" else f"'{u.metrics[0]}' is a total; the question asks for the {dyn['agg']} — a measure derived from the data is used")
                u.metrics = []
    if use:
        u.measure = dyn
        if dyn["table"] not in u.tables:
            u.tables.insert(0, dyn["table"])
        if pre == "root_cause":
            u.notes.append("“Niyə” sualı biznes göstəricisi barədədir: dəyişiklik və onun bölgüsü göstərilir, səbəb çıxarılmır"
                           if u.language == "az" else "why-question about a business quantity: the change and its breakdown are shown; causes are not inferred")
    # comparison period for change questions (governed or dynamic)
    kind = mq.get("compare_kind")
    if kind and (use or u.metrics):
        tz = (u.time_window or {}).get("timezone") or _scope_tz(ctx, u)
        if len(trs) >= 2:
            a, b = sorted(trs[:2], key=lambda r: r.start)
            u.time_window = M.make_window(b.start, b.end, tz, label=b.label, grain=b.grain)
            u.compare = M.make_window(a.start, a.end, tz, label=a.label, grain=a.grain)
        else:
            if not u.time_window:
                u.time_window = M.latest_period(u.as_of, tz)
                u.notes.append("Dövr göstərilmədi: datadakı son ay əvvəlki ayla müqayisə olunur"
                               if u.language == "az" else "no period given: the latest month in the data is compared with the month before")
            elif tz and not u.time_window.get("local_start"):
                u.time_window.setdefault("timezone", tz)
            u.compare = M.comparison_window(u.time_window, kind)
    return use


def _localize_window(ctx: Any, u: Understanding) -> None:
    """Calendar expressions ("yesterday", "last week") are local days of the plant(s) in scope, like the
    KPI engine: convert the window to UTC (stored timestamps are UTC-naive) when the scope has exactly one
    site time zone; otherwise keep UTC and say so."""
    from datetime import datetime, timezone
    from zoneinfo import ZoneInfo

    w = u.time_window
    if not w or w.get("grain") in ("hours",):
        return
    try:
        from nexus.analytics.kpi import scope_timezones

        dims = u.dims()
        con = ctx.connect()
        try:
            tzs = scope_timezones(con, site=dims.get("site"), line=dims.get("line"), equipment=dims.get("equipment"))
        finally:
            con.close()
    except Exception:  # noqa: BLE001
        tzs = None
    if not tzs or len(tzs) != 1:
        w["timezone"] = "UTC"
        if tzs and len(tzs) > 1:
            u.notes.append("several site time zones in scope: the time window is interpreted in UTC")
        return
    try:
        tz = ZoneInfo(tzs[0])
    except Exception:  # noqa: BLE001
        w["timezone"] = "UTC"
        return

    def conv(s: str) -> str:
        d = datetime.fromisoformat(s)
        return d.replace(tzinfo=tz).astimezone(timezone.utc).replace(tzinfo=None).isoformat()

    w["local_start"], w["local_end"], w["timezone"] = w["start"], w["end"], tzs[0]
    w["start"], w["end"] = conv(w["start"]), conv(w["end"])


_NUM_W = r"(\d+(?:[.,]\d+)?)"
_SCEN_PATTERNS: list[tuple[str, str, str]] = [
    # (kind, regex on folded text, field filled from the number)
    ("downtime", _NUM_W + r"\s*(?:hours?|hrs?|h|saat)\b", "hours"),
    ("downtime", _NUM_W + r"\s*(?:days?|gun)\b", "days"),
    ("demand", r"(?:demand|teleb|sifaris)\w*[^.%]{0,40}?" + _NUM_W + r"\s*%", "demand_change_pct"),
    ("line_rate", r"(?:rate|speed|suret)\w*[^.%]{0,40}?" + _NUM_W + r"\s*%", "rate_change_pct"),
    ("mtbf_improvement", r"mtbf[^.%]{0,40}?" + _NUM_W + r"\s*%", "improvement_pct"),
    ("pm_interval", r"(?:pm|preventive|profilaktik)\w*[^.%]{0,40}?" + _NUM_W + r"\s*%", "pm_interval_change_pct"),
]


def _dim_of(nid: str) -> str | None:
    return {"Site": "site", "ProductionLine": "line", "Equipment": "equipment", "Product": "product"}.get(nid.split(":", 1)[0])


def _clarify_text(lang: str, text: str, n: int) -> str:
    if lang == "az":
        return f"'{text}' bir neçə obyektə uyğun gəlir ({n} variant). Hansını nəzərdə tutursunuz?"
    if lang == "ru":
        return f"'{text}' соответствует нескольким объектам ({n}). Какой из них вы имеете в виду?"
    return f"'{text}' matches {n} different entities. Which one do you mean?"


def _apply_followup(ctx: Any, u: Understanding, prev: dict[str, Any], norm: str, stems: set[str]) -> None:
    prev_entities = [e for e in (prev.get("entities") or []) if isinstance(e, str)]
    wants_other = any(_phrase_hit(norm, stems, w) for w in _OTHER_WORDS)
    if wants_other and prev_entities:
        target_cls = None
        for dim, words in _DIM_WORDS.items():
            if any(_phrase_hit(norm, stems, w) for w in words):
                target_cls = {"line": "ProductionLine", "equipment": "Equipment", "site": "Site", "product": "Product"}[dim]
                break
        base = next((e for e in prev_entities if target_cls is None or e.startswith(target_cls + ":")), None)
        if base is None and target_cls:
            # "the other line?" after an answer about a machine: climb to that machine's line first
            base = next((a for a in (_ancestor_of_class(ctx, e, target_cls) for e in prev_entities) if a), None)
        base = base or prev_entities[0]
        siblings = _siblings(ctx, base)
        if len(siblings) > 1:
            # prefer siblings described like the base (same attribute set): a production line vs. a utilities "line"
            comparable = [x for x in siblings if _prop_keys(ctx, base) <= _prop_keys(ctx, x)]
            if len(comparable) == 1:
                u.notes.append(f"'other' narrowed to {comparable[0]} (same attributes as {base})")
                siblings = comparable
        if len(siblings) == 1:
            u.resolved = [siblings[0]] + [n for n in u.resolved if n != siblings[0]]
            u.carried_over.append("entities(other)")
            u.notes.append(f"'other' interpreted as {siblings[0]} (sibling of {base})")
        elif len(siblings) > 1:
            u.ambiguous.append(EntityMention(text="other", status="ambiguous", candidates=[
                {"node_id": s, "label": _label(ctx, s), "id": s.split(":", 1)[1], "context": None} for s in siblings]))
    elif not u.resolved and prev_entities and not u.ambiguous:
        u.resolved = list(prev_entities)
        u.carried_over.append("entities")
    if not u.time_window and prev.get("time_window"):
        u.time_window = dict(prev["time_window"])
        u.carried_over.append("time_window")
    if not u.metrics and prev.get("metrics"):
        u.metrics = list(prev["metrics"])
        u.carried_over.append("metrics")
    if not u.tables and prev.get("tables"):
        u.tables = list(prev["tables"])
    if not u.group_by and prev.get("group_by"):
        u.group_by = list(prev["group_by"])      # "per line" carries over to "and the defect rate?"
        u.carried_over.append("group_by")
    if not u.time_grain and prev.get("time_grain"):
        u.time_grain = prev["time_grain"]
        u.carried_over.append("time_grain")


def _label(ctx: Any, nid: str) -> str | None:
    try:
        return ctx.graph.node(nid).get("label")
    except Exception:  # noqa: BLE001
        return None


def _ancestor_of_class(ctx: Any, nid: str, cls: str, depth: int = 3) -> str | None:
    """Nearest structural parent of class ``cls`` (equipment -> line -> site) via HAS_* edges."""
    try:
        g = ctx.graph
    except Exception:  # noqa: BLE001
        return None
    if g is None or nid not in g:
        return None
    frontier = [nid]
    for _ in range(depth):
        nxt: list[str] = []
        for n in frontier:
            for u, rel, _v, _d in g.in_edges(n):
                if not str(rel).startswith("HAS_"):
                    continue
                if u.startswith(cls + ":"):
                    return u
                nxt.append(u)
        frontier = nxt
    return None


_PAST = re.compile(r"\b\w+(ib|ıb|ub|üb|di|dı|du|dü|ti|tı|tu|tü)\b|\b(did|was|were|has|have|had|caused|affected|put)\b")
_FUTURE = re.compile(r"\b\w+(acaq|əcək|ecek|acak)\b|\b(will|going to|tomorrow|next|sabah|gelen|gələn)\b")


def _tense(norm: str) -> str | None:
    f, p = bool(_FUTURE.search(norm)), bool(_PAST.search(norm))
    return "future" if f else ("past" if p else None)


def _financial_parameter(sem: Any, norm: str, stems: set[str]) -> str | None:
    """Name of the business parameter the question asks for, matched on word stems of its aliases."""
    best, best_len = None, 0
    for name, spec in ((sem.raw.get("financial_parameters") or {}).items()):
        for alias in [name.replace("_", " "), *[str(a) for a in (spec.get("aliases") or [])]]:
            words = [w for w in _norm(alias).replace("(", " ").replace(")", " ").split() if len(w) > 2]
            if len(words) < 2:
                continue
            if all(_phrase_hit(norm, stems, w) for w in words) and len(words) > best_len:
                best, best_len = name, len(words)
    return best


_NODE_META = {"cls", "id", "label", "valid_from", "valid_to", "record_ids", "aliases", "node_id", "source", "props"}


def _prop_keys(ctx: Any, nid: str) -> set[str]:
    """Descriptive attributes a node actually has (non-empty), used to tell comparable siblings apart."""
    try:
        a = dict(ctx.graph.node(nid))
    except Exception:  # noqa: BLE001
        return set()
    a.update(a.get("props") or {})
    return {k for k, v in a.items() if k not in _NODE_META and v not in (None, "", [])}


def _siblings(ctx: Any, nid: str) -> list[str]:
    """Nodes of the same class sharing the same structural parent (line of a site, equipment of a line)."""
    try:
        g = ctx.graph
    except Exception:  # noqa: BLE001
        return []
    if g is None or nid not in g:
        return []
    cls = nid.split(":", 1)[0]
    parents = [u for u, rel, _v, _d in g.in_edges(nid) if rel in ("HAS_LINE", "HAS_EQUIPMENT", "HAS_COMPONENT", "HAS_SENSOR", "HAS_SITE")]
    out: list[str] = []
    for p in parents:
        for _u, rel, v, _d in g.out_edges(p):
            if v != nid and v.startswith(cls + ":") and v not in out:
                out.append(v)
    return sorted(out)


# ----------------------------------------------------------------------------- user-edited filters
def apply_overrides(ctx: Any, u: Understanding, ov: dict[str, Any] | None) -> None:
    """Re-scope an understood question with filters the user changed on the answer (period, comparison,
    conditions, entities). Only removes or narrows what the question said; never invents a filter."""
    if not ov:
        return
    from datetime import datetime, timedelta

    from nexus.analytics import measures as M

    changed: list[str] = []
    per = ov.get("period")
    if per and per.get("start") and per.get("end"):
        s = datetime.fromisoformat(str(per["start"])[:10])
        e = datetime.fromisoformat(str(per["end"])[:10]) + timedelta(days=1)
        if e > s:
            tz = (u.time_window or {}).get("timezone") or _scope_tz(ctx, u)
            u.time_window = M.make_window(s, e, tz)
            u.time_explicit = True
            changed.append(f"period {u.time_window['label']}")
            if u.compare is not None:
                u.compare = M.comparison_window(u.time_window)
    if ov.get("compare") is False and u.compare is not None:
        u.compare = None
        changed.append("comparison removed")
    elif ov.get("compare") is True and u.compare is None and (u.measure or u.metrics) and u.time_window:
        u.compare = M.comparison_window(u.time_window)
        changed.append("comparison added")
    for tid in ov.get("remove_terms") or []:
        if tid in u.value_terms:
            u.value_terms.pop(tid)
            u.glossary_terms = [g for g in u.glossary_terms if g != tid]
            changed.append(f"condition {tid} removed")
    if ov.get("remove_terms"):
        u.value_filters = {}
        for tables in u.value_terms.values():
            for t, preds in tables.items():
                u.value_filters.setdefault(t, []).extend(preds)
    rm = set(ov.get("remove_entities") or [])
    if rm & set(u.resolved):
        u.resolved = [n for n in u.resolved if n not in rm]
        changed.append("entity filter removed: " + ", ".join(sorted(rm)))
    if changed:
        u.notes.append(("Filtrlər istifadəçi tərəfindən dəyişdirildi: " if u.language == "az" else "Filters changed by the user: ")
                       + "; ".join(changed))
