"""Realistic synthetic logs for six microservices, with a daily traffic pattern and injectable incidents.

Formats produced (one per service, like a real fleet):
    edge-nginx         nginx combined access log
    checkout-service   JSON lines
    orders-service     Spring Boot plain text (with Java stack traces)
    payments-service   JSON lines
    inventory-service  RFC 5424 syslog
    auth-service       RFC 3164 syslog

Incidents:
    db-pool        orders DB connection-pool exhaustion → checkout 503s
    deploy-npe     checkout-service v2.14.0 deploy introduces a NullPointerException
    products-5xx   502/504 burst on GET /api/products/{id} with catalog timeouts

    python -m app.generator sample --service edge-nginx -n 5
    python -m app.generator live --api-url http://localhost:4600 --api-key lad_… --incident db-pool@+2m
"""

import argparse
import json
import math
import random
import sys
import time
from collections.abc import Callable, Iterator
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta

# ---------------------------------------------------------------- line formatters


def nginx_line(ts: datetime, ip: str, method: str, path: str, status: int, size: int, rt: float, ua: str) -> str:
    stamp = ts.strftime("%d/%b/%Y:%H:%M:%S +0000")
    return f'{ip} - - [{stamp}] "{method} {path} HTTP/1.1" {status} {size} "-" "{ua}" {rt:.3f}'


def json_line(ts: datetime, service: str, level: str, message: str, **fields: object) -> str:
    obj: dict[str, object] = {
        "timestamp": ts.isoformat(timespec="milliseconds").replace("+00:00", "Z"),
        "level": level.lower(),
        "service": service,
    }
    obj["message"] = message
    obj.update({k: v for k, v in fields.items() if v is not None})
    return json.dumps(obj, separators=(",", ":"))


def spring_line(ts: datetime, level: str, thread: str, logger: str, message: str) -> str:
    stamp = ts.strftime("%Y-%m-%d %H:%M:%S.") + f"{ts.microsecond // 1000:03d}"
    return f"{stamp} {level:>5} 1 --- [{thread}] {logger} : {message}"


_SEV = {"FATAL": 2, "ERROR": 3, "WARN": 4, "INFO": 6, "DEBUG": 7}


def syslog5424(ts: datetime, level: str, host: str, app: str, message: str, facility: int = 16) -> str:
    pri = facility * 8 + _SEV[level]
    return f"<{pri}>1 {ts.isoformat(timespec='milliseconds').replace('+00:00', 'Z')} {host} {app} - - - {message}"


def syslog3164(ts: datetime, level: str, host: str, app: str, pid: int, message: str, facility: int = 4) -> str:
    pri = facility * 8 + _SEV[level]
    return f"<{pri}>{ts.strftime('%b')} {ts.day:>2} {ts.strftime('%H:%M:%S')} {host} {app}[{pid}]: {message}"


# ---------------------------------------------------------------- randomness helpers


def poisson(rng: random.Random, lam: float) -> int:
    if lam <= 0:
        return 0
    if lam > 50:
        return max(0, round(rng.gauss(lam, math.sqrt(lam))))
    limit, k, p = math.exp(-lam), 0, 1.0
    while True:
        p *= rng.random()
        if p <= limit:
            return k
        k += 1


def daily_factor(ts: datetime) -> float:
    """Traffic multiplier: quietest around 04:00 UTC, busiest around 16:00 UTC."""
    hour = ts.hour + ts.minute / 60
    return 0.3 + 0.7 * 0.5 * (1 - math.cos(2 * math.pi * (hour - 4) / 24))


UAS = [
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    "Mozilla/5.0 (iPhone; CPU iPhone OS 18_1 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148",
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_6) AppleWebKit/605.1.15 Version/18.1 Safari/605.1.15",
    "shop-ios/5.12.0 (iPhone15,2; iOS 18.1)",
]


def client_ip(rng: random.Random) -> str:
    return f"{rng.choice([10, 172, 192])}.{rng.randint(0, 255)}.{rng.randint(0, 255)}.{rng.randint(1, 254)}"


# ---------------------------------------------------------------- services


@dataclass
class Batch:
    service: str
    format: str
    items: list[tuple[datetime, str]] = field(default_factory=list)

    def add(self, ts: datetime, line: str) -> None:
        self.items.append((ts, line))

    @property
    def lines(self) -> list[str]:
        return [line for _, line in self.items]


@dataclass
class State:
    checkout_version: str = "v2.13.4"


Emitter = Callable[[random.Random, datetime, State], str]

ENDPOINTS: list[tuple[str, str, int]] = [
    ("GET", "/api/products", 30),
    ("GET", "/api/products/{id}", 25),
    ("GET", "/api/cart", 8),
    ("POST", "/api/cart/items", 10),
    ("POST", "/api/checkout", 5),
    ("GET", "/api/orders/{id}", 6),
    ("POST", "/api/auth/login", 6),
    ("GET", "/healthz", 10),
]


def nginx_request(rng: random.Random, ts: datetime, method: str, template: str, status: int | None = None, rt: float | None = None) -> str:
    path = template.replace("{id}", str(rng.randint(1, 99_999)))
    if template == "/api/products" and rng.random() < 0.3:
        path += f"?page={rng.randint(1, 20)}&sort=popular"
    if status is None:
        status = 200
        r = rng.random()
        if template == "/api/products/{id}" and r < 0.02:
            status = 404
        elif template == "/api/auth/login" and r < 0.06:
            status = 401
        elif method == "GET" and template.startswith("/api/products") and r < 0.12:
            status = 304
        elif method == "POST" and template in ("/api/cart/items", "/api/checkout") and r < 0.6:
            status = 201
    size = 0 if status in (204, 304) else rng.randint(200, 24_000)
    return nginx_line(
        ts, client_ip(rng), method, path, status, size, rt if rt is not None else rng.lognormvariate(-3.0, 0.6), rng.choice(UAS)
    )


def edge_nginx(rng: random.Random, ts: datetime, _: State) -> str:
    method, template, _w = rng.choices(ENDPOINTS, weights=[e[2] for e in ENDPOINTS])[0]
    return nginx_request(rng, ts, method, template)


def checkout(rng: random.Random, ts: datetime, st: State) -> str:
    host = f"checkout-{rng.choice(['7d9f4', '7d9f4', 'b81c2'])}"
    order = rng.randint(100_000, 999_999)
    r = rng.random()
    common = {"host": host, "version": st.checkout_version, "trace_id": f"{rng.getrandbits(64):016x}"}
    if r < 0.35:
        return json_line(
            ts, "checkout-service", "INFO", f"Cart validated items={rng.randint(1, 7)}", path="/api/checkout", method="POST", **common
        )
    if r < 0.7:
        return json_line(
            ts,
            "checkout-service",
            "INFO",
            f"Checkout completed order_id={order} total={rng.randint(5, 900)}.{rng.randint(0, 99):02d}",
            **common,
        )
    if r < 0.97:
        return json_line(ts, "checkout-service", "INFO", f"Payment authorized for order {order} in {rng.randint(80, 600)} ms", **common)
    return json_line(
        ts, "checkout-service", "WARN", f"Retrying payment authorization for order {order} attempt {rng.randint(2, 3)}/3", **common
    )


def orders(rng: random.Random, ts: datetime, _: State) -> str:
    thread = f"http-nio-8080-exec-{rng.randint(1, 40)}"
    r = rng.random()
    if r < 0.5:
        return spring_line(
            ts, "INFO", thread, "c.s.orders.OrderRepository", f"Order {rng.randint(100_000, 999_999)} persisted in {rng.randint(3, 40)} ms"
        )
    if r < 0.93:
        return spring_line(ts, "INFO", thread, "c.s.orders.OrderService", f"Fetched order {rng.randint(100_000, 999_999)} from cache")
    if r < 0.995:
        return spring_line(
            ts, "WARN", thread, "c.s.orders.SlowQueryLogger", f"Slow query detected on orders table took {rng.randint(800, 2500)} ms"
        )
    # Rare, pre-existing: the pool occasionally runs dry for a single request.
    return spring_line(
        ts, "ERROR", thread, "c.s.orders.DataSourceGuard", "Could not acquire connection from pool HikariPool-1 after 30000ms"
    )


def payments(rng: random.Random, ts: datetime, _: State) -> str:
    order = rng.randint(100_000, 999_999)
    r = rng.random()
    host = f"payments-{rng.choice(['5c2aa', '91f03'])}"
    if r < 0.88:
        return json_line(
            ts,
            "payments-service",
            "INFO",
            f"Charge succeeded for order {order} amount={rng.randint(5, 900)}.{rng.randint(0, 99):02d} currency=USD",
            host=host,
        )
    if r < 0.97:
        return json_line(ts, "payments-service", "WARN", f"Card declined for order {order}: insufficient_funds", host=host)
    return json_line(ts, "payments-service", "WARN", f"Payment gateway latency high: {rng.randint(1200, 4000)}ms", host=host)


def inventory(rng: random.Random, ts: datetime, _: State) -> str:
    host = f"inventory-{rng.randint(1, 3)}"
    sku = rng.randint(1000, 9999)
    if rng.random() < 0.93:
        return syslog5424(
            ts,
            "INFO",
            host,
            "inventory-service",
            f"Reserved {rng.randint(1, 5)} units of SKU-{sku} for order {rng.randint(100_000, 999_999)}",
        )
    return syslog5424(ts, "WARN", host, "inventory-service", f"Stock level low for SKU-{sku}: {rng.randint(0, 9)} remaining")


def auth(rng: random.Random, ts: datetime, _: State) -> str:
    user = rng.randint(1, 50_000)
    r = rng.random()
    if r < 0.6:
        return syslog3164(ts, "INFO", "auth-1", "auth-service", 812, f"User {user} logged in from {client_ip(rng)}")
    if r < 0.94:
        return syslog3164(ts, "INFO", "auth-1", "auth-service", 812, f"Token refreshed for user {user}")
    return syslog3164(ts, "WARN", "auth-1", "auth-service", 812, f"Invalid password for user {user} from {client_ip(rng)}")


@dataclass(frozen=True)
class ServiceSpec:
    name: str
    format: str
    per_minute: float  # at peak traffic
    emit: Emitter


SERVICES: tuple[ServiceSpec, ...] = (
    ServiceSpec("edge-nginx", "nginx", 90, edge_nginx),
    ServiceSpec("checkout-service", "json", 22, checkout),
    ServiceSpec("orders-service", "plain", 30, orders),
    ServiceSpec("payments-service", "json", 14, payments),
    ServiceSpec("inventory-service", "syslog", 18, inventory),
    ServiceSpec("auth-service", "syslog", 16, auth),
)
SERVICE_BY_NAME = {s.name: s for s in SERVICES}

# ---------------------------------------------------------------- incidents


@dataclass(frozen=True)
class Incident:
    name: str
    start: datetime
    minutes: int

    def active(self, t: datetime) -> bool:
        return self.start <= t < self.start + timedelta(minutes=self.minutes)

    def progress(self, t: datetime) -> float:
        return (t - self.start).total_seconds() / (self.minutes * 60)


INCIDENTS = ("db-pool", "deploy-npe", "products-5xx")
NPE = 'java.lang.NullPointerException: Cannot invoke "com.shop.checkout.Promo.getDiscount()" because "promo" is null'
STACK = [
    "\tat com.shop.checkout.PricingService.applyPromo(PricingService.java:142)",
    "\tat com.shop.checkout.CheckoutController.checkout(CheckoutController.java:88)",
    "\tat java.base/java.lang.Thread.run(Thread.java:1583)",
]


def _ts(rng: random.Random, minute: datetime) -> datetime:
    return minute + timedelta(seconds=rng.random() * 60)


def incident_lines(inc: Incident, rng: random.Random, minute: datetime, state: State, out: dict[str, Batch]) -> None:
    p = inc.progress(minute)
    if inc.name == "db-pool":
        # Ramp up, plateau, recover.
        intensity = min(1.0, p * 4) * min(1.0, (1 - p) * 5)
        for _ in range(poisson(rng, 110 * intensity)):
            thread = f"http-nio-8080-exec-{rng.randint(1, 200)}"
            msg = rng.choice(
                [
                    "HikariPool-1 - Connection is not available, request timed out after 30000ms.",
                    "Could not acquire a database connection from pool HikariPool-1 after 30000ms",
                    "Could not acquire connection from pool HikariPool-1 after 30000ms",
                ]
            )
            ts = _ts(rng, minute)
            out["orders-service"].add(ts, spring_line(ts, "ERROR", thread, "c.s.orders.DataSourceGuard", msg))
        for _ in range(poisson(rng, 70 * intensity)):
            ts = _ts(rng, minute)
            out["checkout-service"].add(
                ts,
                json_line(
                    ts,
                    "checkout-service",
                    "ERROR",
                    "Order service call failed: 503 Service Unavailable",
                    path="/api/checkout",
                    method="POST",
                    status=503,
                    host="checkout-7d9f4",
                    version=state.checkout_version,
                ),
            )
            out["edge-nginx"].add(ts, nginx_request(rng, ts, "POST", "/api/checkout", status=503, rt=30.0 + rng.random()))
    elif inc.name == "deploy-npe":
        if minute < inc.start + timedelta(minutes=1):
            ts = inc.start + timedelta(seconds=5)
            state.checkout_version = "v2.14.0"
            for host in ("checkout-7d9f4", "checkout-b81c2"):
                out["checkout-service"].add(
                    ts, json_line(ts, "checkout-service", "INFO", "Deployment started version=v2.14.0", host=host, version="v2.14.0")
                )
                later = ts + timedelta(seconds=20)
                out["checkout-service"].add(
                    later,
                    json_line(
                        later,
                        "checkout-service",
                        "INFO",
                        "Application started in 4.2 seconds version=v2.14.0",
                        host=host,
                        version="v2.14.0",
                    ),
                )
            return
        for _ in range(poisson(rng, 9)):
            ts = _ts(rng, minute)
            out["checkout-service"].add(
                ts,
                json_line(
                    ts,
                    "checkout-service",
                    "ERROR",
                    "Unhandled exception in POST /api/checkout",
                    error=NPE,
                    stack_trace="\n".join([NPE, *STACK]),
                    path="/api/checkout",
                    method="POST",
                    status=500,
                    host=rng.choice(["checkout-7d9f4", "checkout-b81c2"]),
                    version="v2.14.0",
                ),
            )
            out["edge-nginx"].add(ts, nginx_request(rng, ts, "POST", "/api/checkout", status=500, rt=0.08))
    elif inc.name == "products-5xx":
        intensity = min(1.0, p * 3) * min(1.0, (1 - p) * 4)
        for _ in range(poisson(rng, 60 * intensity)):
            status = rng.choice([502, 504, 504])
            ts = _ts(rng, minute)
            out["edge-nginx"].add(ts, nginx_request(rng, ts, "GET", "/api/products/{id}", status=status, rt=5.0 if status == 504 else 0.01))
        for _ in range(poisson(rng, 25 * intensity)):
            host = f"inventory-{rng.randint(1, 3)}"
            ts = _ts(rng, minute)
            out["inventory-service"].add(
                ts,
                syslog5424(
                    ts, "ERROR", host, "inventory-service", f"Upstream catalog-db timed out after {rng.choice([5000, 5000, 10000])} ms"
                ),
            )


# ---------------------------------------------------------------- generator


class LogGenerator:
    def __init__(self, seed: int | None = None, scale: float = 1.0, incidents: list[Incident] | None = None) -> None:
        self.rng = random.Random(seed)
        self.scale = scale
        self.incidents = incidents or []
        self.state = State()

    def minute(self, t: datetime) -> list[Batch]:
        """Lines for the minute starting at `t`, grouped per service/format, in timestamp order."""
        out = {s.name: Batch(s.name, s.format) for s in SERVICES}
        factor = daily_factor(t) * self.scale
        for spec in SERVICES:
            for _ in range(poisson(self.rng, spec.per_minute * factor)):
                ts = t + timedelta(seconds=self.rng.random() * 60)
                out[spec.name].add(ts, spec.emit(self.rng, ts, self.state))
        for inc in self.incidents:
            if inc.active(t):
                incident_lines(inc, self.rng, t, self.state, out)
        for b in out.values():
            b.items.sort(key=lambda item: item[0])
            if b.service == "orders-service":
                b.items = _with_stack_traces(self.rng, b.items)
        return [b for b in out.values() if b.items]

    def history(self, start: datetime, end: datetime) -> Iterator[tuple[datetime, list[Batch]]]:
        t = start.replace(second=0, microsecond=0)
        while t < end:
            yield t, self.minute(t)
            t += timedelta(minutes=1)


def _with_stack_traces(rng: random.Random, items: list[tuple[datetime, str]]) -> list[tuple[datetime, str]]:
    """Java stack traces follow some pool errors, as continuation lines (folded into the event by the parser)."""
    out: list[tuple[datetime, str]] = []
    for ts, ln in items:
        out.append((ts, ln))
        if " ERROR " in ln and "HikariPool" in ln and rng.random() < 0.3:
            out += [
                (ts, "java.sql.SQLTransientConnectionException: HikariPool-1 - Connection is not available"),
                (ts, "\tat com.zaxxer.hikari.pool.HikariPool.createTimeoutException(HikariPool.java:696)"),
                (ts, "\tat com.shop.orders.OrderRepository.save(OrderRepository.java:57)"),
            ]
    return out


def default_incidents(end: datetime) -> list[Incident]:
    """The scenario used by the seed: three incidents over the last ~26 hours, the last one ongoing."""
    end = end.replace(second=0, microsecond=0)
    return [
        Incident("products-5xx", end - timedelta(hours=16, minutes=20), 10),
        Incident("db-pool", end - timedelta(hours=7, minutes=10), 14),
        Incident("deploy-npe", end - timedelta(minutes=38), 600),
    ]


# ---------------------------------------------------------------- CLI


def _parse_incident(spec: str, now: datetime) -> Incident:
    """`name@+5m` (starts in 5 minutes) or `name` (starts now); optional `:minutes` duration."""
    name, _, rest = spec.partition("@")
    when, _, dur = rest.partition(":")
    if name not in INCIDENTS:
        raise SystemExit(f"unknown incident {name!r}; choose from {', '.join(INCIDENTS)}")
    offset = 0
    if when:
        unit = when[-1]
        num = int(when.lstrip("+")[:-1]) if unit in "smh" else int(when.lstrip("+"))
        offset = num * {"s": 1, "m": 60, "h": 3600}.get(unit, 60)
    default_minutes = {"db-pool": 8, "deploy-npe": 30, "products-5xx": 6}[name]
    return Incident(name, now + timedelta(seconds=offset), int(dur) if dur else default_minutes)


def _live(args: argparse.Namespace) -> None:
    import httpx

    now = datetime.now(UTC)
    incidents = [_parse_incident(s, now) for s in args.incident]
    gen = LogGenerator(seed=args.seed, scale=args.scale, incidents=incidents)
    url = args.api_url.rstrip("/") + "/api/ingest"
    headers = {"x-api-key": args.api_key}
    tick = float(args.interval)
    print(
        f"Sending logs to {url} every {tick:g}s (scale {args.scale}); incidents: {', '.join(i.name for i in incidents) or 'none'}",
        flush=True,
    )
    sent = 0
    # Each minute is generated ahead of time; lines are released as their timestamps come due.
    queue: dict[str, Batch] = {}
    next_minute = now.replace(second=0, microsecond=0)
    with httpx.Client(timeout=10, trust_env=False) as client:
        while True:
            started = time.monotonic()
            t = datetime.now(UTC)
            while next_minute <= t:
                for b in gen.minute(next_minute):
                    queue.setdefault(b.service, Batch(b.service, b.format)).items.extend(b.items)
                next_minute += timedelta(minutes=1)
            for batch in queue.values():
                due = [line for ts, line in batch.items if ts <= t]
                batch.items = [(ts, line) for ts, line in batch.items if ts > t]
                if not due:
                    continue
                res = client.post(
                    url,
                    params={"format": batch.format, "service": batch.service},
                    content="\n".join(due),
                    headers={**headers, "content-type": "text/plain"},
                )
                if res.status_code == 202:
                    sent += len(due)
                else:
                    print(f"{batch.service}: HTTP {res.status_code} {res.text[:200]}", file=sys.stderr, flush=True)
                    if res.status_code in (429, 503):
                        time.sleep(float(res.headers.get("retry-after", "2")))
            print(f"\r{sent} lines sent", end="", flush=True)
            time.sleep(max(0.0, tick - (time.monotonic() - started)))


def main() -> None:
    parser = argparse.ArgumentParser(description="Synthetic microservice log generator")
    sub = parser.add_subparsers(dest="cmd", required=True)
    sample = sub.add_parser("sample", help="print sample lines for one service")
    sample.add_argument("--service", choices=[s.name for s in SERVICES], default="edge-nginx")
    sample.add_argument("-n", type=int, default=10)
    sample.add_argument("--incident", choices=INCIDENTS)
    sample.add_argument("--seed", type=int)
    live = sub.add_parser("live", help="stream logs to a running API")
    live.add_argument("--api-url", default="http://localhost:4600")
    live.add_argument("--api-key", required=True)
    live.add_argument("--scale", type=float, default=1.0)
    live.add_argument("--interval", type=float, default=2.0, help="seconds between batches")
    live.add_argument("--incident", action="append", default=[], help="e.g. db-pool@+2m, deploy-npe@+30s:20, products-5xx")
    live.add_argument("--seed", type=int)
    args = parser.parse_args()
    if args.cmd == "sample":
        now = datetime.now(UTC).replace(second=0, microsecond=0)
        incs = [Incident(args.incident, now - timedelta(minutes=5), 10)] if args.incident else []
        gen = LogGenerator(seed=args.seed, incidents=incs)
        lines: list[str] = []
        while len(lines) < args.n:
            for b in gen.minute(now):
                if b.service == args.service:
                    lines += b.lines
        print("\n".join(lines[: args.n]))
    else:
        try:
            _live(args)
        except KeyboardInterrupt:
            print()


if __name__ == "__main__":
    main()
