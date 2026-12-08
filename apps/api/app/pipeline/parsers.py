"""Parsers for the supported log formats.

Every line becomes a `ParsedRecord`: timestamp, service, normalised level, the *message* that is fed
to the template miner, and structured attributes (HTTP status, method, endpoint, host, version) that
become per-signature facets.

Formats: `json` (JSON lines / structured app logs), `nginx` and `apache` (common + combined access
logs), `syslog` (RFC 3164 and RFC 5424), `plain` (free text with optional leading timestamp/level),
and `auto`, which detects the format per line.
"""

import json
import re
from collections.abc import Iterable
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any, Literal

from app.pipeline.masking import mask_path

LogFormat = Literal["auto", "json", "nginx", "apache", "syslog", "plain"]
FORMATS: tuple[LogFormat, ...] = ("auto", "json", "nginx", "apache", "syslog", "plain")

LEVELS = ("DEBUG", "INFO", "WARN", "ERROR", "FATAL")
LEVEL_RANK = {name: i for i, name in enumerate(LEVELS)}
_LEVEL_ALIASES = {
    "TRACE": "DEBUG",
    "DEBUG": "DEBUG",
    "FINE": "DEBUG",
    "INFO": "INFO",
    "INFORMATION": "INFO",
    "NOTICE": "INFO",
    "WARN": "WARN",
    "WARNING": "WARN",
    "ERR": "ERROR",
    "ERROR": "ERROR",
    "SEVERE": "ERROR",
    "CRIT": "FATAL",
    "CRITICAL": "FATAL",
    "FATAL": "FATAL",
    "ALERT": "FATAL",
    "EMERG": "FATAL",
    "EMERGENCY": "FATAL",
    "PANIC": "FATAL",
}
MAX_LINE_CHARS = 8_000
MAX_MESSAGE_CHARS = 1_000


@dataclass
class ParsedRecord:
    ts: datetime
    service: str
    level: str
    message: str
    kind: Literal["http", "app"]
    raw: str
    attrs: dict[str, str] = field(default_factory=dict)  # status / endpoint / host / version
    fallback: bool = False  # the requested format did not match; parsed as plain text


def normalize_level(value: object, default: str = "INFO") -> str:
    if isinstance(value, int) and not isinstance(value, bool):  # numeric levels, pino/bunyan scale (10..60)
        return "FATAL" if value >= 60 else "ERROR" if value >= 50 else "WARN" if value >= 40 else "INFO" if value >= 30 else "DEBUG"
    return _LEVEL_ALIASES.get(str(value).strip().upper(), default)


def level_for_status(status: int) -> str:
    return "ERROR" if status >= 500 else "WARN" if status >= 400 else "INFO"


def clean_service(value: object, default: str) -> str:
    text = re.sub(r"[^\w.\-/]", "-", str(value).strip())[:100].strip("-")
    return text or default


# ---------------------------------------------------------------- timestamps


_ISO_RE = re.compile(r"^(\d{4}-\d{2}-\d{2})[T ](\d{2}:\d{2}:\d{2})(?:[.,](\d{1,9}))?\s*(Z|[+-]\d{2}:?\d{2}|UTC)?$")


def parse_iso(text: str) -> datetime | None:
    m = _ISO_RE.match(text.strip())
    if not m:
        return None
    date, time, frac, tz = m.groups()
    micro = int((frac or "0")[:6].ljust(6, "0"))
    try:
        dt = datetime.strptime(f"{date} {time}", "%Y-%m-%d %H:%M:%S").replace(microsecond=micro)
    except ValueError:
        return None
    if tz and tz not in ("Z", "UTC"):
        sign = 1 if tz[0] == "+" else -1
        digits = tz[1:].replace(":", "")
        offset = timedelta(hours=int(digits[:2]), minutes=int(digits[2:]))
        return (dt - sign * offset).replace(tzinfo=UTC)
    return dt.replace(tzinfo=UTC)


def parse_epoch(value: float) -> datetime | None:
    if value > 1e14:  # microseconds
        value /= 1e6
    elif value > 1e11:  # milliseconds
        value /= 1e3
    try:
        return datetime.fromtimestamp(value, UTC)
    except (OverflowError, OSError, ValueError):
        return None


def parse_timestamp(value: object) -> datetime | None:
    if isinstance(value, bool):
        return None
    if isinstance(value, int | float):
        return parse_epoch(float(value))
    if isinstance(value, str):
        text = value.strip()
        if re.fullmatch(r"\d{9,16}(\.\d+)?", text):
            return parse_epoch(float(text))
        return parse_iso(text)
    return None


def clamp_ts(ts: datetime | None, now: datetime) -> datetime:
    """Missing timestamps default to receive time; clocks running ahead are clamped to now."""
    if ts is None or ts > now + timedelta(minutes=5):
        return now
    return ts


# ---------------------------------------------------------------- access logs (nginx / apache)

_ACCESS_RE = re.compile(
    r'^(?P<client>\S+) \S+ (?P<user>\S+) \[(?P<time>[^\]]+)\] "(?P<request>[^"]*)" (?P<status>\d{3}) (?P<size>\d+|-)'
    r'(?: "(?P<referer>[^"]*)" "(?P<agent>[^"]*)")?(?P<rest>.*)$'
)
_MONTHS = {m: i for i, m in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}


def parse_clf_time(text: str) -> datetime | None:
    """`06/Dec/2026:10:00:00 +0000` (Common Log Format)."""
    m = re.fullmatch(r"(\d{2})/([A-Z][a-z]{2})/(\d{4}):(\d{2}):(\d{2}):(\d{2})(?: ([+-])(\d{2})(\d{2}))?", text.strip())
    if not m or m.group(2) not in _MONTHS:
        return None
    day, mon, year, hh, mm, ss, sign, oh, om = m.groups()
    try:
        dt = datetime(int(year), _MONTHS[mon], int(day), int(hh), int(mm), int(ss), tzinfo=UTC)
    except ValueError:
        return None
    if sign:
        offset = timedelta(hours=int(oh), minutes=int(om))
        dt = dt - offset if sign == "+" else dt + offset
    return dt


def parse_access(line: str, service: str, now: datetime) -> ParsedRecord | None:
    m = _ACCESS_RE.match(line)
    if not m:
        return None
    status = int(m.group("status"))
    parts = m.group("request").split()
    method = parts[0].upper() if len(parts) >= 2 and parts[0].isalpha() else "-"
    path = mask_path(parts[1]) if len(parts) >= 2 else "-"
    attrs = {"status": str(status), "endpoint": f"{method} {path}"}
    return ParsedRecord(
        ts=clamp_ts(parse_clf_time(m.group("time")), now),
        service=service,
        level=level_for_status(status),
        # HTTP_<status> is glued to a word character so the number survives masking: a 503 and a 200
        # on the same endpoint must never collapse into one template.
        message=f"{method} {path} HTTP_{status}",
        kind="http",
        raw=line,
        attrs=attrs,
    )


# ---------------------------------------------------------------- syslog

_RFC5424_RE = re.compile(
    r"^<(?P<pri>\d{1,3})>(?P<ver>\d{1,2}) (?P<ts>\S+) (?P<host>\S+) (?P<app>\S+) (?P<procid>\S+) (?P<msgid>\S+) "
    r"(?P<sd>-|(?:\[(?:[^\]\\]|\\.)*\])+)(?: (?P<msg>.*))?$"
)
_RFC3164_RE = re.compile(
    r"^(?:<(?P<pri>\d{1,3})>)?(?P<ts>[A-Z][a-z]{2} [ \d]\d \d{2}:\d{2}:\d{2}) (?P<host>\S+) "
    r"(?P<app>[^:\[\s]+)(?:\[(?P<pid>[^\]]*)\])?: ?(?P<msg>.*)$"
)
_SYSLOG_SEVERITY = ["FATAL", "FATAL", "FATAL", "ERROR", "WARN", "INFO", "INFO", "DEBUG"]


def _rfc3164_time(text: str, now: datetime) -> datetime | None:
    try:
        dt = datetime.strptime(f"{now.year} {' '.join(text.split())}", "%Y %b %d %H:%M:%S").replace(tzinfo=UTC)
    except ValueError:
        return None
    if dt > now + timedelta(days=1):  # December lines read in January
        dt = dt.replace(year=now.year - 1)
    return dt


def parse_syslog(line: str, default_service: str, now: datetime) -> ParsedRecord | None:
    m = _RFC5424_RE.match(line)
    ts: datetime | None
    if m:
        ts = parse_iso(m.group("ts")) if m.group("ts") != "-" else None
        app = m.group("app")
        msg = (m.group("msg") or "").removeprefix("﻿")
    else:
        m = _RFC3164_RE.match(line)
        if not m:
            return None
        ts = _rfc3164_time(m.group("ts"), now)
        app = m.group("app")
        msg = m.group("msg")
    pri = m.group("pri")
    host = m.group("host")
    level = _SYSLOG_SEVERITY[int(pri) % 8] if pri is not None and int(pri) < 192 else _sniff_level(msg) or "INFO"
    attrs = {"host": host} if host and host != "-" else {}
    return ParsedRecord(
        ts=clamp_ts(ts, now),
        service=clean_service(app, default_service) if app and app != "-" else default_service,
        level=level,
        message=msg.strip()[:MAX_MESSAGE_CHARS],
        kind="app",
        raw=line,
        attrs=attrs,
    )


# ---------------------------------------------------------------- JSON lines

_JSON_KEYS: dict[str, tuple[str, ...]] = {
    "message": ("message", "msg", "log", "text", "event", "body"),
    "level": ("level", "severity", "lvl", "levelname", "log.level", "loglevel"),
    "ts": ("timestamp", "@timestamp", "ts", "time", "datetime", "date"),
    "service": ("service", "service.name", "app", "application", "component", "logger_service"),
    "error": ("error", "exception", "err", "error.message", "exc_info", "stack", "stack_trace", "error.type"),
    "status": ("status", "status_code", "statusCode", "http.status_code", "http.response.status_code", "response.status"),
    "method": ("method", "http.method", "http.request.method", "request.method"),
    "path": ("path", "url", "endpoint", "route", "uri", "http.path", "http.url", "url.path", "request.path"),
    "host": ("host", "hostname", "pod", "instance", "host.name", "kubernetes.pod.name"),
    "version": ("version", "app_version", "release", "service.version", "build"),
}


def _lookup(obj: dict[str, Any], dotted: str) -> Any:
    if dotted in obj:
        return obj[dotted]
    cur: Any = obj
    for part in dotted.split("."):
        if not isinstance(cur, dict) or part not in cur:
            return None
        cur = cur[part]
    return cur


def _first(obj: dict[str, Any], field_name: str) -> Any:
    """First non-empty value among the aliases of a field. Objects are skipped for scalar fields, so
    `{"service": {"name": "pay"}}` resolves through `service.name` rather than returning the dict."""
    for k in _JSON_KEYS[field_name]:
        v = _lookup(obj, k)
        if v in (None, "") or (field_name != "error" and isinstance(v, dict | list)):
            continue
        return v
    return None


def _error_text(value: Any) -> str | None:
    if isinstance(value, dict):
        kind = value.get("type") or value.get("class") or value.get("name")
        msg = value.get("message") or value.get("msg")
        text = ": ".join(str(x) for x in (kind, msg) if x)
        return text or None
    if value in (None, "", False):
        return None
    return str(value).strip().splitlines()[0] if str(value).strip() else None


def parse_json(line: str, default_service: str, now: datetime) -> ParsedRecord | None:
    try:
        obj = json.loads(line)
    except (ValueError, RecursionError):
        return None
    if not isinstance(obj, dict):
        return None
    status_raw = _first(obj, "status")
    status = int(status_raw) if isinstance(status_raw, int | str) and str(status_raw).isdigit() and 100 <= int(status_raw) <= 599 else None
    method = _first(obj, "method")
    path = _first(obj, "path")
    message = _first(obj, "message")
    error = _error_text(_first(obj, "error"))
    level_raw = _first(obj, "level")
    attrs: dict[str, str] = {}
    if status is not None:
        attrs["status"] = str(status)
    if isinstance(path, str) and path:
        if "://" in path:
            path = "/" + path.split("://", 1)[1].partition("/")[2]
        endpoint = mask_path(path)
        attrs["endpoint"] = f"{str(method).upper()} {endpoint}" if method else endpoint
    for name in ("host", "version"):
        v = _first(obj, name)
        if v not in (None, "") and not isinstance(v, dict | list):
            attrs[name] = str(v)[:200]

    if message is None and error is None and status is not None and path:
        # A structured access log: same message shape as nginx/apache.
        level = normalize_level(level_raw, level_for_status(status)) if level_raw is not None else level_for_status(status)
        text = f"{str(method or '-').upper()} {mask_path(str(path))} HTTP_{status}"
        kind: Literal["http", "app"] = "http"
    else:
        text = str(message) if message is not None and not isinstance(message, dict | list) else ""
        if error and error not in text:
            text = f"{text}: {error}" if text else error
        if not text:
            text = json.dumps({k: v for k, v in obj.items() if k not in ("timestamp", "@timestamp", "ts", "time")}, sort_keys=True)
        default_level = "ERROR" if error else "INFO"
        level = normalize_level(level_raw, default_level) if level_raw is not None else default_level
        kind = "app"
    service = _first(obj, "service")
    return ParsedRecord(
        ts=clamp_ts(parse_timestamp(_first(obj, "ts")), now),
        service=clean_service(service, default_service) if isinstance(service, str | int) else default_service,
        level=level,
        message=text.strip()[:MAX_MESSAGE_CHARS],
        kind=kind,
        raw=line,
        attrs=attrs,
    )


# ---------------------------------------------------------------- plain text

_PLAIN_TS_RE = re.compile(r"^\[?(\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}(?:[.,]\d{1,9})?(?:\s?(?:Z|[+-]\d{2}:?\d{2}|UTC))?)\]?\s*")
_PLAIN_LEVEL_RE = re.compile(
    r"^\[?(TRACE|DEBUG|INFO|NOTICE|WARN|WARNING|ERROR|ERR|SEVERE|FATAL|CRITICAL|CRIT|PANIC)\]?:?\s+", re.IGNORECASE
)
_PLAIN_SERVICE_RE = re.compile(r"^\[([A-Za-z][\w.-]{1,60})\]:?\s+")
_PID_RE = re.compile(r"^\d+\s+---\s+(?:\[[^\]]*\]\s+)?(?:[\w.$]+\s+:\s+)?")  # Spring Boot: "1234 --- [main] c.e.App : msg"
_EXCEPTION_RE = re.compile(r"\b[A-Z]\w*(?:Exception|Error)\b")


def _sniff_level(text: str) -> str | None:
    m = re.search(r"\b(FATAL|PANIC|CRITICAL|ERROR|WARN(?:ING)?)\b", text[:80])
    return normalize_level(m.group(1)) if m else None


def parse_plain(line: str, default_service: str, now: datetime) -> ParsedRecord:
    rest = line.strip()
    ts = None
    m = _PLAIN_TS_RE.match(rest)
    if m:
        ts = parse_iso(m.group(1).replace(",", "."))
        rest = rest[m.end() :]
    level: str | None = None
    m = _PLAIN_LEVEL_RE.match(rest)
    if m:
        level = normalize_level(m.group(1))
        rest = rest[m.end() :]
    service = default_service
    m = _PLAIN_SERVICE_RE.match(rest)
    if m:
        service = clean_service(m.group(1), default_service)
        rest = rest[m.end() :]
    rest = _PID_RE.sub("", rest, count=1)
    if level is None:
        level = _sniff_level(rest) or ("ERROR" if _EXCEPTION_RE.search(rest) else "INFO")
    return ParsedRecord(
        ts=clamp_ts(ts, now), service=service, level=level, message=rest.strip()[:MAX_MESSAGE_CHARS] or "-", kind="app", raw=line
    )


# ---------------------------------------------------------------- dispatch

# Stack-trace continuations: indented frames, "Caused by:", "... N more", and an unindented
# fully-qualified exception header (`java.sql.SQLException: ...`) directly after a log line.
_CONTINUATION_RE = re.compile(r"^(?:\s+\S|Caused by:|\.\.\. \d+ more|(?:[a-z_$][\w$]*\.)+[A-Z][\w$]*(?:Exception|Error|Throwable)(?::|$))")


def detect_format(line: str) -> LogFormat:
    s = line.lstrip()
    if s.startswith("{"):
        return "json"
    if _ACCESS_RE.match(line):
        return "nginx"
    if _RFC5424_RE.match(line) or _RFC3164_RE.match(line):
        return "syslog"
    return "plain"


def parse_line(line: str, fmt: LogFormat, service: str, now: datetime) -> ParsedRecord:
    line = line.rstrip("\r\n")[:MAX_LINE_CHARS]
    actual = detect_format(line) if fmt == "auto" else fmt
    record: ParsedRecord | None
    if actual == "json":
        record = parse_json(line, service, now)
    elif actual in ("nginx", "apache"):
        record = parse_access(line, service, now)
    elif actual == "syslog":
        record = parse_syslog(line, service, now)
    else:
        return parse_plain(line, service, now)
    if record is None:
        record = parse_plain(line, service, now)
        record.fallback = True
    return record


@dataclass
class ParseResult:
    records: list[ParsedRecord]
    fallbacks: int = 0
    skipped: int = 0


def parse_lines(lines: Iterable[str], fmt: LogFormat, service: str, now: datetime | None = None) -> ParseResult:
    """Parses a batch. Indented continuation lines (stack frames, `Caused by:`) are folded into the
    previous record's raw text, so a Java stack trace counts as one event of its first line's template."""
    now = now or datetime.now(UTC)
    result = ParseResult(records=[])
    for line in lines:
        if not line.strip():
            result.skipped += 1
            continue
        if fmt in ("auto", "plain") and result.records and _CONTINUATION_RE.match(line) and not line.lstrip().startswith("{"):
            prev = result.records[-1]
            if len(prev.raw) < MAX_LINE_CHARS:
                prev.raw = (prev.raw + "\n" + line.rstrip())[:MAX_LINE_CHARS]
            continue
        record = parse_line(line, fmt, service, now)
        result.fallbacks += record.fallback
        result.records.append(record)
    return result
