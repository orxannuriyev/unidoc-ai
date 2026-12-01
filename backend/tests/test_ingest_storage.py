"""Storage: upload validation, source registry + synthetic manifest, versioned warehouse, audit log, AppContext."""
from __future__ import annotations

import importlib.util
import io
import json
import zipfile
from pathlib import Path

import duckdb
import pytest

from nexus.core.audit import AuditLog, audit_event
from nexus.core.context import AppContext, register_loader
from nexus.storage.overrides import AliasOverride, OverrideStore
from nexus.storage.sources import SourceRegistry, load_synthetic_manifest, store_upload
from nexus.storage.uploads import UploadRejected, check_zip_container, ensure_within, sanitize_filename, validate_upload
from nexus.storage.warehouse import NoWarehouseError, WarehouseError, WarehouseManager

_spec = importlib.util.spec_from_file_location(
    "ingest_fx", Path(__file__).parent / "fixtures" / "ingest" / "build_fixtures.py")
fx = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(fx)  # type: ignore[union-attr]


# ----------------------------------------------------------------------------- uploads
@pytest.mark.parametrize("raw,safe", [
    ("../../etc/passwd.csv", "passwd.csv"),
    ("..\\..\\windows\\evil.xlsx", "evil.xlsx"),
    ("Avadanlıq siyahısı.xlsx", "Avadanliq siyahisi.xlsx"),
    ("con.csv", "_con.csv"),
    ("a\x00b.CSV", "ab.csv"),
])
def test_sanitize_filename(raw, safe):
    assert sanitize_filename(raw) == safe


def test_validate_upload_rules():
    assert validate_upload("data.parquet", 10).kind == "tabular"
    assert validate_upload("manual.pdf", 10).kind == "document"
    for name, size in (("x.exe", 10), ("x.zip", 10), ("x.csv", 0), ("x.csv", 300 * 1024 * 1024)):
        with pytest.raises(UploadRejected):
            validate_upload(name, size, max_mb=200)
    with pytest.raises(UploadRejected):
        ensure_within(Path("/tmp/uploads"), Path("/tmp/uploads/../secrets"))


def test_zip_bomb_and_nested_archives_rejected(tmp_path):
    bomb = tmp_path / "bomb.xlsx"
    with zipfile.ZipFile(bomb, "w", compression=zipfile.ZIP_DEFLATED) as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("xl/big.xml", b"0" * 20_000_000)
    with pytest.raises(UploadRejected, match="zip bomb"):
        check_zip_container(bomb)
    nested = tmp_path / "nested.docx"
    with zipfile.ZipFile(nested, "w") as z:
        z.writestr("[Content_Types].xml", "<x/>")
        z.writestr("inner.zip", b"PK")
    with pytest.raises(UploadRejected, match="nested"):
        check_zip_container(nested)
    trav = tmp_path / "trav.xlsx"
    with zipfile.ZipFile(trav, "w") as z:
        z.writestr("../evil.xml", "x")
    with pytest.raises(UploadRejected, match="unsafe"):
        check_zip_container(trav)


def test_store_upload_end_to_end(tmp_path):
    s = fx.make_settings(tmp_path / "var")
    rec = store_upload("../../Downtime Log.csv", b"id,machine\n1,M1\n", settings=s, actor="alice")
    assert rec.origin == "upload" and rec.file_name == "Downtime Log.csv" and rec.source_id == "downtime_log_csv"
    assert Path(rec.path).parent == Path(s.uploads_dir).resolve()
    assert len(rec.sha256) == 64
    with pytest.raises(UploadRejected):
        store_upload("fake.xlsx", b"not a zip", settings=s)
    with pytest.raises(UploadRejected):
        store_upload("a.csv", io.BytesIO(b"PK\x03\x04zip"), settings=s)
    assert not [p for p in Path(s.uploads_dir).iterdir() if p.name.startswith(".")]   # no partial files left
    log = AuditLog(s.audit_log_path).read(action="upload")
    assert log and log[0]["actor"] == "alice" and log[0]["target"] == rec.source_id


# ----------------------------------------------------------------------------- registry
def test_registry_with_synthetic_manifest(tmp_path):
    data = tmp_path / "raw"
    fx.build(data)
    reg = SourceRegistry(tmp_path / "var" / "sources.json")
    recs = reg.register_directory(data)
    names = {r.file_name for r in recs}
    assert "_SYNTHETIC_MANIFEST.json" not in names and "downtime_log.csv" in names
    assert all(r.synthetic for r in recs)
    # re-registering keeps ids stable
    again = reg.register_directory(data)
    assert [r.source_id for r in again] == [r.source_id for r in recs]
    assert reg.unregister(recs[0].source_id) and reg.get(recs[0].source_id) is None
    assert load_synthetic_manifest(tmp_path) is None


def test_manifest_shapes(tmp_path):
    (tmp_path / "_SYNTHETIC_MANIFEST.json").write_text(json.dumps(
        {"files": {"a.csv": {"synthetic": False}, "b.csv": {}}}), encoding="utf-8")
    default, flags = load_synthetic_manifest(tmp_path)
    assert default is True and flags == {"a.csv": False, "b.csv": True}


# ----------------------------------------------------------------------------- warehouse
def _stage_db(mgr: WarehouseManager, value: int) -> str:
    st = mgr.create_staging()
    con = duckdb.connect(str(st.db_path))
    con.execute("CREATE TABLE t AS SELECT ? AS v", [value])
    con.close()
    return mgr.publish(st)


def test_versioned_publish_readonly_and_rollback(tmp_path):
    mgr = WarehouseManager(tmp_path / "wh")
    assert mgr.current_version() is None
    with pytest.raises(NoWarehouseError):
        mgr.connect()
    assert _stage_db(mgr, 1) == "v1" and _stage_db(mgr, 2) == "v2"
    assert mgr.current_version() == "v2" and mgr.list_versions() == ["v1", "v2"]
    with mgr.connection() as con:
        assert con.execute("SELECT v FROM t").fetchone()[0] == 2
        with pytest.raises(duckdb.Error):
            con.execute("CREATE TABLE x (a INT)")
        with pytest.raises(duckdb.Error):
            con.execute(f"SELECT * FROM read_csv('{tmp_path / 'x.csv'}')")
        with pytest.raises(duckdb.Error):
            con.execute("SET enable_external_access = true")
    mgr.set_current("v1")
    with mgr.connection() as con:
        assert con.execute("SELECT v FROM t").fetchone()[0] == 1
    with pytest.raises(WarehouseError):
        mgr.version_dir("../etc")
    st = mgr.create_staging()
    with pytest.raises(WarehouseError):
        mgr.publish(st)                         # empty staging area refuses to publish
    mgr.discard_staging(st)
    assert mgr.next_version() == "v3"


# ----------------------------------------------------------------------------- audit
def test_audit_log_hash_chain_and_redaction(tmp_path):
    log = AuditLog(tmp_path / "audit.jsonl")
    log.append("build", actor="u1", details={"api_key": "sk-secret", "n": 3})
    log.append("alias.confirm", actor="u2", target="equipment:X")
    ok, msg = log.verify()
    assert ok, msg
    entries = log.read()
    assert [e["seq"] for e in entries] == [2, 1]
    assert entries[1]["details"]["api_key"] == "[REDACTED]"
    lines = (tmp_path / "audit.jsonl").read_text().splitlines()
    tampered = json.loads(lines[0])
    tampered["actor"] = "mallory"
    (tmp_path / "audit.jsonl").write_text(json.dumps(tampered) + "\n" + lines[1] + "\n")
    assert log.verify()[0] is False


def test_audit_event_helper(tmp_path):
    s = fx.make_settings(tmp_path / "var")
    assert audit_event("agent.tool_call", actor="agent", target="sql_query", settings=s)["seq"] == 1


# ----------------------------------------------------------------------------- overrides + context
def test_override_store_roundtrip(tmp_path):
    st = OverrideStore(tmp_path / "overrides.json")
    st.update("entity_aliases", AliasOverride(entity_type="equipment", alias="X", canonical_id="M-1"))
    ov = st.load()
    assert ov.alias_decisions()[("equipment", "X")] == {"M-1": "confirmed"}
    assert st.remove("entity_aliases", lambda o: o.alias == "X") == 1 and not st.load().entity_aliases


def test_app_context_without_and_with_warehouse(tmp_path):
    s = fx.make_settings(tmp_path / "var")
    ctx = AppContext(s)
    assert ctx.version is None and not ctx.has_warehouse
    with pytest.raises(NoWarehouseError):
        ctx.connect()
    assert ctx.graph is None                       # no artefact -> None, never an exception
    mgr = WarehouseManager(s.warehouse_dir)
    _stage_db(mgr, 7)
    ctx.refresh()
    assert ctx.version == "v1"
    con = ctx.connect()
    assert con.execute("SELECT v FROM t").fetchone()[0] == 7
    con.close()
    register_loader("doc_index", lambda c: {"loaded_from": str(c.version_dir)})
    try:
        assert ctx.doc_index == {"loaded_from": str(ctx.version_dir)}
    finally:
        from nexus.core import context as _c

        _c._LOADERS.pop("doc_index", None)
    _stage_db(mgr, 8)
    assert ctx.version == "v1"                     # pinned until refresh
    assert ctx.refresh().version == "v2"


@pytest.mark.parametrize("raw,safe", [
    ("файл.csv", "fayl.csv"),
    ("Отчет за май.xlsx", "Otchet za may.xlsx"),
    ("名前.csv", "upload.csv"),
    ("..\\..\\Простои.CSV", "Prostoi.csv"),
])
def test_sanitize_filename_non_latin_stems_keep_their_extension(raw, safe):
    assert sanitize_filename(raw) == safe


def test_store_upload_accepts_cyrillic_and_cjk_names(tmp_path):
    s = fx.make_settings(tmp_path / "var")
    for name in ("файл.csv", "名前.csv"):
        rec = store_upload(name, b"a,b\n1,2\n", settings=s)
        assert rec.file_name == sanitize_filename(name) and Path(rec.path).suffix == ".csv"
        assert Path(rec.path).parent == Path(s.uploads_dir).resolve()
