"""HTTP API: auth, RBAC, validation, API keys, ingestion, rate limits (a real 429 per route group),
backpressure, incidents, detector config, health and the live SSE stream."""

import json
import threading
import time
from collections.abc import Iterator
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi.testclient import TestClient

from app.core.config import get_settings
from app.core.db import get_sessionmaker
from app.core.redis import get_redis
from app.detection.engine import DetectionEngine
from app.main import create_app
from app.pipeline import metrics
from app.pipeline.consumer import StreamConsumer
from tests.conftest import auth, promote, register

NGINX = [f'10.0.0.{i} - - [06/Dec/2026:10:00:0{i % 10} +0000] "POST /api/checkout HTTP/1.1" 503 12 "-" "curl/8" 0.5' for i in range(5)]


def workspace(client: TestClient) -> dict[str, Any]:
    admin = register(client, "admin@x.io")
    analyst = register(client, "analyst@x.io")
    viewer = register(client, "viewer@x.io")
    promote(client, admin["token"], analyst["id"], "ANALYST")
    res = client.post("/api/api-keys", json={"name": "shipper"}, headers=auth(admin["token"]))
    assert res.status_code == 201, res.text
    client.cookies.clear()
    return {"admin": admin, "analyst": analyst, "viewer": viewer, "key": res.json()["key"], "keyId": res.json()["apiKey"]["id"]}


def drain_stream() -> int:
    return StreamConsumer(get_settings(), get_sessionmaker(), get_redis(), name="test-consumer").step(block_ms=None)


def limited(monkeypatch: pytest.MonkeyPatch, **env: str) -> TestClient:
    for k, v in env.items():
        monkeypatch.setenv(k, v)
    # Fixed-window limits reset on minute boundaries: pin the clock so a test can't straddle one.
    import app.core.ratelimit as rl

    frozen = (time.time() // 60) * 60 + 30
    monkeypatch.setattr(rl, "now", lambda: frozen)
    get_settings.cache_clear()
    r = get_redis()
    for k in r.scan_iter(match="lad:test:rl:*"):  # start the limited client with fresh windows
        r.delete(k)
    return TestClient(create_app())


class TestAuth:
    def test_first_user_is_admin_then_viewers(self, client: TestClient) -> None:
        assert register(client, "a@x.io")["role"] == "ADMIN"
        assert register(client, "b@x.io")["role"] == "VIEWER"

    def test_validation_duplicates_and_bad_credentials(self, client: TestClient) -> None:
        register(client, "a@x.io")
        assert client.post("/api/auth/register", json={"email": "A@x.io", "name": "A", "password": "Passw0rd!"}).status_code == 409
        weak = client.post("/api/auth/register", json={"email": "c@x.io", "name": "C", "password": "password"})
        assert weak.status_code == 400 and weak.json()["error"] == {
            "code": "VALIDATION_ERROR",
            "message": "Request validation failed",
            "details": [{"path": "password", "message": "Password must contain a letter and a number"}],
        }
        extra = client.post("/api/auth/register", json={"email": "d@x.io", "name": "D", "password": "Passw0rd!", "role": "ADMIN"})
        assert extra.status_code == 400  # unknown fields are rejected, not silently ignored
        assert client.post("/api/auth/login", json={"email": "a@x.io", "password": "Wrong1234"}).status_code == 401
        client.cookies.clear()
        assert client.get("/api/overview").json()["error"]["code"] == "UNAUTHORIZED"
        assert client.get("/api/overview", headers=auth("forged.token.value")).status_code == 401

    def test_httponly_cookie_session_and_logout(self, client: TestClient) -> None:
        register(client, "a@x.io")
        res = client.post("/api/auth/login", json={"email": "a@x.io", "password": "Passw0rd!"})
        cookie = res.headers["set-cookie"].lower()
        assert "lad_session=" in cookie and "httponly" in cookie and "samesite=lax" in cookie
        assert client.get("/api/auth/me").json()["user"]["email"] == "a@x.io"
        client.post("/api/auth/logout")
        assert client.get("/api/auth/me").status_code == 401

    def test_unknown_route_is_structured_404(self, client: TestClient) -> None:
        assert client.get("/api/nope").json()["error"]["code"] == "NOT_FOUND"


class TestRbac:
    def test_admin_only_endpoints(self, client: TestClient) -> None:
        ws = workspace(client)
        for user, code in (("viewer", 403), ("analyst", 403), ("admin", 200)):
            assert client.get("/api/users", headers=auth(ws[user]["token"])).status_code == code
            assert client.get("/api/api-keys", headers=auth(ws[user]["token"])).status_code == code
            assert client.patch("/api/detector/config", json={"zThreshold": 7}, headers=auth(ws[user]["token"])).status_code == code
        assert client.get("/api/detector/config", headers=auth(ws["viewer"]["token"])).status_code == 200

    def test_cannot_demote_last_admin(self, client: TestClient) -> None:
        ws = workspace(client)
        res = client.patch(f"/api/users/{ws['admin']['id']}/role", json={"role": "VIEWER"}, headers=auth(ws["admin"]["token"]))
        assert res.status_code == 400
        bad = client.patch(f"/api/users/{ws['viewer']['id']}/role", json={"role": "ROOT"}, headers=auth(ws["admin"]["token"]))
        assert bad.status_code == 400 and bad.json()["error"]["details"][0]["path"] == "role"

    def test_detector_config_partial_update(self, client: TestClient) -> None:
        ws = workspace(client)
        h = auth(ws["admin"]["token"])
        client.patch("/api/detector/config", json={"zThreshold": 8.5}, headers=h)
        cfg = client.patch("/api/detector/config", json={"seasonality": "daily"}, headers=h).json()["config"]
        assert cfg["zThreshold"] == 8.5 and cfg["seasonality"] == "daily" and cfg["minVolume"] == 20
        assert client.patch("/api/detector/config", json={"zThreshold": 0}, headers=h).status_code == 400
        assert client.patch("/api/detector/config", json={"bogus": 1}, headers=h).status_code == 400
        assert client.patch("/api/detector/config", json={"minBaselineBuckets": 500}, headers=h).status_code == 400


class TestApiKeysAndIngestion:
    def test_key_lifecycle(self, client: TestClient) -> None:
        ws = workspace(client)
        keys = client.get("/api/api-keys", headers=auth(ws["admin"]["token"])).json()["data"]
        assert len(keys) == 1 and ws["key"].startswith(keys[0]["prefix"]) and "key" not in keys[0] and "keyHash" not in keys[0]
        ok = client.post(
            "/api/ingest?format=nginx&service=edge",
            content="\n".join(NGINX),
            headers={"x-api-key": ws["key"], "content-type": "text/plain"},
        )
        assert ok.status_code == 202 and ok.json()["accepted"] == 5
        client.delete(f"/api/api-keys/{ws['keyId']}", headers=auth(ws["admin"]["token"]))
        revoked = client.post("/api/ingest", content=NGINX[0], headers={"x-api-key": ws["key"], "content-type": "text/plain"})
        assert revoked.status_code == 401 and revoked.json()["error"]["code"] == "INVALID_API_KEY"

    def test_ingest_end_to_end_through_the_stream(self, client: TestClient) -> None:
        ws = workspace(client)
        h = {"authorization": f"Bearer {ws['key']}"}
        assert (
            client.post(
                "/api/ingest?format=nginx&service=edge", content="\n".join(NGINX), headers={**h, "content-type": "text/plain"}
            ).status_code
            == 202
        )
        events = [
            {"level": "error", "message": f"Payment provider timeout after {n}ms", "service": "payments", "status": 504} for n in (100, 200)
        ]
        assert client.post("/api/ingest", json={"events": events}, headers=h).status_code == 202
        ndjson = "\n".join(json.dumps(e) for e in events)
        assert client.post("/api/ingest", content=ndjson, headers={**h, "content-type": "application/x-ndjson"}).status_code == 202
        assert drain_stream() == 3
        sigs = client.get("/api/signatures?sort=total", headers=auth(ws["viewer"]["token"])).json()
        by_template = {s["template"]: s for s in sigs["data"]}
        assert (
            by_template["POST /api/checkout HTTP_503"]["totalCount"] == 5 and by_template["POST /api/checkout HTTP_503"]["level"] == "ERROR"
        )
        assert by_template["Payment provider timeout after <NUM>ms"]["totalCount"] == 4
        sid = by_template["Payment provider timeout after <NUM>ms"]["id"]
        detail = client.get(f"/api/signatures/{sid}", headers=auth(ws["viewer"]["token"])).json()
        assert detail["facets"]["status"] == [{"value": "504", "count": 4}] and len(detail["samples"]) >= 1
        sem = client.get("/api/signatures?q=payment%20timeout&semantic=true", headers=auth(ws["viewer"]["token"])).json()
        assert sem["data"][0]["id"] == sid and sem["data"][0]["similarity"] > 0.3
        assert client.get("/api/signatures?semantic=true", headers=auth(ws["viewer"]["token"])).status_code == 400
        pipe = client.get("/api/pipeline", headers=auth(ws["viewer"]["token"])).json()
        assert pipe["stream"]["pending"] == 0 and pipe["totals"]["in"] == 9 and pipe["totals"]["out"] == 9

    def test_session_ingestion_requires_analyst(self, client: TestClient) -> None:
        ws = workspace(client)
        body = {"lines": ["hello world"], "service": "manual"}
        assert client.post("/api/ingest", json=body, headers=auth(ws["viewer"]["token"])).status_code == 403
        assert client.post("/api/ingest", json=body, headers=auth(ws["analyst"]["token"])).status_code == 202
        assert client.post("/api/ingest", json=body).status_code == 401

    @pytest.mark.parametrize(
        ("body", "path"),
        [
            ({"lines": []}, ""),
            ({"lines": ["x"], "events": [{}]}, ""),
            ({"lines": ["x"], "format": "xml"}, "format"),
            ({"lines": ["x"], "service": "bad service!"}, "service"),
            ({"lines": ["x"], "extra": 1}, "extra"),
        ],
    )
    def test_ingest_validation(self, client: TestClient, body: dict[str, Any], path: str) -> None:
        ws = workspace(client)
        res = client.post("/api/ingest", json=body, headers={"x-api-key": ws["key"]})
        assert res.status_code == 400 and res.json()["error"]["code"] == "VALIDATION_ERROR"
        assert path in res.json()["error"]["details"][0]["path"]

    def test_ingest_limits_and_media_types(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        ws = workspace(client)
        h = {"x-api-key": ws["key"]}
        assert client.post("/api/ingest", content=b"<x/>", headers={**h, "content-type": "application/xml"}).status_code == 415
        assert client.post("/api/ingest?format=csv", content=b"a", headers={**h, "content-type": "text/plain"}).status_code == 400
        assert client.post("/api/ingest", content=b"\xff\xfe", headers={**h, "content-type": "text/plain"}).status_code == 400
        small = limited(monkeypatch, INGEST_MAX_BYTES="2048", INGEST_MAX_LINES="3")
        too_big = small.post("/api/ingest", content=b"x" * 5000, headers={**h, "content-type": "text/plain"})
        assert too_big.status_code == 413 and too_big.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
        assert small.post("/api/ingest", content="a\nb\nc\nd", headers={**h, "content-type": "text/plain"}).status_code == 413

    def test_backpressure_returns_503_with_retry_after(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        ws = workspace(client)
        c = limited(monkeypatch, INGEST_MAX_BACKLOG="10")
        import app.routers.ingest as ingest_module

        h = {"x-api-key": ws["key"], "content-type": "text/plain"}
        codes = []
        for _ in range(12):
            monkeypatch.setattr(ingest_module, "_backlog_cache", (0.0, 0))  # bypass the 1 s cache
            codes.append(c.post("/api/ingest", content=NGINX[0], headers=h))
        assert [r.status_code for r in codes[:10]] == [202] * 10
        assert codes[-1].status_code == 503 and codes[-1].json()["error"]["code"] == "BACKPRESSURE"
        assert codes[-1].headers["retry-after"] == "5"
        drain_stream()
        monkeypatch.setattr(ingest_module, "_backlog_cache", (0.0, 0))
        assert c.post("/api/ingest", content=NGINX[0], headers=h).status_code == 202


class TestRateLimits:
    def test_login_429(self, monkeypatch: pytest.MonkeyPatch) -> None:
        c = limited(monkeypatch, AUTH_RATE_LIMIT_PER_MINUTE="3")
        codes = [c.post("/api/auth/login", json={"email": "x@x.io", "password": "Nope12345"}).status_code for _ in range(4)]
        assert codes == [401, 401, 401, 429]

    def test_general_api_429(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        ws = workspace(client)
        c = limited(monkeypatch, RATE_LIMIT_PER_MINUTE="3")
        codes = [c.get("/api/overview", headers=auth(ws["viewer"]["token"])).status_code for _ in range(4)]
        assert codes == [200, 200, 200, 429]
        res = c.get("/api/incidents", headers=auth(ws["viewer"]["token"]))
        assert res.status_code == 429 and int(res.headers["retry-after"]) > 0

    def test_ingest_429_is_per_api_key(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        ws = workspace(client)
        other = client.post("/api/api-keys", json={"name": "other"}, headers=auth(ws["admin"]["token"])).json()["key"]
        c = limited(monkeypatch, INGEST_RATE_LIMIT_PER_MINUTE="2")
        h = {"content-type": "text/plain"}
        codes = [c.post("/api/ingest", content=NGINX[0], headers={**h, "x-api-key": ws["key"]}).status_code for _ in range(3)]
        assert codes == [202, 202, 429]
        assert c.post("/api/ingest", content=NGINX[0], headers={**h, "x-api-key": other}).status_code == 202

    def test_summary_regeneration_429(self, client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
        ws = workspace(client)
        c = limited(monkeypatch, SUMMARY_RATE_LIMIT_PER_MINUTE="1")
        h = auth(ws["analyst"]["token"])
        assert c.post("/api/incidents/inc_missing/summary", headers=h).status_code == 404
        assert c.post("/api/incidents/inc_missing/summary", headers=h).status_code == 429


@pytest.fixture
def seeded(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """Workspace plus a few hours of generated history with the ongoing deploy-regression incident."""
    from datetime import UTC, datetime

    from app import seed

    ws = workspace(client)
    seed.load_history(hours=2, scale=0.6, seed=3, now=datetime.now(UTC))
    DetectionEngine(get_settings(), get_sessionmaker(), None).run_cycle(max_buckets=10**5)
    return ws


class TestIncidents:
    def test_list_detail_and_status_changes(self, client: TestClient, seeded: dict[str, Any]) -> None:
        v, a = auth(seeded["viewer"]["token"]), auth(seeded["analyst"]["token"])
        listing = client.get("/api/incidents?status=OPEN", headers=v).json()
        assert listing["total"] == 1
        inc = listing["data"][0]
        assert inc["title"] == "Code regression (null dereference) in checkout-service" and inc["hasNewSignature"]
        detail = client.get(f"/api/incidents/{inc['id']}", headers=v).json()
        assert "NullPointerException" in detail["summary"] and detail["summaryData"]["hypotheses"][0]["key"] == "null_deref"
        assert len(detail["chart"]["buckets"]) == len(detail["chart"]["series"][0]["counts"])
        assert detail["chart"]["deploys"][0]["version"] == "v2.14.0" and detail["samples"]
        assert {x["kind"] for x in detail["anomalies"]} == {"NEW_SIGNATURE"}

        assert client.patch(f"/api/incidents/{inc['id']}", json={"status": "RESOLVED"}, headers=v).status_code == 403
        assert client.patch(f"/api/incidents/{inc['id']}", json={"status": "DONE"}, headers=a).status_code == 400
        res = client.patch(f"/api/incidents/{inc['id']}", json={"status": "ACKNOWLEDGED"}, headers=a).json()
        assert res["incident"]["status"] == "ACKNOWLEDGED" and res["incident"]["resolvedAt"] is None
        res = client.patch(f"/api/incidents/{inc['id']}", json={"status": "RESOLVED"}, headers=a).json()
        assert res["incident"]["resolvedAt"] is not None
        regen = client.post(f"/api/incidents/{inc['id']}/summary", headers=a)
        assert regen.status_code == 200 and regen.json()["summaryGeneratedAt"] >= detail["summaryGeneratedAt"]
        assert client.post(f"/api/incidents/{inc['id']}/summary", headers=v).status_code == 403
        assert client.get("/api/incidents/inc_nope", headers=v).status_code == 404

    def test_overview(self, client: TestClient, seeded: dict[str, Any]) -> None:
        body = client.get("/api/overview?hours=6", headers=auth(seeded["viewer"]["token"])).json()
        assert body["totals"]["openIncidents"] == 1 and body["totals"]["events"] > 1000
        assert len(body["volume"]) <= 144 and sum(p["errors"] for p in body["volume"]) > 0
        assert body["topSignatures"][0]["level"] in ("WARN", "ERROR", "FATAL") and len(body["topSignatures"][0]["series"]) <= 48
        assert body["pipeline"]["summarizer"]["mode"] == "local"
        assert client.get("/api/overview?hours=0", headers=auth(seeded["viewer"]["token"])).status_code == 400
        facets = client.get("/api/signatures/facets", headers=auth(seeded["viewer"]["token"])).json()
        assert "checkout-service" in facets["services"]


def test_health(client: TestClient) -> None:
    assert client.get("/health").json() == {"status": "ok"}


@pytest.fixture
def live_server() -> Iterator[str]:
    server = uvicorn.Server(uvicorn.Config(create_app(), host="127.0.0.1", port=4652, log_level="warning"))
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    deadline = time.monotonic() + 10
    while not server.started and time.monotonic() < deadline:
        time.sleep(0.05)
    yield "http://127.0.0.1:4652"
    server.should_exit = True
    thread.join(5)


def test_live_sse_relays_rate_and_incident_events(client: TestClient, live_server: str) -> None:
    token = register(client, "a@x.io")["token"]
    with httpx.Client(base_url=live_server, timeout=10, trust_env=False) as http:
        assert http.get("/api/live").status_code == 401
        events: list[tuple[str, Any]] = []
        with http.stream("GET", "/api/live", headers=auth(token)) as stream:
            assert stream.headers["content-type"].startswith("text/event-stream")
            event = ""
            for line in stream.iter_lines():
                if line.startswith("event: "):
                    event = line[7:]
                elif line.startswith("data: "):
                    events.append((event, json.loads(line[6:])))
                    if event == "rate" and not any(e == "incident.created" for e, _ in events):
                        metrics.record(get_redis(), "in", 7)
                        metrics.publish(get_redis(), "incident.created", {"id": "inc_live"})
                    if event == "incident.created":
                        break
    kinds = [e for e, _ in events]
    assert kinds[0] == "hello" and "rate" in kinds
    assert ("incident.created", {"id": "inc_live"}) in events
    rate = next(d for e, d in events if e == "rate")
    assert len(rate["series"]) == 60 and set(rate["series"][0]) == {"t", "in", "out"}
