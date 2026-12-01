"""Text normalisation shared by the document pipeline, the hybrid index, entity
linking and the prompt-injection detector.

Design notes
------------
* ``fold`` is **length preserving** (exactly one output char per input char) so
  spans found on the folded text map 1:1 back to the original text. This is what
  lets entity linking report exact character spans in the *original* chunk.
* Azerbaijani casing: ``İ`` -> ``i`` and ``I`` -> ``i`` (English convention; the
  dotless ``ı`` is folded to ``i`` as well, so the ambiguity disappears after
  folding). Python's default ``"İ".lower()`` yields two code points, which would
  break span alignment, hence the explicit table.
* Language detection is a cheap, transparent heuristic (Azerbaijani-specific
  letters + stopword lists). It is good enough to tag chunks ``az``/``en``/``mixed``
  for filtering and tokenizer hints; it is not a general-purpose language-ID model.
"""
from __future__ import annotations

import re
import unicodedata
from typing import Literal

Lang = Literal["az", "en", "mixed"]

# Single-character folding table (lowercase + strip AZ/TR/DE diacritics).
_FOLD_TABLE: dict[str, str] = {
    "ə": "e", "Ə": "e", "ә": "e", "Ә": "e",   # Cyrillic schwa is a common PDF ToUnicode substitute
    "ı": "i", "I": "i", "İ": "i",
    "ğ": "g", "Ğ": "g",
    "ş": "s", "Ş": "s",
    "ç": "c", "Ç": "c",
    "ö": "o", "Ö": "o",
    "ü": "u", "Ü": "u",
    "ä": "a", "Ä": "a",
    "â": "a", "î": "i", "û": "u",
    "’": "'", "‘": "'", "ʼ": "'",
    "–": "-", "—": "-", "−": "-",
    " ": " ",
}

AZ_STRONG_CHARS = frozenset("əğış")      # rare/absent in English; ğ ı ş shared with Turkish
AZ_WEAK_CHARS = frozenset("çöü")         # also German/French/Turkish

_WORD_RE = re.compile(r"[^\W\d_]+", re.UNICODE)


def fold_char(ch: str) -> str:
    """Fold one character to exactly one lowercase, diacritic-free character."""
    mapped = _FOLD_TABLE.get(ch)
    if mapped is not None:
        return mapped
    low = ch.lower()
    if len(low) != 1:
        low = low[0]
    if low.isascii():
        return low
    # generic accent stripping (é -> e) while keeping length 1
    decomposed = unicodedata.normalize("NFD", low)
    base = decomposed[0] if decomposed else low
    return base if len(base) == 1 else low


def fold(text: str) -> str:
    """Length-preserving case + diacritic folding (``len(fold(t)) == len(t)``)."""
    return "".join(fold_char(c) for c in text)


def az_lower(text: str) -> str:
    """Azerbaijani-aware lowercasing that keeps the diacritics (İ->i, I->ı is NOT applied;
    we use the English convention I->i because documents are mixed-language)."""
    return text.replace("İ", "i").replace("I", "i").lower()


# --- stopwords ---------------------------------------------------------------
STOPWORDS_EN: frozenset[str] = frozenset(
    """a an the and or but if then else of to in on at by for with from into onto over under
    is are was were be been being am do does did done has have had having it its this that these
    those there here as not no nor so such than too very can could should would may might must
    shall will we you he she they them their our your his her i me my mine us what which who whom
    whose when where why how all any each both few more most other some only own same also just
    after before during while about above below between through again further once per via up out
    off down until""".split()
)

# Azerbaijani function words (with diacritics) + their ASCII-typed variants.
_AZ_STOP_RAW = """və və ya ilə üçün da də bu o bir olan olaraq olunur olunmalıdır edilir edilməlidir
sonra əvvəl əgər kimi ki isə həm deyil var yox amma lakin çünki görə qədər hər heç belə elə
onun onlar bunu buna bunun həmin artıq hələ yalnız daha ən çox az bəzi bütün hansı nə niyə necə
harada zaman vaxt üzrə barədə haqqında içində arasında tərəfindən sonrakı mən sən biz siz özü
olub olur oldu edib edir etdi edin etmək olmaq lazımdır vardır yoxdur dır dir dur dür"""
STOPWORDS_AZ: frozenset[str] = frozenset(_AZ_STOP_RAW.split()) | frozenset(fold(w) for w in _AZ_STOP_RAW.split())
# Words whose folded form is also a frequent English word must not count as AZ evidence.
_AZ_EVIDENCE_STOP = frozenset(w for w in STOPWORDS_AZ if w not in STOPWORDS_EN and len(w) > 1)

STOPWORDS: frozenset[str] = STOPWORDS_EN | STOPWORDS_AZ | frozenset(fold(w) for w in STOPWORDS_EN)


def words(text: str) -> list[str]:
    """Alphabetic words, AZ-aware lowercased (diacritics kept)."""
    return _WORD_RE.findall(az_lower(text))


def detect_lang(text: str, *, min_evidence: float = 2.0, default: Lang = "en") -> Lang:
    """Heuristic Azerbaijani vs English detection.

    Evidence for AZ: words containing ə/ğ/ı/ş (1.0) or ç/ö/ü (0.5), AZ stopwords (1.0).
    Evidence for EN: English stopwords (1.0).
    Returns ``mixed`` when both languages carry substantial evidence and ``default``
    when there is no evidence at all (e.g. a table of numbers and ids).
    """
    az = 0.0
    en = 0.0
    for w in words(text):
        if any(c in AZ_STRONG_CHARS for c in w):
            az += 1.0
        elif w in _AZ_EVIDENCE_STOP:
            az += 1.0
        elif any(c in AZ_WEAK_CHARS for c in w):
            az += 0.5
        elif w in STOPWORDS_EN:
            en += 1.0
    total = az + en
    if total < min_evidence:
        if az > en:
            return "az"
        if en > az:
            return "en"
        return default
    frac = az / total
    if frac >= 0.75:
        return "az"
    if frac <= 0.25:
        return "en"
    # Both present: call it mixed only if the minority language has real weight.
    minority = min(az, en)
    if minority >= 3 or minority / total >= 0.3:
        return "mixed"
    return "az" if az > en else "en"


# Look-alike code points that PDF fonts/ToUnicode maps commonly emit for Azerbaijani text.
_AZ_CONFUSABLES = str.maketrans({"ә": "ə", "Ә": "Ə"})


def repair_confusables(text: str) -> str:
    """Map look-alike code points (Cyrillic ә) to the Azerbaijani Latin letters."""
    return text.translate(_AZ_CONFUSABLES)


def normalize_ws(text: str) -> str:
    """Collapse runs of spaces/tabs, keep paragraph newlines, strip control chars,
    and repair Azerbaijani look-alike letters (Cyrillic ә -> Latin ə)."""
    text = unicodedata.normalize("NFC", text).translate(_AZ_CONFUSABLES)
    text = "".join(c for c in text if c in "\n\t" or unicodedata.category(c)[0] != "C")
    text = re.sub(r"[ \t ]+", " ", text)
    text = re.sub(r" *\n *", "\n", text)
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()


def estimate_tokens(text: str) -> int:
    """Cheap, model-agnostic token estimate (~ word pieces for EN/AZ technical text).

    Counts words, numbers and punctuation symbols; long words count extra because
    sub-word tokenizers split them (AZ agglutinative forms in particular).
    """
    n = 0
    for tok in re.findall(r"\w+|[^\w\s]", text, flags=re.UNICODE):
        n += 1 + (len(tok) - 1) // 8 if len(tok) > 8 else 1
    return n
