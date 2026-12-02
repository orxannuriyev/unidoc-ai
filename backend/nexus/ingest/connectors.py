"""Read-only connectors: pull a snapshot from a database or a REST API into the normal ingestion path.

Nothing is ever written to the remote system:

* database — the query must be ONE ``SELECT`` / ``WITH`` statement (parsed with sqlglot; any write, DDL, COPY,
  PRAGMA, ATTACH, multiple statements ... is rejected), the connection is opened read-only where the driver allows
  it (SQLite ``mode=ro``; PostgreSQL ``SET TRANSACTION READ ONLY`` + statement timeout) and the transaction is
  always rolled back;
* REST — HTTP GET only, with timeout and a size cap; ``file:`` and cloud-metadata addresses are refused.

The result is written as a CSV / JSON snapshot and registered as an ordinary source (provenance in its note), so
mapping, quality checks, lineage and answers work exactly as for uploaded files. Secrets are never stored in clear
text: ``${ENV:NAME}`` placeholders in a DSN or header are resolved from the environment at sync time.
"""
from __future__ import annotations

import csv
import io
import ipaddress
import json
import os
import re
import secrets
import socket
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Literal
from urllib.parse import urlparse

from pydantic import BaseModel, Field

MAX_ROWS = 200_000
MAX_BYTES = 50 * 1024 * 1024
TIMEOUT_S = 30
_ENV = re.compile(r"\$\{ENV:([A-Z0-9_]+)\}")
_LOCK = threading.Lock()


class ConnectorError(ValueError):
    pass


class Connector(BaseModel):
    id: str = Field(default_factory=lambda: f"con_{secrets.token_hex(5)}")
    name: str = Field(min_length=2, max_length=60)
    kind: Literal["database", "rest"]
    dsn: str | None = Field(default=None, description="SQLAlchemy URL; secrets as ${ENV:NAME}")
    query: str | None = None
    url: str | None = None
    headers: dict[str, str] = Field(default_factory=dict)
    records_path: str | None = Field(default=None, description="dotted path to the record array in the JSON reply")
    auth_user: str | None = Field(default=None, description="HTTP Basic login (1C / SAP OData)")
    auth_password: str | None = Field(default=None, description="HTTP Basic password; use ${ENV:NAME}")
    created_by: str = "user"
    created_at: str = Field(default_factory=lambda: datetime.now(timezone.utc).isoformat(timespec="seconds"))
    last_sync: dict[str, Any] | None = None

    def public(self) -> dict[str, Any]:
        d = self.model_dump()
        if d.get("dsn"):
            d["dsn"] = re.sub(r"(://[^:/@]+:)[^@]+@", r"\1***@", d["dsn"])          # mask inline passwords
        d["headers"] = {k: ("***" if not _ENV.search(v) else v) for k, v in (d.get("headers") or {}).items()}
        if d.get("auth_password") and not _ENV.search(d["auth_password"]):
            d["auth_password"] = "***"
        return d


def _env(s: str) -> str:
    def rep(m: re.Match[str]) -> str:
        v = os.environ.get(m.group(1))
        if v is None:
            raise ConnectorError(f"environment variable {m.group(1)} is not set")
        return v
    return _ENV.sub(rep, s)


# ------------------------------------------------------------------------------------------------- database
_WRITE = re.compile(r"\b(insert|update|delete|merge|upsert|create|alter|drop|truncate|grant|revoke|copy|attach|detach|"
                    r"pragma|vacuum|call|exec|execute|lock|set|reset|comment|refresh|replace)\b", re.I)


def check_select_only(sql: str) -> str:
    """Return the single read-only statement or raise ConnectorError."""
    import sqlglot  # noqa: PLC0415
    from sqlglot import exp  # noqa: PLC0415

    text = (sql or "").strip().rstrip(";").strip()
    if not text:
        raise ConnectorError("empty query")
    try:
        stmts = [s for s in sqlglot.parse(text) if s is not None]
    except Exception as e:  # noqa: BLE001
        raise ConnectorError(f"query could not be parsed: {e}") from e
    if len(stmts) != 1:
        raise ConnectorError("exactly one statement is allowed")
    root = stmts[0]
    if not isinstance(root, (exp.Select, exp.Union, exp.Except, exp.Intersect)) and not (
            isinstance(root, exp.With) or (root.args.get("with") is not None and isinstance(root, exp.Select))):
        raise ConnectorError("only SELECT queries are allowed")
    bad = (exp.Insert, exp.Update, exp.Delete, exp.Create, exp.Drop, exp.Alter, exp.Command, exp.Merge)
    if any(isinstance(n, bad) for n in root.walk()):
        raise ConnectorError("the query contains a write or DDL operation")
    # belt and braces: keywords outside string literals
    stripped = re.sub(r"'(?:[^']|'')*'", "''", text)
    m = _WRITE.search(stripped)
    if m and m.group(1).lower() not in ("replace",):
        raise ConnectorError(f"keyword not allowed in a read-only query: {m.group(1)}")
    return text


def _readonly_engine(dsn: str) -> Any:
    from sqlalchemy import create_engine, event  # noqa: PLC0415

    url = _env(dsn)
    if url.startswith("sqlite:///") and "mode=ro" not in url:
        path = url[len("sqlite:///"):]
        url = f"sqlite:///file:{path}?mode=ro&uri=true"
    eng = create_engine(url, pool_pre_ping=True)
    if eng.dialect.name == "postgresql":
        @event.listens_for(eng, "begin")
        def _ro(conn: Any) -> None:  # noqa: ANN401
            conn.exec_driver_sql(f"SET TRANSACTION READ ONLY")
            conn.exec_driver_sql(f"SET LOCAL statement_timeout = {TIMEOUT_S * 1000}")
    return eng


def fetch_database(c: Connector, limit: int = MAX_ROWS) -> tuple[list[str], list[list[Any]]]:
    from sqlalchemy import text  # noqa: PLC0415

    if not c.dsn or not c.query:
        raise ConnectorError("a database connector needs a connection URL and a query")
    sql = check_select_only(c.query)
    eng = _readonly_engine(c.dsn)
    try:
        with eng.connect() as conn:
            trans = conn.begin()
            try:
                res = conn.execute(text(sql))
                cols = list(res.keys())
                rows = [list(r) for r in res.fetchmany(limit + 1)]
            finally:
                trans.rollback()       # read-only: never commit anything
    finally:
        eng.dispose()
    if len(rows) > limit:
        raise ConnectorError(f"more than {limit} rows; narrow the query")
    return cols, rows


# ------------------------------------------------------------------------------------------------- REST
def _safe_url(url: str) -> str:
    u = urlparse(url)
    if u.scheme not in ("http", "https") or not u.hostname:
        raise ConnectorError("only http(s) URLs are allowed")
    try:
        for info in socket.getaddrinfo(u.hostname, None):
            ip = ipaddress.ip_address(info[4][0])
            if ip.is_link_local or str(ip) in ("169.254.169.254", "fd00:ec2::254"):
                raise ConnectorError("link-local / cloud-metadata addresses are not allowed")
    except socket.gaierror as e:
        raise ConnectorError(f"host not found: {u.hostname}") from e
    return url


def _dig(obj: Any, path: str | None) -> Any:
    if not path:
        return obj
    for part in path.split("."):
        if isinstance(obj, dict) and part in obj:
            obj = obj[part]
        else:
            raise ConnectorError(f"records path '{path}' not found in the reply")
    return obj


MAX_PAGES = 50
_NEXT_KEYS = ("@odata.nextLink", "odata.nextLink", "__next", "next", "nextLink", "next_page_url")


def _get_json(cl: Any, url: str, headers: dict[str, str], total: list[int]) -> Any:
    with cl.stream("GET", url, headers=headers) as r:
        if r.status_code in (401, 403):
            raise ConnectorError(f"HTTP {r.status_code}: access denied — check the login / token")
        if r.status_code >= 400:
            raise ConnectorError(f"HTTP {r.status_code} from the API")
        buf = bytearray()
        for chunk in r.iter_bytes():
            buf += chunk
            total[0] += len(chunk)
            if total[0] > MAX_BYTES:
                raise ConnectorError("reply larger than the size limit")
    try:
        return json.loads(bytes(buf).decode("utf-8-sig"))
    except Exception as e:  # noqa: BLE001
        raise ConnectorError("the API did not return JSON") from e


def _records(data: Any, path: str | None) -> Any:
    if path:
        return _dig(data, path)
    if isinstance(data, list):
        return data
    if isinstance(data, dict):
        # OData (1C, SAP, Dynamics): {"value": [...]} / {"d": {"results": [...]}}; else the first list of objects
        if isinstance(data.get("value"), list):
            return data["value"]
        d = data.get("d")
        if isinstance(d, dict) and isinstance(d.get("results"), list):
            return d["results"]
        for v in data.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return v
    return data


def _next_link(data: Any, base: str) -> str | None:
    from urllib.parse import urljoin  # noqa: PLC0415

    if not isinstance(data, dict):
        return None
    for src in (data, data.get("d") if isinstance(data.get("d"), dict) else {}):
        for k in _NEXT_KEYS:
            v = src.get(k)
            if isinstance(v, str) and v:
                return urljoin(base, v)
    links = data.get("links") if isinstance(data.get("links"), dict) else {}
    v = links.get("next")
    return urljoin(base, v) if isinstance(v, str) and v else None


def fetch_rest(c: Connector) -> tuple[list[str], list[list[Any]], bytes]:
    """GET only. Follows standard next-page links (OData @odata.nextLink, ``next``) up to MAX_PAGES; records are
    found automatically for OData / list replies, or at ``records_path``."""
    import httpx  # noqa: PLC0415

    if not c.url:
        raise ConnectorError("a REST connector needs a URL")
    url = _safe_url(c.url)
    headers = {"Accept": "application/json", **{k: _env(v) for k, v in (c.headers or {}).items()}}
    recs: list[Any] = []
    total = [0]
    pages = 0
    host = urlparse(url).hostname
    auth = httpx.BasicAuth(_env(c.auth_user), _env(c.auth_password or "")) if c.auth_user else None
    with httpx.Client(timeout=TIMEOUT_S, follow_redirects=False, auth=auth) as cl:
        while url and pages < MAX_PAGES and len(recs) < MAX_ROWS:
            data = _get_json(cl, url, headers, total)
            page = _records(data, c.records_path)
            if not isinstance(page, list):
                raise ConnectorError("expected a list of JSON objects (set the records path)")
            recs.extend(page)
            pages += 1
            nxt = _next_link(data, url)
            if nxt and urlparse(nxt).hostname != host:
                raise ConnectorError("next-page link points to another host; refused")
            url = _safe_url(nxt) if nxt else None
    buf = json.dumps(recs, ensure_ascii=False, default=str).encode("utf-8")
    if not recs or not isinstance(recs[0], dict):
        raise ConnectorError("expected a list of JSON objects (set the records path)")
    cols = list(dict.fromkeys(k for r in recs[:2000] for k in r))
    rows = [[r.get(k) for k in cols] for r in recs[:MAX_ROWS]]
    return cols, rows, bytes(buf)


# ------------------------------------------------------------------------------------------------- store + sync
class ConnectorStore:
    def __init__(self, path: Path):
        self.path = Path(path)

    def load(self) -> list[Connector]:
        if not self.path.is_file():
            return []
        try:
            return [Connector.model_validate(x) for x in json.loads(self.path.read_text(encoding="utf-8"))]
        except Exception:  # noqa: BLE001
            return []

    def save(self, items: list[Connector]) -> None:
        with _LOCK:
            tmp = self.path.with_suffix(".tmp")
            tmp.write_text(json.dumps([c.model_dump() for c in items], indent=2, ensure_ascii=False), encoding="utf-8")
            tmp.replace(self.path)


def preview(c: Connector, n: int = 20) -> dict[str, Any]:
    cols, rows = (fetch_database(c, limit=MAX_ROWS) if c.kind == "database" else fetch_rest(c)[:2])
    return {"columns": cols, "rows": [[None if v is None else str(v) for v in r] for r in rows[:n]], "row_count": len(rows)}


def snapshot_bytes(c: Connector) -> tuple[str, bytes, int]:
    """(file name, content, rows) of a fresh read-only snapshot."""
    stamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%SZ")
    safe = re.sub(r"[^A-Za-z0-9_-]+", "_", c.name).strip("_")[:40] or c.id
    if c.kind == "database":
        cols, rows = fetch_database(c)
        out = io.StringIO()
        w = csv.writer(out)
        w.writerow(cols)
        for r in rows:
            w.writerow(["" if v is None else (v.isoformat() if hasattr(v, "isoformat") else v) for v in r])
        return f"{safe}_{stamp}.csv", out.getvalue().encode("utf-8"), len(rows)
    cols, rows, raw = fetch_rest(c)
    recs = [dict(zip(cols, r)) for r in rows]
    return f"{safe}_{stamp}.json", json.dumps(recs, ensure_ascii=False, default=str).encode("utf-8"), len(rows)
