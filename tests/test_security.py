"""The API runs pasted code locally, so it must not let any website drive it:
CORS stays on a localhost whitelist and the dev servers bind to 127.0.0.1."""

import os
import sys

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


class TestLocalOnlyExposure:
    def test_foreign_origin_is_not_allowed(self):
        from fastapi.testclient import TestClient
        from api.server import app
        client = TestClient(app)
        r = client.get("/api/health", headers={"Origin": "http://evil.example"})
        assert "access-control-allow-origin" not in {k.lower() for k in r.headers}
        r = client.options(
            "/api/analyze_bundle",
            headers={
                "Origin": "http://evil.example",
                "Access-Control-Request-Method": "POST",
            },
        )
        assert "access-control-allow-origin" not in {k.lower() for k in r.headers}

    def test_local_frontend_origin_is_allowed(self):
        from fastapi.testclient import TestClient
        from api.server import app
        client = TestClient(app)
        r = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
        assert r.headers.get("access-control-allow-origin") == "http://localhost:5173"

    def test_wildcard_origin_is_not_configured(self):
        from api.server import _allowed_origins
        assert "*" not in _allowed_origins
        assert all(o.startswith("http://localhost") or o.startswith("http://127.0.0.1")
                   for o in _allowed_origins)

    def test_launch_scripts_bind_loopback_only(self):
        root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        for name in ("start_frontend.sh", "start_frontend.bat"):
            with open(os.path.join(root, name), "r", encoding="utf-8") as f:
                text = f.read()
            assert "127.0.0.1" in text, name
            assert "0.0.0.0" not in text, name
