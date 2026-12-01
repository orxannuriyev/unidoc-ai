"""Text normalization helpers shared by schema mapping and entity resolution.

Everything here is deterministic and language-agnostic, with explicit support
for Azerbaijani (Latin script) letters so that ``Avadanlıq kodu`` and
``avadanliq_kodu`` compare equal, and for Cyrillic (``Код линии`` -> ``kod_linii``).
"""
from __future__ import annotations

import re
import unicodedata
from functools import lru_cache

# Azerbaijani / Turkish letters that NFKD does not decompose to ASCII (ə, ı) or
# that we want to map explicitly. Upper-case variants are lowered first.
_AZ_TRANSLIT = str.maketrans(
    {
        "ə": "e", "Ə": "e",
        "ı": "i", "I": "i", "İ": "i",
        "ö": "o", "Ö": "o",
        "ü": "u", "Ü": "u",
        "ş": "s", "Ş": "s",
        "ç": "c", "Ç": "c",
        "ğ": "g", "Ğ": "g",
        "ß": "ss",
    }
)

# Cyrillic (Russian + Azerbaijani/Kazakh/Ukrainian extra letters), simplified BGN/PCGN romanization.
# Legacy plant systems in the region often export Russian headers and values; without this, every
# Cyrillic header normalizes to an empty key and cannot be matched, compared or slugified.
_CYR = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "e", "ж": "zh", "з": "z", "и": "i",
    "й": "y", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "п": "p", "р": "r", "с": "s", "т": "t",
    "у": "u", "ф": "f", "х": "kh", "ц": "ts", "ч": "ch", "ш": "sh", "щ": "shch", "ъ": "", "ы": "y", "ь": "",
    "э": "e", "ю": "yu", "я": "ya",
    "ә": "a", "ғ": "g", "қ": "q", "ң": "ng", "ө": "o", "ұ": "u", "ү": "u", "һ": "h", "і": "i", "ї": "yi",
    "є": "ye", "ґ": "g", "ј": "j", "ҹ": "c", "ў": "u",
}
_CYR_TRANSLIT = str.maketrans({**_CYR, **{k.upper(): v for k, v in _CYR.items()}})

_NON_ALNUM = re.compile(r"[^0-9a-z]+")
_BRACKETED = re.compile(r"[\(\[\{<][^\)\]\}>]*[\)\]\}>]")
_TOKEN_SPLIT = re.compile(r"[a-z]+|\d+")
_CAMEL = re.compile(r"(?<=[a-z0-9])(?=[A-Z])")


def transliterate(s: str) -> str:
    """Lower-case and fold to ASCII (Azerbaijani letters and Cyrillic script handled explicitly)."""
    s = s.translate(_AZ_TRANSLIT).translate(_CYR_TRANSLIT)
    s = unicodedata.normalize("NFKD", s)
    s = "".join(ch for ch in s if not unicodedata.combining(ch))
    return s.lower()


@lru_cache(maxsize=65536)
def norm_key(s: str) -> str:
    """Normalize an identifier/header to ``snake_case`` ASCII: ``'Machine ID' -> 'machine_id'``.

    camelCase is split (``startTime`` -> ``start_time``) and punctuation collapses
    to single underscores.
    """
    s = _CAMEL.sub("_", str(s).strip())
    s = transliterate(s)
    s = _NON_ALNUM.sub("_", s).strip("_")
    return s


def strip_brackets(s: str) -> str:
    """Remove bracketed fragments: ``'Temperature (°F)' -> 'Temperature '``."""
    return _BRACKETED.sub(" ", s)


def bracket_contents(s: str) -> list[str]:
    return [m.group(0)[1:-1].strip() for m in _BRACKETED.finditer(s)]


@lru_cache(maxsize=65536)
def code_tokens(value: str) -> tuple[str, ...]:
    """Split a code into alpha / numeric tokens with leading zeros stripped.

    ``'Machine_01' -> ('machine', '1')``, ``'M-001' -> ('m', '1')``,
    ``'BKU-L1-CMP01' -> ('bku', 'l', '1', 'cmp', '1')``.
    """
    s = transliterate(str(value).strip())
    toks: list[str] = []
    for t in _TOKEN_SPLIT.findall(s):
        if t.isdigit():
            t = t.lstrip("0") or "0"
        toks.append(t)
    return tuple(toks)


def initials(tokens: tuple[str, ...]) -> tuple[str, ...]:
    """Abbreviate alphabetic tokens to their first letter (numbers kept)."""
    return tuple(t if t.isdigit() else t[0] for t in tokens)


def numeric_tokens(tokens: tuple[str, ...]) -> tuple[str, ...]:
    return tuple(t for t in tokens if t.isdigit())


def slugify(s: str, max_len: int = 48) -> str:
    """Safe SQL identifier fragment (lower snake case, ASCII, never empty)."""
    k = norm_key(s)[:max_len].strip("_")
    if not k:
        k = "x"
    if k[0].isdigit():
        k = "t_" + k
    return k


def quote_ident(name: str) -> str:
    """Quote an identifier for DuckDB SQL."""
    return '"' + str(name).replace('"', '""') + '"'
