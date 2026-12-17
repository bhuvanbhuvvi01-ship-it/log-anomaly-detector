# Signal: Semantic API & Log Anomaly Detector

[![CI](https://github.com/bhuvanbhuvvi01-ship-it/log-anomaly-detector/actions/workflows/ci.yml/badge.svg)](https://github.com/bhuvanbhuvvi01-ship-it/log-anomaly-detector/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776AB?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.165-009688?logo=fastapi&logoColor=white)
![Next.js 16](https://img.shields.io/badge/Next.js-16-000000?logo=nextdotjs&logoColor=white)
![PostgreSQL + pgvector](https://img.shields.io/badge/PostgreSQL-16%20%2B%20pgvector-4169E1?logo=postgresql&logoColor=white)
![Redis Streams](https://img.shields.io/badge/Redis-Streams-DC382D?logo=redis&logoColor=white)
![mypy strict](https://img.shields.io/badge/mypy-strict-2A6DB2)
![License: MIT](https://img.shields.io/badge/license-MIT-green)

**Signal turns a firehose of unstructured logs into a short list of things that actually changed, each with a drafted root cause.**

Ship nginx/Apache access logs, JSON application logs, syslog and plain text to one HTTP endpoint. Signal clusters every
line into a *signature* (a log template such as `Could not acquire connection from pool HikariPool-<NUM> after <NUM>ms`),
folds near-duplicate signatures together with embeddings, tracks each signature as a time series, and raises an incident
when one **spikes** or when a signature **never seen before** appears, for example right after a deploy. Every incident
gets a narrative summary (leading signal, correlated status codes and endpoints, deploy markers, sample lines, ranked
hypotheses and next steps), written by a deterministic local summarizer or, when configured, any OpenAI-compatible LLM.

Everything runs offline: the template miner, embedder, detector and summarizer are local implementations with no
external services.

![Incident detail: drafted root-cause summary and spike chart](docs/screenshots/incident-dark.png)

## Features

- **Ingestion API** for JSON lines, nginx / Apache (common + combined) access logs, RFC 3164 / RFC 5424 syslog and plain
  text (Spring Boot style, with stack traces folded into their event). Per-line format auto-detection. API keys (only a
  SHA-256 hash is stored), per-key rate limits, size limits, and **backpressure** (`503` + `Retry-After` when the
  pipeline falls behind).
- **Redis Streams pipeline**: one consumer group; `XREADGROUP` → process → `XACK`; `XAUTOCLAIM` takes over entries
  of crashed consumers; poison entries go to a dead-letter stream after `MAX_DELIVERIES`; consumed entry ids are
  committed in the same transaction as their effects, so redelivery is **effectively-once**.
- **Drain template mining** (fixed-depth parse tree) after masking UUIDs, timestamps, IPs, hex ids, emails and numbers.
  HTTP status codes are anchors that never generalise (`HTTP_200` and `HTTP_503` stay separate).
- **Embedding-based merging** of near-duplicate signatures (hashing vectoriser; cosine search in **pgvector** with an
  HNSW index, or in-process when the extension is missing) and **semantic signature search**.
- **Per-signature time series** in fixed buckets, with facet counts (status, endpoint, host, version) and reservoir
  samples.
- **Anomaly detection**: robust z-score (median / MAD) over a sliding baseline, EWMA trend guard, minimum volume and
  ratio guards, optional **daily seasonality**, and **new-signature** detection with warm-up.
- **Incidents** group co-occurring anomalies, extend while the problem continues and auto-resolve when quiet.
- **Drafted root-cause summaries**: local rule-based narrative + hypotheses, or an OpenAI-compatible LLM (tested against
  a local fake server) with automatic fallback.
- **Dashboard**: live stream rate over SSE, event volume with incident bands, anomaly timeline, top signatures with
  sparklines, incident detail with summary, chart and sample lines, signature explorer (text + semantic), log submission,
  API keys, detector tuning, team roles. Dark and light themes, skeletons, empty states, toasts, responsive.
- **RBAC**: `ADMIN` ⊇ `ANALYST` ⊇ `VIEWER`; the first account becomes admin. JWT in an httpOnly cookie behind a
  same-origin proxy.
- **Realistic generator**: six microservices in four formats with a daily traffic curve and three injectable incidents
  (DB connection-pool exhaustion, a NullPointerException after a deploy, a 5xx burst on one endpoint), used by the seed
  and the live demo.

## Screenshots

| Overview (dark) | Overview (light) |
| --- | --- |
| ![](docs/screenshots/overview-dark.png) | ![](docs/screenshots/overview-light.png) |

| Deploy regression incident | Incident (light) |
| --- | --- |
| ![](docs/screenshots/incident-deploy-regression-dark.png) | ![](docs/screenshots/incident-light.png) |

| Semantic signature search | Signature detail |
| --- | --- |
| ![](docs/screenshots/signatures-semantic-dark.png) | ![](docs/screenshots/signature-detail-dark.png) |

| Send logs & API keys | Detector settings | Mobile |
| --- | --- | --- |
| ![](docs/screenshots/ingest-dark.png) | ![](docs/screenshots/settings-dark.png) | ![](docs/screenshots/mobile-incident-dark.png) |

## Architecture

```mermaid
flowchart LR
  subgraph Sources
    N[nginx / apache<br/>access logs]
    J[JSON app logs]
    S[syslog 3164 / 5424]
    P[plain text +<br/>stack traces]
  end
  subgraph Web["web (Next.js)"]
    UI[Dashboard]
    PX["/api/* proxy<br/>(SSE pass-through)"]
  end
  subgraph API["api (FastAPI)"]
    ING["POST /api/ingest<br/>API key · rate limit · backpressure"]
    REST[REST + SSE]
    subgraph Pipeline["pipeline (in-process or python -m app.worker)"]
      C[Consumer group<br/>XREADGROUP · XACK · XAUTOCLAIM]
      D[Detector + merger<br/>+ summarizer]
    end
  end
  R[(Redis<br/>Streams · rate limits · pub/sub)]
  PG[(PostgreSQL<br/>+ pgvector)]
  LLM[[OpenAI-compatible LLM<br/>optional]]
  N & J & S & P --> ING
  UI --> PX --> REST
  PX --> ING
  ING -- XADD --> R
  R -- entries --> C
  C -- signatures · counts · facets · samples --> PG
  D <--> PG
  D -. publish events .-> R
  R -. subscribe .-> REST
  D -. if LLM_API_KEY .-> LLM
  REST <--> PG
```

Four services: **web** (Next.js, proxies `/api/*` so the session cookie stays same-origin), **api** (FastAPI; with
`PIPELINE_IN_PROCESS=true` it also runs the stream consumer and detector as threads), **postgres**, **redis**. For more
throughput run `python -m app.worker` processes: consumers scale horizontally through the consumer group, and the
detector is guarded by a renewable Redis lease so exactly one process evaluates buckets.

## Detection pipeline

```mermaid
flowchart TD
  A[Raw line] --> B{Format}
  B -->|json / nginx / apache / syslog / plain / auto| C["ParsedRecord<br/>ts · service · level · message · status · endpoint · host · version"]
  C --> M["Mask variables<br/>UUID · TS · IP · HEX · NUM · EMAIL"]
  M --> DR["Drain parse tree per service+level<br/>length → first tokens → leaf · similarity ≥ 0.5"]
  DR --> SIG[(Signature)]
  SIG --> AGG["Per-bucket counts · facets · reservoir samples<br/>one transaction + processed stream ids"]
  SIG --> EMB["Hashing embedder<br/>unigrams · bigrams · stems · trigrams · concepts"]
  EMB --> MRG{"cosine ≥ 0.80<br/>same service/level<br/>equal anchors?"}
  MRG -->|yes| FOLD[Fold younger into older<br/>move history]
  AGG --> DET{"Each closed bucket"}
  DET --> NEW{"First seen ≤ 5 buckets ago,<br/>≥ WARN, ≥ 3 events,<br/>after warm-up?"}
  DET --> SPK{"volume ≥ 20 · ratio ≥ 3×<br/>robust z ≥ 6 (median/MAD)<br/>EWMA z ≥ 4 (skipped mid-episode)<br/>baseline: sliding or daily-seasonal"}
  NEW -->|yes| AN[Anomaly]
  SPK -->|yes| AN
  AN --> INC["Incident: anomalies within 10 min<br/>auto-resolve after 30 min quiet"]
  INC --> CTX["Context: series · correlation r · facets ·<br/>deploy markers · sample lines"]
  CTX --> SUM["Root-cause draft<br/>local rules · or LLM with local fallback"]
```

## Quickstart

### Docker Compose (one command)

```bash
cp .env.example .env          # set POSTGRES_PASSWORD, JWT_SECRET (openssl rand -hex 32), SEED_PASSWORD
docker compose up --build -d  # postgres (pgvector) + redis + migrations + api + web
docker compose --profile seed run --rm seed   # ~26 h of logs, 3 incidents detected and summarised
open http://localhost:3600     # admin@lad.dev / analyst@lad.dev / viewer@lad.dev, password = SEED_PASSWORD
```

Stream live logs (the seed prints an ingestion key):

```bash
docker compose --profile demo run --rm -e API_KEY=lad_... generator
```

### Local development

Requirements: Python 3.12+, Node 22, PostgreSQL 16 (pgvector optional), Redis 7.

```bash
cp .env.example .env            # point DATABASE_URL / REDIS_URL at your servers
make install                    # venv + npm ci
make migrate && make seed
PIPELINE_IN_PROCESS=true make dev-api   # API + pipeline on :4600 (or: make dev-api + make dev-worker)
make dev-web                            # dashboard on :3600
make demo API_KEY=lad_...               # live traffic; a DB-pool incident starts in 2 minutes
```

`python -m app.generator live --help` lists the incident scenarios (`db-pool`, `deploy-npe`, `products-5xx`) and timing
syntax (`db-pool@+2m:10`).

### Sending logs

```bash
# Raw lines: format=auto|json|nginx|apache|syslog|plain, service = default service name
curl -X POST "http://localhost:3600/api/ingest?format=nginx&service=edge-nginx" \
  -H "X-API-Key: lad_..." -H "Content-Type: text/plain" --data-binary @/var/log/nginx/access.log

# NDJSON
curl -X POST "http://localhost:3600/api/ingest" -H "Authorization: Bearer lad_..." \
  -H "Content-Type: application/x-ndjson" --data-binary @app.log.jsonl

# Structured events
curl -X POST "http://localhost:3600/api/ingest" -H "X-API-Key: lad_..." -H "Content-Type: application/json" \
  -d '{"service":"checkout","events":[{"level":"error","message":"Payment provider timeout","status":504}]}'
```

`202 {"accepted": n, "entryId": "...", "backlog": n}` means the batch is on the stream. Any shipper that can POST
batches (Vector `http` sink, Fluent Bit `http` output, a cron job) works.

## API

Interactive docs: `http://localhost:4600/api/docs`. All errors are `{"error": {"code", "message", "details?"}}`;
validation errors are `400 VALIDATION_ERROR` with `details: [{path, message}]`; unknown request fields are rejected.

| Method | Path | Role | Description |
| --- | --- | --- | --- |
| `GET` | `/health` | public | `{"status":"ok"}` or `503` (no internals exposed) |
| `POST` | `/api/auth/register` · `/login` · `/logout` | public | First account becomes `ADMIN`; sets the httpOnly session cookie |
| `GET` | `/api/auth/me` | any | Current user |
| `POST` | `/api/ingest` | API key or `ANALYST` | Queue a batch (text, NDJSON, or JSON `lines` / `events`) |
| `GET` | `/api/overview?hours=` | `VIEWER` | Totals, volume series, incidents, top signatures, pipeline status |
| `GET` | `/api/live` | `VIEWER` | SSE: `rate` every 2 s, `incident.created`, `incident.updated`, `signatures.merged` |
| `GET` | `/api/pipeline` | `VIEWER` | Stream length / lag / pending, consumers, dead letters, per-second rate |
| `GET` | `/api/signatures?q=&semantic=&service=&level=&kind=&sort=&hours=&page=&pageSize=` | `VIEWER` | Explorer; `semantic=true` ranks by embedding similarity |
| `GET` | `/api/signatures/facets` | `VIEWER` | Services and level counts |
| `GET` | `/api/signatures/{id}?hours=` | `VIEWER` | Series, facets, samples, similar signatures, merged aliases, anomalies |
| `GET` | `/api/incidents?status=&severity=&service=&page=` | `VIEWER` | Incident list |
| `GET` | `/api/incidents/{id}` | `VIEWER` | Summary, hypotheses, anomalies, chart series, deploy markers, samples |
| `PATCH` | `/api/incidents/{id}` | `ANALYST` | `{"status": "OPEN" \| "ACKNOWLEDGED" \| "RESOLVED"}` |
| `POST` | `/api/incidents/{id}/summary` | `ANALYST` | Redraft the summary now (rate limited) |
| `GET` / `PATCH` | `/api/detector/config` | `VIEWER` / `ADMIN` | Detector settings; PATCH is a partial update |
| `GET` / `POST` / `DELETE` | `/api/api-keys[/{id}]` | `ADMIN` | List, create (plaintext shown once), revoke |
| `GET` / `PATCH` | `/api/users[/{id}/role]` | `ADMIN` | Team and roles (the last admin cannot be demoted) |

Rate limits (per minute, Redis fixed window): credentials per IP (`AUTH_RATE_LIMIT_PER_MINUTE`), the rest of the API per
IP, ingestion per API key, summary redrafts per IP. Exceeding one returns `429` with `Retry-After`.

## Configuration

Every variable is in [`.env.example`](.env.example).

| Variable | Default | Purpose |
| --- | --- | --- |
| `DATABASE_URL` | required | PostgreSQL (`postgresql://…`; pgvector used when available) |
| `REDIS_URL` | required | Streams, rate limits, live events |
| `JWT_SECRET` | required (≥ 32 chars) | Signs session tokens |
| `PORT` | `4600` / `3600` | Listen port of the api / web container |
| `API_INTERNAL_URL` | `http://localhost:4600` | Where the web server proxies `/api/*` (read at request time) |
| `CORS_ORIGINS` | `http://localhost:3600` | Origins allowed to call the API directly |
| `REDIS_PREFIX` | `lad` | Namespace for every key, stream and channel |
| `PIPELINE_IN_PROCESS` | `false` | Run consumer + detector threads inside the API process |
| `INGEST_MAX_LINES` / `INGEST_MAX_BYTES` | `5000` / `2 MiB` | Batch limits (`413`) |
| `INGEST_MAX_BACKLOG` | `20000` | Lag + pending entries before ingestion returns `503 BACKPRESSURE` |
| `STREAM_MAXLEN` | `200000` | Approximate stream cap (safety net) |
| `CONSUMER_GROUP` / `CONSUMER_BATCH` / `CONSUMER_BLOCK_MS` | `processors` / `200` / `2000` | Consumer settings |
| `CLAIM_IDLE_MS` | `30000` | Pending entries idle this long are `XAUTOCLAIM`ed |
| `MAX_DELIVERIES` | `5` | Deliveries before dead-lettering |
| `BUCKET_SECONDS` | `60` | Time-series bucket width |
| `DETECTOR_INTERVAL_SECONDS` / `DETECTOR_GRACE_SECONDS` | `10` / `15` | Cycle period; wait for late lines before evaluating a bucket |
| `RETENTION_DAYS` | `14` | Counts, facets and samples older than this are pruned |
| `VECTOR_BACKEND` | `auto` | `auto`, `pgvector` or `python` |
| `DRAIN_DEPTH` / `DRAIN_SIMILARITY` / `DRAIN_MAX_CHILDREN` | `4` / `0.5` / `100` | Template miner |
| `LLM_API_KEY` / `LLM_BASE_URL` / `LLM_MODEL` / `LLM_TIMEOUT_SECONDS` | empty / OpenAI / `gpt-4o-mini` / `20` | Optional LLM summarizer |
| `RATE_LIMIT_PER_MINUTE` / `AUTH_…` / `INGEST_…` / `SUMMARY_…` | `300` / `10` / `600` / `10` | Rate limits |
| `SEED_PASSWORD` | required by the seed | Password of the demo users |

Detector thresholds (z, EWMA, volume, ratio, windows, seasonality, new-signature rules, merge threshold, incident gaps)
live in the database and are tuned by admins on the Settings page or via `PATCH /api/detector/config`.

## How it works

### Parsing and masking
Each line becomes a record with a timestamp (normalised to UTC), service, level and the *message* used for mining. Access
logs become `METHOD /path HTTP_<status>` (level derived from the status); JSON logs resolve common aliases
(`msg`/`message`, `severity`/`level`, `service.name`, `http.status_code`, …) and append the error field; syslog derives
the level from the priority. Indented frames, `Caused by:` and fully-qualified exception headers are folded into the
preceding event, so a Java stack trace counts once. Variables are masked in order: UUID, email, timestamp, IPv4/IPv6,
hex ids, then numbers that are not glued to a word (`/orders/123` → `/orders/<NUM>`, `30000ms` → `<NUM>ms`, while
`HTTP_503`, `v2.14.0` and `sha256` survive).

### Drain
A tree per (service, level): first the token count, then the first `depth − 2` tokens (tokens with digits go through a
shared `<*>` child, at most `max_children` children per node), then a list of clusters. A message joins the most similar
cluster when `sim = equal non-wildcard tokens / length ≥ 0.5`, and differing positions become `<*>`. Workers keep the
tree in memory, persist new and generalised templates in the same transaction as their counts, and periodically sync
with signatures created by other workers or changed by the merger.

### Embeddings and merging
Drain cannot merge messages of different lengths (`acquire connection` vs `acquire a database connection`). Each template
is embedded with a deterministic signed feature-hashing vectoriser (512 dims, BLAKE2b): word unigrams and bigrams,
CamelCase sub-words, light stems, character trigrams and a small log-domain concept lexicon (`timeout ≈ timed out ≈
deadline`, `db ≈ sql ≈ hikari`), sublinear TF, L2-normalised. Vectors are stored as `real[]`; with pgvector the merge
and search queries run `embedding::vector(512) <=> query` served by an HNSW expression index, otherwise cosine
similarity is computed in-process. The younger signature is folded into the older when cosine ≥ 0.80, service, level
and kind match, and the *anchors* (HTTP status codes, exception class names) are identical. Its counts, facets, samples
and spike anomalies move to the survivor; a "new signature" anomaly on it is dropped as a false positive.

### Spike detection
For every closed bucket and every signature with events, the baseline is the previous `baselineBuckets` (default 60),
or, with daily seasonality, the same time of day on the previous `seasonalPeriods` days ± `seasonalHalfWindow`
buckets. A bucket is a spike only if all guards pass:

```
volume      x ≥ minVolume (20)
ratio       x ≥ minRatio (3) × max(median, 1)
robust z    (x − median) / max(1.4826 · MAD, √(median + 1)) ≥ zThreshold (6)
EWMA z      (x − ewma) / max(ewm_std, √(ewma + 1)) ≥ ewmaThreshold (4)   — skipped while an episode continues
```

The median/MAD baseline ignores past spikes; the Poisson-style floor `√(median+1)` keeps flat or all-zero baselines from
producing absurd scores; the EWMA guard stops slow ramps from firing; consecutive spike buckets (gaps ≤
`episodeGapBuckets`) extend one anomaly episode with its peak, expected level and z-score.

### New signatures
A signature first seen within the last `newSignatureWindowBuckets` that reaches `newSignatureMinCount` events at level ≥
`newSignatureMinLevel` raises an anomaly, but only after the system has `warmupBuckets` of history (on day one
everything is new). While it keeps occurring (up to `newSignatureTrackBuckets`) its incident stays active.

### Incidents and summaries
Anomalies within `incidentGapMinutes` of an open incident join it; incidents auto-resolve after `incidentQuietMinutes`
without anomalies. Each bucket is evaluated exactly once (a cursor in the database), so the seed's history and live
traffic go through the same code. The summarizer collects the anomalous signatures with their series, the signatures that
rose with the lead (Pearson r ≥ 0.7), window-scoped facets, deployment markers up to 45 minutes before the start, and
sample lines. A rule table (pool exhaustion, null dereference, timeouts, unavailable dependency, memory, disk, rate
limiting, auth, 5xx) scores hypotheses from the evidence, boosting a code regression when a never-seen signature follows
a deploy. With `LLM_API_KEY` the facts and the local draft go to `POST {LLM_BASE_URL}/chat/completions`; any error falls
back to the local summary and records why.

## Testing

```bash
make lint typecheck test
```

- **pytest (120 tests)** against real PostgreSQL (with pgvector) and real Redis: every parser and format, masking, Drain
  clustering/routing/anchors, embedder, merging with both vector backends and alias resolution, detector math edge cases
  (flat/zero baselines, outliers, ramps, seasonality), new-signature warm-up, episodes and incident grouping, consumer
  group + `XAUTOCLAIM` recovery of a crashed consumer, idempotent redelivery, dead-lettering, the local summarizer and
  the LLM summarizer against a fake OpenAI server, API RBAC/validation, a real `429` per rate-limit group, backpressure
  `503`, the SSE stream over a real server, and the full seed scenario end to end.
- **vitest**: proxy (body/header forwarding, SSE pass-through, cookies, 502), Markdown subset, chart helpers, partial
  config diffs.
- Tests only touch the `logs_test` database and Redis keys under `lad:test:*`.

## Deployment (Railway or any container host)

Create four services from this repository: **postgres** (a pgvector-enabled template, or plain PostgreSQL), **redis**,
**api** and **web**.

| Service | Dockerfile path | Start | Variables |
| --- | --- | --- | --- |
| api | `apps/api/Dockerfile` | default CMD (listens on `$PORT`, binds `0.0.0.0`) | `DATABASE_URL`, `REDIS_URL`, `JWT_SECRET`, `ENVIRONMENT=production`, `PIPELINE_IN_PROCESS=true`, `CORS_ORIGINS`, `FORWARDED_ALLOW_IPS=*` |
| web | `apps/web/Dockerfile` | default CMD (listens on `$PORT`) | `API_INTERNAL_URL=http://<api private host>:<api port>` |

- Build context is the repository root for both Dockerfiles; health checks are `GET /health` on both services.
- Migrations: set the api **pre-deploy command** to `alembic upgrade head`.
- Demo data: run `SEED_PASSWORD=… python -m app.seed` once (idempotent: it skips when data exists; `--force` wipes and
  reseeds this app's tables).
- Optional extra **worker** services: same image, start command `python -m app.worker`, `PIPELINE_IN_PROCESS=false` on
  the api.

## Project layout

```
apps/api/app/
  pipeline/    parsers · masking · drain · embedding · vectorstore · registry · processor · streams · consumer · merge
  detection/   stats · detector · merger · context · summarizer · engine · config
  routers/     auth · users · api_keys · ingest · signatures · incidents · overview · live
  generator.py seed.py worker.py runner.py main.py
apps/web/src/  app router pages · components (charts, signal, ui) · lib (api, live, markdown, chart, format)
```

## License

MIT
