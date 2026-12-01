"""Upload validation: extension allowlist, size limit, filename sanitization,
no path traversal, content sniffing and zip-bomb protection.

Archives are never accepted as data. ``.xlsx``/``.docx`` are ZIP containers by
format, so their central directory is inspected (entry count, total
uncompressed size, compression ratio, nested archives, unsafe member names)
*before* any parser touches them.
"""
from __future__ import annotations

import re
import unicodedata
import zipfile
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath

DEFAULT_ALLOWED_EXT: tuple[str, ...] = (
    ".csv", ".tsv", ".xlsx", ".xls", ".json", ".jsonl", ".parquet", ".pdf", ".md", ".txt", ".docx",
)
TABULAR_EXT = {".csv", ".tsv", ".xlsx", ".xls", ".json", ".jsonl", ".parquet"}
DOCUMENT_EXT = {".pdf", ".md", ".txt", ".docx"}

ZIP_MAX_ENTRIES = 5000
ZIP_MAX_RATIO = 120.0                    # uncompressed / compressed, per entry and overall
ZIP_MAX_UNCOMPRESSED = 1024 * 1024 * 1024  # 1 GiB
_NESTED_ARCHIVE_EXT = (".zip", ".gz", ".tgz", ".bz2", ".xz", ".7z", ".rar", ".tar", ".jar", ".xlsx", ".docx")
_SAFE_NAME = re.compile(r"[^A-Za-z0-9._\- ]+")
_WINDOWS_RESERVED = {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)), *(f"lpt{i}" for i in range(1, 10))}


class UploadRejected(ValueError):
    """Raised with a user-presentable reason when an upload is refused."""


@dataclass(frozen=True)
class ValidatedUpload:
    safe_name: str
    ext: str
    kind: str          # "tabular" | "document"
    size_bytes: int


def file_kind(ext: str) -> str:
    return "document" if ext.lower() in DOCUMENT_EXT else "tabular"


_EXT_RE = re.compile(r"\.([A-Za-z0-9]{1,10})$")


def _translit_char(ch: str) -> str:
    """Cyrillic letter -> Latin (case kept); other characters unchanged."""
    if not ("\u0400" <= ch <= "\u04ff"):
        return ch
    try:
        from nexus.ingest.text import transliterate
    except Exception:  # pragma: no cover - ingest is part of the backend package
        return ch
    t = transliterate(ch)
    return t.capitalize() if ch.isupper() else t


def sanitize_filename(name: str, max_len: int = 120) -> str:
    """Strip directories, control chars and unsafe characters; keep the extension.

    ``'../../etc/passwd.csv' -> 'passwd.csv'``; ``'Avadanlıq siyahısı.xlsx' -> 'Avadanliq siyahisi.xlsx'``;
    ``'Отчет.xlsx' -> 'Otchet.xlsx'``; ``'名前.csv' -> 'upload.csv'``. The extension is split off
    BEFORE the stem is sanitised, so a stem without any ASCII letters never swallows the dot.
    The original name is kept separately as the display name (``SourceRecord.file_name``).
    """
    if not name or not str(name).strip():
        raise UploadRejected("empty filename")
    # take the last path component under both POSIX and Windows semantics
    base = PureWindowsPath(PurePosixPath(str(name)).name).name
    base = "".join(_translit_char(ch) for ch in base)
    base = unicodedata.normalize("NFKD", base)
    base = base.translate(str.maketrans({"ı": "i", "ə": "e", "Ə": "E", "İ": "I"}))
    base = "".join(ch for ch in base if not unicodedata.combining(ch) and ch.isprintable()).strip()
    if not base.strip(" ._"):
        raise UploadRejected("filename has no safe characters")
    m = _EXT_RE.search(base)
    stem, ext = (base[: m.start()], m.group(1)) if m else (base, "")
    stem = _SAFE_NAME.sub("_", stem).strip(" ._")
    if not stem or not re.search(r"[A-Za-z0-9]", stem):
        stem = "upload"
    if stem.lower() in _WINDOWS_RESERVED:
        stem = f"_{stem}"
    ext = ext.lower()
    stem = stem[: max(1, max_len - len(ext) - 1)]
    return f"{stem}.{ext}" if ext else stem


def check_zip_container(path: Path, *, required_member: str | None = None) -> None:
    """Reject zip bombs, nested archives and path-traversal member names."""
    try:
        zf = zipfile.ZipFile(path)
    except zipfile.BadZipFile as e:
        raise UploadRejected(f"corrupt container: {e}") from e
    with zf:
        infos = zf.infolist()
        if len(infos) > ZIP_MAX_ENTRIES:
            raise UploadRejected(f"container has too many entries ({len(infos)})")
        total = 0
        names = set()
        for info in infos:
            n = info.filename
            names.add(n)
            if n.startswith(("/", "\\")) or ".." in PurePosixPath(n).parts or ":" in n:
                raise UploadRejected(f"unsafe member name in container: {n!r}")
            low = n.lower()
            if low.endswith(_NESTED_ARCHIVE_EXT) and not low.endswith((".xml", ".rels")):
                raise UploadRejected(f"nested archive not allowed: {n!r}")
            total += info.file_size
            if info.compress_size > 0 and info.file_size / info.compress_size > ZIP_MAX_RATIO and info.file_size > 1_000_000:
                raise UploadRejected("suspicious compression ratio (possible zip bomb)")
        if total > ZIP_MAX_UNCOMPRESSED:
            raise UploadRejected("container expands beyond the allowed size")
        compressed = sum(i.compress_size for i in infos) or 1
        if total / compressed > ZIP_MAX_RATIO and total > 10_000_000:
            raise UploadRejected("suspicious overall compression ratio (possible zip bomb)")
        if required_member and required_member not in names:
            raise UploadRejected(f"not a valid Office file (missing {required_member})")


def sniff_content(path: Path, ext: str) -> None:
    """Check that the bytes look like the declared format."""
    with open(path, "rb") as fh:
        head = fh.read(8192)
    if ext in (".xlsx", ".docx"):
        if not head.startswith(b"PK\x03\x04"):
            raise UploadRejected(f"{ext} file is not a valid Office Open XML container")
        check_zip_container(path, required_member="[Content_Types].xml")
    elif ext == ".xls":
        if not head.startswith(b"\xd0\xcf\x11\xe0\xa1\xb1\x1a\xe1"):
            raise UploadRejected(".xls file has an invalid signature")
    elif ext == ".pdf":
        if b"%PDF-" not in head[:1024]:
            raise UploadRejected("not a PDF file")
    elif ext == ".parquet":
        if not head.startswith(b"PAR1"):
            raise UploadRejected("not a Parquet file")
        with open(path, "rb") as fh:
            fh.seek(-4, 2)
            if fh.read(4) != b"PAR1":
                raise UploadRejected("truncated Parquet file")
    else:  # text formats
        if head.startswith(b"PK\x03\x04") or head.startswith(b"\x1f\x8b") or head.startswith(b"7z\xbc\xaf"):
            raise UploadRejected("archives are not accepted")
        if b"\x00" in head and not head.startswith((b"\xff\xfe", b"\xfe\xff")):
            raise UploadRejected("binary content in a text file")


def validate_upload(
    filename: str,
    size_bytes: int,
    *,
    max_mb: int = 200,
    allowed_ext: tuple[str, ...] = DEFAULT_ALLOWED_EXT,
) -> ValidatedUpload:
    """Validate name/extension/size *before* the bytes are stored."""
    safe = sanitize_filename(filename)
    ext = Path(safe).suffix.lower()
    if ext not in {e.lower() for e in allowed_ext}:
        raise UploadRejected(f"file type {ext or '(none)'} not allowed")
    if size_bytes <= 0:
        raise UploadRejected("empty file")
    if size_bytes > max_mb * 1024 * 1024:
        raise UploadRejected(f"file exceeds the {max_mb} MB limit")
    return ValidatedUpload(safe_name=safe, ext=ext, kind=file_kind(ext), size_bytes=size_bytes)


def ensure_within(base: Path, candidate: Path) -> Path:
    """Resolve ``candidate`` and refuse anything outside ``base`` (path traversal guard)."""
    b = base.resolve()
    c = candidate.resolve()
    if c != b and b not in c.parents:
        raise UploadRejected("path escapes the upload directory")
    return c
