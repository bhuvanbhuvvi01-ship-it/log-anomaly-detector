"""Drafted root-cause summaries.

`LocalSummarizer` is deterministic and offline: it composes a narrative from the incident facts
(leading signature, first-seen time, affected services/endpoints, correlated HTTP status codes,
deploy markers, sample lines) and ranks root-cause hypotheses with a transparent rule table.

`LlmSummarizer` sends the same facts plus the local draft to any OpenAI-compatible
`/chat/completions` endpoint (used when LLM_API_KEY is set) and falls back to the local summary on
any error, recording why.
"""

import json
import logging
import re
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Any, Protocol

import httpx

from app.detection.context import IncidentContext, SignatureFacts

logger = logging.getLogger("lad.summarizer")


@dataclass
class Summary:
    headline: str
    markdown: str
    data: dict[str, Any]
    source: str = "local"
    model: str | None = None
    error: str | None = None


@dataclass(frozen=True)
class Rule:
    key: str
    pattern: re.Pattern[str]
    title: str
    rationale: str
    next_steps: tuple[str, ...]


RULES: tuple[Rule, ...] = (
    Rule(
        "db_pool",
        re.compile(r"(?i)\bpool\b|acquire .*connection|too many connections|hikari|connection is not available"),
        "Database connection-pool exhaustion",
        "Requests could not obtain a database connection in time: the pool is saturated, typically by slow queries or "
        "long transactions holding connections, a traffic burst, or a pool that is too small for the replica count.",
        (
            "Check database active/idle connections and the slowest running queries (pg_stat_activity)",
            "Look for lock waits or long transactions that started just before the incident",
            "Compare pool size × replicas with the database max_connections",
        ),
    ),
    Rule(
        "null_deref",
        re.compile(r"(?i)nullpointer|null reference|nonetype|undefined is not|cannot read propert|is null\b"),
        "Code regression (null dereference)",
        "A null/None value is being dereferenced on a code path that previously worked: a classic regression from a recent change.",
        (
            "Diff the code deployed just before the first occurrence",
            "Roll back or feature-flag the change if the error rate is user-facing",
            "Add the failing input from the sample lines as a regression test",
        ),
    ),
    Rule(
        "timeout",
        re.compile(r"(?i)timed? ?out|timeout|deadline exceeded|HTTP_504"),
        "Downstream latency / timeouts",
        "Calls to a dependency exceeded their deadline; the dependency is slow or overloaded, or retries are amplifying load.",
        ("Check latency dashboards of the called dependency", "Verify timeout and retry budgets are aligned", "Look for retry storms"),
    ),
    Rule(
        "unavailable",
        re.compile(r"(?i)refused|unreachable|no route to host|econn|name resolution|unknown host|HTTP_502|HTTP_503|unavailable"),
        "Dependency unavailable",
        "A dependency is rejecting or not accepting connections (crashed, restarting, failing health checks or saturated).",
        ("Check the health and restarts of the upstream service", "Inspect load balancer / service discovery state"),
    ),
    Rule(
        "memory",
        re.compile(r"(?i)out ?of ?memory|\boom\b|heap space|gc overhead|memory limit"),
        "Memory exhaustion",
        "The process ran out of memory, which usually precedes crashes and restarts.",
        ("Check container memory usage and OOM kills", "Capture a heap profile from an affected instance"),
    ),
    Rule(
        "disk",
        re.compile(r"(?i)no space left|disk full|quota exceeded"),
        "Disk full",
        "Writes are failing because a volume is full.",
        ("Check volume usage and log rotation", "Free space or expand the volume"),
    ),
    Rule(
        "rate_limit",
        re.compile(r"(?i)rate.?limit|too many requests|throttl|HTTP_429"),
        "Rate limiting / throttling",
        "Requests are being throttled, either by this service's limits or by a provider's quota.",
        ("Identify the client generating the burst", "Check provider quota dashboards"),
    ),
    Rule(
        "auth",
        re.compile(r"(?i)unauthori[sz]ed|forbidden|invalid (?:token|password|credentials)|expired token|HTTP_401|HTTP_403"),
        "Authentication / authorization failures",
        "A burst of rejected credentials: an expired secret or certificate, a misconfigured client, or credential stuffing.",
        ("Check recent secret/certificate rotations", "Group failures by client IP to rule out an attack"),
    ),
    Rule(
        "server_errors",
        re.compile(r"HTTP_5\d\d"),
        "Server errors on an endpoint",
        "An endpoint started returning 5xx responses.",
        ("Correlate with the application error logs of the service behind the endpoint",),
    ),
)


def _fmt_time(dt: datetime) -> str:
    return dt.astimezone(UTC).strftime("%b %d %H:%M UTC")


def _fmt_dur(seconds: float) -> str:
    minutes = round(seconds / 60)
    if minutes < 1:
        return "under a minute"
    if minutes < 90:
        return f"{minutes} min"
    return f"{minutes / 60:.1f} h"


def _code(template: str, n: int = 140) -> str:
    t = template if len(template) <= n else template[: n - 1] + "…"
    return "`" + t.replace("`", "'") + "`"


@dataclass
class Hypothesis:
    key: str
    title: str
    confidence: float
    rationale: str
    evidence: list[str] = field(default_factory=list)
    next_steps: list[str] = field(default_factory=list)

    @property
    def label(self) -> str:
        return "high" if self.confidence >= 0.7 else "medium" if self.confidence >= 0.45 else "low"


def rank_hypotheses(ctx: IncidentContext) -> list[Hypothesis]:
    lead = ctx.lead
    if lead is None:
        return []
    hyps: dict[str, Hypothesis] = {}
    signals: list[tuple[SignatureFacts, float, str]] = [(lead, 0.5, "leading signature")]
    signals += [(f, 0.15, "co-occurring anomaly") for f in ctx.anomalous[1:]]
    signals += [(f, 0.1, f"correlated signature (r={f.correlation})") for f in ctx.correlated]
    for facts, weight, role in signals:
        text = facts.template
        for rule in RULES:
            if rule.pattern.search(text):
                h = hyps.setdefault(rule.key, Hypothesis(rule.key, rule.title, 0.0, rule.rationale, next_steps=list(rule.next_steps)))
                h.confidence += weight
                h.evidence.append(f"{role}: {_code(text, 90)} ({facts.service})")
                break  # one rule per signature: the most specific wins (rules are ordered)
    status = dict(ctx.status_codes)
    if any(code.startswith("5") for code in status) and "server_errors" not in hyps and hyps:
        top = max(hyps.values(), key=lambda h: h.confidence)
        top.confidence += 0.1
        top.evidence.append("HTTP " + ", ".join(f"{c} ×{n}" for c, n in ctx.status_codes if c.startswith("5")) + " during the incident")
    new_sigs = [f for f in ctx.anomalous if f.is_new]
    recent_deploys = [d for d in ctx.deploys if d.at <= ctx.ended_at]
    if new_sigs and recent_deploys:
        d = recent_deploys[-1]
        evidence = f"{d.service} deployed{f' {d.version}' if d.version else ''} at {_fmt_time(d.at)}; new signature first seen at {_fmt_time(new_sigs[0].first_seen)}"
        if "null_deref" in hyps:
            hyps["null_deref"].confidence += 0.3
            hyps["null_deref"].evidence.append(evidence)
        else:
            hyps["deploy"] = Hypothesis(
                "deploy",
                "Regression introduced by a recent deployment",
                0.55,
                "Log messages that never appeared before started right after a deployment.",
                [evidence],
                ["Diff the deployed change", "Roll back if user impact is confirmed"],
            )
    if not hyps:
        hyps["unknown"] = Hypothesis(
            "unknown",
            f"Unusual volume of {lead.level.lower()} messages in {lead.service}",
            0.3,
            "No known failure pattern matched; the signal is the volume change itself.",
            [f"leading signature: {_code(lead.template, 90)}"],
            ["Read the sample lines below", "Check what changed in the service around the start time"],
        )
    for h in hyps.values():
        h.confidence = round(min(h.confidence, 0.95), 2)
    return sorted(hyps.values(), key=lambda h: (-h.confidence, h.key))


class Summarizer(Protocol):
    def summarize(self, ctx: IncidentContext) -> Summary: ...


class LocalSummarizer:
    def summarize(self, ctx: IncidentContext) -> Summary:
        lead = ctx.lead
        if lead is None:
            return Summary("Incident with no remaining anomalies", "All anomalies of this incident were merged away.", {"hypotheses": []})
        hyps = rank_hypotheses(ctx)
        top = hyps[0]
        services = ctx.services
        headline = f"{top.title} in {lead.service}" if top.key != "unknown" else top.title
        duration = (ctx.ended_at - ctx.started_at).total_seconds() + ctx.bucket_seconds
        per = f"per {ctx.bucket_seconds // 60} min" if ctx.bucket_seconds % 60 == 0 and ctx.bucket_seconds != 60 else "per minute"

        lines = [f"**{headline}.**", ""]
        lines.append(
            f"Starting {_fmt_time(ctx.started_at)} and lasting {_fmt_dur(duration)}, {len(ctx.anomalous)} log signature"
            f"{'s' if len(ctx.anomalous) != 1 else ''} behaved abnormally across {', '.join(services)}."
        )
        lines.append("")
        if lead.is_new:
            lines.append(
                f"**Leading signal:** a never-seen-before {lead.level} signature {_code(lead.template)} in **{lead.service}**, "
                f"first seen {_fmt_time(lead.first_seen)}; {lead.window_count} occurrences since."
            )
        else:
            lines.append(
                f"**Leading signal:** {_code(lead.template)} ({lead.level}, **{lead.service}**) peaked at {lead.peak_count} events {per} "
                f"against a typical {lead.expected:g} (robust z = {lead.score:.1f}); {lead.window_count} events during the incident. "
                f"This signature has existed since {_fmt_time(lead.first_seen)}."
            )
        if len(ctx.anomalous) > 1:
            lines += ["", "**Also abnormal:**"]
            for f in ctx.anomalous[1:6]:
                what = "new signature" if f.is_new else f"peak {f.peak_count} vs {f.expected:g} (z {f.score:.1f})"
                corr = f", r = {f.correlation:.2f} with the lead" if f.correlation is not None else ""
                lines.append(f"- {_code(f.template, 100)} ({f.service}, {f.level}): {what}{corr}")
        if ctx.correlated:
            lines += ["", "**Rising together with it:**"]
            for f in ctx.correlated[:3]:
                lines.append(f"- {_code(f.template, 100)} ({f.service}): {f.window_count} events, r = {f.correlation:.2f}")
        facts: list[str] = []
        status_codes = list(ctx.status_codes)
        for f in [*ctx.anomalous, *ctx.correlated]:
            m = re.search(r"HTTP_(\d{3})", f.template)
            if m and m.group(1) not in dict(status_codes):
                status_codes.append((m.group(1), f.window_count))
        if status_codes:
            facts.append("**HTTP status codes:** " + ", ".join(f"{c} ×{n}" for c, n in status_codes))
        endpoints = list(ctx.endpoints)
        for f in ctx.correlated:
            if f.kind == "http":
                ep = " ".join(f.template.split()[:2])
                if ep not in dict(endpoints):
                    endpoints.append((ep, f.window_count))
        if endpoints:
            facts.append("**Endpoints:** " + ", ".join(f"`{e}` ({n})" for e, n in endpoints[:5]))
        if ctx.hosts:
            facts.append("**Hosts:** " + ", ".join(f"{h} ({n})" for h, n in ctx.hosts[:5]))
        if ctx.versions:
            facts.append("**Versions:** " + ", ".join(f"{v} ({n})" for v, n in ctx.versions[:5]))
        for d in ctx.deploys[-2:]:
            delta = (ctx.started_at - d.at).total_seconds()
            when = f"{_fmt_dur(abs(delta))} {'before' if delta >= 0 else 'after'} the start"
            facts.append(f"**Deployment:** {d.service}{f' {d.version}' if d.version else ''} at {_fmt_time(d.at)} ({when})")
        if facts:
            lines += ["", *[f"- {x}" for x in facts]]

        lines += ["", "### Likely root cause"]
        for i, h in enumerate(hyps[:3], start=1):
            lines.append(f"{i}. **{h.title}** ({h.label} confidence). {h.rationale}")
            for ev in h.evidence[:3]:
                lines.append(f"   - {ev}")
        lines += ["", "### Suggested next steps"]
        for step in top.next_steps:
            lines.append(f"- {step}")
        samples = [s for f in ctx.anomalous[:2] for s in f.samples[:2]]
        if samples:
            lines += ["", "### Sample lines", "```", *[s.splitlines()[0][:300] for s in samples], "```"]

        data = {
            "headline": headline,
            "hypotheses": [
                {
                    "key": h.key,
                    "title": h.title,
                    "confidence": h.confidence,
                    "label": h.label,
                    "rationale": h.rationale,
                    "evidence": h.evidence,
                }
                for h in hyps
            ],
            "nextSteps": top.next_steps,
            "services": services,
            "statusCodes": [{"code": c, "count": n} for c, n in status_codes],
            "endpoints": [{"endpoint": e, "count": n} for e, n in endpoints[:5]],
            "deploys": [{"service": d.service, "at": d.at.isoformat(), "version": d.version} for d in ctx.deploys],
            "correlated": [{"signatureId": f.id, "template": f.template, "service": f.service, "r": f.correlation} for f in ctx.correlated],
        }
        return Summary(headline=headline, markdown="\n".join(lines), data=data)


def facts_payload(ctx: IncidentContext) -> dict[str, Any]:
    def sig(f: SignatureFacts) -> dict[str, Any]:
        return {
            "template": f.template,
            "service": f.service,
            "level": f.level,
            "anomaly": f.anomaly_kind.value if f.anomaly_kind else "correlated",
            "firstSeen": f.first_seen.isoformat(),
            "peakCount": f.peak_count,
            "expected": f.expected,
            "robustZ": f.score,
            "eventsDuringIncident": f.window_count,
            "correlationWithLead": f.correlation,
            "facets": f.facets,
            "sampleLines": [s[:400] for s in f.samples[:3]],
        }

    return {
        "start": ctx.started_at.isoformat(),
        "end": ctx.ended_at.isoformat(),
        "bucketSeconds": ctx.bucket_seconds,
        "anomalousSignatures": [sig(f) for f in ctx.anomalous[:8]],
        "correlatedSignatures": [sig(f) for f in ctx.correlated[:5]],
        "deployments": [{"service": d.service, "at": d.at.isoformat(), "version": d.version, "template": d.text} for d in ctx.deploys],
        "statusCodes": dict(ctx.status_codes),
        "endpoints": dict(ctx.endpoints),
    }


SYSTEM_PROMPT = (
    "You are an SRE assistant writing an incident root-cause summary from log anomaly data. "
    "Use only the facts provided. Be concise (under 250 words), use Markdown, start with a one-sentence bold headline, "
    "then sections '### Likely root cause' and '### Suggested next steps'. State uncertainty honestly."
)


class LlmSummarizer:
    def __init__(self, base_url: str, api_key: str, model: str, timeout: float = 20.0, fallback: Summarizer | None = None) -> None:
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.api_key = api_key
        self.model = model
        self.timeout = timeout
        self.fallback = fallback or LocalSummarizer()

    def summarize(self, ctx: IncidentContext) -> Summary:
        local = self.fallback.summarize(ctx)
        payload = {
            "model": self.model,
            "temperature": 0.2,
            "messages": [
                {"role": "system", "content": SYSTEM_PROMPT},
                {
                    "role": "user",
                    "content": "Incident facts (JSON):\n"
                    + json.dumps(facts_payload(ctx), default=str)
                    + "\n\nDeterministic draft to improve on:\n"
                    + local.markdown,
                },
            ],
        }
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False) as client:
                res = client.post(self.url, json=payload, headers={"authorization": f"Bearer {self.api_key}"})
            res.raise_for_status()
            content = str(res.json()["choices"][0]["message"]["content"]).strip()
            if not content:
                raise ValueError("empty completion")
        except (httpx.HTTPError, KeyError, IndexError, TypeError, ValueError) as exc:
            reason = f"LLM summarizer failed ({type(exc).__name__}); used the local summary"
            logger.warning("llm summary failed", extra={"error": str(exc)[:200]})
            local.error = reason
            return local
        return Summary(headline=local.headline, markdown=content, data=local.data, source="llm", model=self.model)


def make_summarizer(api_key: str | None, base_url: str, model: str, timeout: float) -> Summarizer:
    if api_key:
        return LlmSummarizer(base_url, api_key, model, timeout)
    return LocalSummarizer()
