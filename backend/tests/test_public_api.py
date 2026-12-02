"""Public integration API: key lifecycle, authentication, read-only ask, AI permission."""
from nexus.api.routers import public_api as P


def test_key_hash_and_public_view():
    k = {"id": "key_1", "name": "ERP", "prefix": "udai_abc…", "hash": P._hash("secret"), "created_at": "x",
         "created_by": "u", "last_used": None, "uses": 0, "revoked_at": None, "allow_ai": False}
    assert "hash" not in P._public(k) and P._hash("secret") != "secret"


def test_v1_requires_key(tmp_path):
    from tests.api_support import client_for, make_settings
    c = client_for(make_settings(tmp_path / "var"))
    assert c.get("/api/v1/health").status_code == 401
    assert c.get("/api/v1/health", headers={"X-API-Key": "nope"}).status_code == 401
    r = c.post("/api/integration/keys", json={"name": "ERP portal"})
    key = r.json()["key"]
    assert c.get("/api/v1/health", headers={"Authorization": f"Bearer {key}"}).status_code == 200
    assert c.post("/api/v1/ask", headers={"X-API-Key": key}, json={"question": "x", "mode": "ai"}).status_code == 403
    kid = r.json()["id"]
    c.post(f"/api/integration/keys/{kid}/revoke")
    assert c.get("/api/v1/health", headers={"X-API-Key": key}).status_code == 401
