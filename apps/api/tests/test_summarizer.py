"""Root-cause summaries: the deterministic local summarizer and the OpenAI-compatible LLM summarizer
(exercised against a local fake server, including failure fallback)."""

import json
import threading
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from http.server import BaseHTTPRequestHandler, HTTPServer
from typing import Any, ClassVar

import pytest

from app.detection.context import DeployMarker, IncidentContext, SignatureFacts
from app.detection.summarizer import LlmSummarizer, LocalSummarizer, make_summarizer, rank_hypotheses
from app.models import AnomalyKind

T = datetime(2026, 12, 6, 22, 15, tzinfo=UTC)


def facts(template: str, service: str, anomaly: AnomalyKind | None, **kw: Any) -> SignatureFacts:
    base: dict[str, Any] = {
        "id": f"sig_{abs(hash(template)) % 10_000}",
        "template": template,
        "service": service,
        "level": "ERROR",
        "kind": "app",
        "first_seen": T - timedelta(days=2),
        "total_count": 1000,
        "series": [0, 0, 5, 40, 80, 60, 0],
        "anomaly_kind": anomaly,
        "start": T,
        "end": T + timedelta(minutes=12),
        "peak_count": 84,
        "expected": 0.0,
        "score": 84.0,
        "window_count": 805,
    }
    base.update(kw)
    return SignatureFacts(**base)


def pool_ctx() -> IncidentContext:
    lead = facts(
        "Could not acquire connection from pool HikariPool-<NUM> after <NUM>ms",
        "orders-service",
        AnomalyKind.SPIKE,
        samples=["2026-12-06 22:20:01 ERROR … HikariPool-1 …"],
    )
    http = facts(
        "POST /api/checkout HTTP_503", "edge-nginx", AnomalyKind.NEW_SIGNATURE, kind="http", first_seen=T, correlation=0.99, score=0.0
    )
    return IncidentContext(
        incident_id="inc_1",
        started_at=T,
        ended_at=T + timedelta(minutes=13),
        bucket_seconds=60,
        window_start=T - timedelta(minutes=30),
        buckets=[T + timedelta(minutes=i) for i in range(7)],
        anomalous=[
            lead,
            facts(
                "HikariPool-<NUM> - Connection is not available, request timed out after <NUM>ms.",
                "orders-service",
                AnomalyKind.NEW_SIGNATURE,
                correlation=0.97,
            ),
            http,
        ],
        correlated=[],
        deploys=[],
        status_codes=[("503", 755)],
        endpoints=[("POST /api/checkout", 755)],
        hosts=[("checkout-7d9f4", 755)],
        versions=[],
    )


def npe_ctx() -> IncidentContext:
    npe = facts(
        'Unhandled exception: java.lang.NullPointerException: Cannot invoke "Promo.getDiscount()"',
        "checkout-service",
        AnomalyKind.NEW_SIGNATURE,
        first_seen=T + timedelta(minutes=1),
        score=0.0,
    )
    return IncidentContext(
        incident_id="inc_2",
        started_at=T + timedelta(minutes=1),
        ended_at=T + timedelta(minutes=40),
        bucket_seconds=60,
        window_start=T - timedelta(minutes=30),
        buckets=[T],
        anomalous=[npe],
        correlated=[facts("POST /api/checkout HTTP_500", "edge-nginx", None, kind="http", correlation=0.98)],
        deploys=[DeployMarker("checkout-service", T, "Deployment started version=v2.14.0", "v2.14.0")],
        status_codes=[("500", 363)],
        endpoints=[("POST /api/checkout", 363)],
        hosts=[],
        versions=[("v2.14.0", 363)],
    )


class TestLocalSummarizer:
    def test_pool_exhaustion_narrative(self) -> None:
        s = LocalSummarizer().summarize(pool_ctx())
        assert s.headline == "Database connection-pool exhaustion in orders-service" and s.source == "local"
        md = s.markdown
        assert "peaked at 84 events per minute against a typical 0 (robust z = 84.0)" in md
        assert "Dec 04 22:15 UTC" in md  # first seen two days before
        assert "**HTTP status codes:** 503 ×755" in md and "`POST /api/checkout` (755)" in md
        assert "r = 0.99 with the lead" in md and "### Suggested next steps" in md and "pg_stat_activity" in md
        assert "HikariPool-1" in md  # sample line
        top = s.data["hypotheses"][0]
        assert top["key"] == "db_pool" and top["label"] == "high"

    def test_deploy_regression_is_boosted_by_deploy_marker(self) -> None:
        s = LocalSummarizer().summarize(npe_ctx())
        assert s.headline == "Code regression (null dereference) in checkout-service"
        assert "never-seen-before ERROR signature" in s.markdown
        assert "**Deployment:** checkout-service v2.14.0 at Dec 06 22:15 UTC (1 min before the start)" in s.markdown
        hyp = rank_hypotheses(npe_ctx())
        assert hyp[0].key == "null_deref" and hyp[0].confidence >= 0.8
        assert any("deployed v2.14.0" in e for e in hyp[0].evidence)

    def test_unknown_pattern_and_empty_incident(self) -> None:
        ctx = pool_ctx()
        ctx.anomalous = [facts("Widget frobnicated quickly", "svc", AnomalyKind.SPIKE, level="WARN")]
        ctx.status_codes = []
        s = LocalSummarizer().summarize(ctx)
        assert s.data["hypotheses"][0]["key"] == "unknown" and "Unusual volume of warn messages in svc" in s.headline
        ctx.anomalous = []
        assert "no remaining anomalies" in LocalSummarizer().summarize(ctx).headline


class FakeOpenAI(BaseHTTPRequestHandler):
    requests: ClassVar[list[dict[str, Any]]] = []
    mode = "ok"

    def do_POST(self) -> None:
        body = json.loads(self.rfile.read(int(self.headers["content-length"])))
        FakeOpenAI.requests.append({"path": self.path, "auth": self.headers.get("authorization"), "body": body})
        if FakeOpenAI.mode == "error":
            self.send_response(500)
            self.end_headers()
            return
        reply = {
            "choices": [{"message": {"role": "assistant", "content": "**LLM: pool exhausted.**\n\n### Likely root cause\nSlow queries."}}]
        }
        data = json.dumps(reply if FakeOpenAI.mode == "ok" else {"choices": []}).encode()
        self.send_response(200)
        self.send_header("content-type", "application/json")
        self.send_header("content-length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *_: Any) -> None:
        pass


@pytest.fixture
def fake_llm() -> Iterator[str]:
    server = HTTPServer(("127.0.0.1", 4651), FakeOpenAI)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    FakeOpenAI.requests = []
    FakeOpenAI.mode = "ok"
    yield "http://127.0.0.1:4651/v1"
    server.shutdown()
    server.server_close()


class TestLlmSummarizer:
    def test_calls_chat_completions_with_facts(self, fake_llm: str) -> None:
        s = LlmSummarizer(fake_llm, "sk-test", "fake-model").summarize(pool_ctx())
        assert s.source == "llm" and s.model == "fake-model" and s.markdown.startswith("**LLM: pool exhausted.**")
        assert s.headline == "Database connection-pool exhaustion in orders-service"  # structured data stays local
        (req,) = FakeOpenAI.requests
        assert req["path"] == "/v1/chat/completions" and req["auth"] == "Bearer sk-test"
        assert req["body"]["model"] == "fake-model" and req["body"]["messages"][0]["role"] == "system"
        user = req["body"]["messages"][1]["content"]
        assert "HikariPool" in user and '"statusCodes": {"503": 755}' in user

    @pytest.mark.parametrize("mode", ["error", "empty"])
    def test_failures_fall_back_to_local(self, fake_llm: str, mode: str) -> None:
        FakeOpenAI.mode = mode
        s = LlmSummarizer(fake_llm, "sk-test", "fake-model").summarize(pool_ctx())
        assert s.source == "local" and s.error is not None and "used the local summary" in s.error
        assert "Database connection-pool exhaustion" in s.markdown

    def test_unreachable_endpoint_falls_back(self) -> None:
        s = LlmSummarizer("http://127.0.0.1:4659/v1", "k", "m", timeout=1).summarize(pool_ctx())
        assert s.source == "local" and s.error

    def test_factory(self) -> None:
        assert isinstance(make_summarizer(None, "http://x", "m", 1), LocalSummarizer)
        assert isinstance(make_summarizer("key", "http://x", "m", 1), LlmSummarizer)
