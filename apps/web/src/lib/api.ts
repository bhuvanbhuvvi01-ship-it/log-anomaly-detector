export type Role = 'ADMIN' | 'ANALYST' | 'VIEWER';
export type Level = 'DEBUG' | 'INFO' | 'WARN' | 'ERROR' | 'FATAL';
export type IncidentStatus = 'OPEN' | 'ACKNOWLEDGED' | 'RESOLVED';
export type Severity = 'LOW' | 'MEDIUM' | 'HIGH' | 'CRITICAL';
export type AnomalyKind = 'SPIKE' | 'NEW_SIGNATURE';
export type LogFormat = 'auto' | 'json' | 'nginx' | 'apache' | 'syslog' | 'plain';

export interface User {
  id: string;
  email: string;
  name: string;
  role: Role;
  createdAt: string;
}

export interface ApiKey {
  id: string;
  name: string;
  prefix: string;
  createdAt: string;
  lastUsedAt: string | null;
  revokedAt: string | null;
}

export interface Signature {
  id: string;
  service: string;
  level: Level;
  kind: 'http' | 'app';
  template: string;
  tokenCount: number;
  firstSeen: string;
  lastSeen: string;
  totalCount: number;
  mergedIntoId: string | null;
  mergedSimilarity: number | null;
}

export interface SignatureListItem extends Signature {
  windowCount: number;
  series: number[];
  similarity: number | null;
  aliasCount: number;
  openAnomalies: number;
}

export interface SignatureDetail {
  signature: Signature;
  windowCount: number;
  stepSeconds: number;
  series: { t: string; count: number }[];
  facets: Record<string, { value: string; count: number }[]>;
  samples: { ts: string; line: string }[];
  similar: { id: string; template: string; service: string; level: Level; similarity: number }[];
  aliases: Signature[];
  anomalies: {
    id: string;
    incidentId: string;
    kind: AnomalyKind;
    startBucket: string;
    endBucket: string;
    peakCount: number;
    expected: number;
    score: number;
  }[];
  vectorBackend: string;
}

export interface IncidentSummary {
  id: string;
  title: string;
  status: IncidentStatus;
  severity: Severity;
  startedAt: string;
  lastActivityAt: string;
  resolvedAt: string | null;
  services: string[];
  peakScore: number;
  anomalyCount: number;
  hasNewSignature: boolean;
  summarySource: string | null;
}

export interface Anomaly {
  id: string;
  kind: AnomalyKind;
  signatureId: string;
  template: string;
  service: string;
  level: Level;
  startBucket: string;
  endBucket: string;
  peakBucket: string;
  peakCount: number;
  totalCount: number;
  expected: number;
  score: number;
  firstSeen: string;
  details: Record<string, unknown>;
}

export interface ChartSeries {
  signatureId: string;
  template: string;
  service: string;
  level: Level;
  role: 'anomalous' | 'correlated';
  counts: number[];
  expected: number | null;
  correlation: number | null;
}

export interface Hypothesis {
  key: string;
  title: string;
  confidence: number;
  label: 'high' | 'medium' | 'low';
  rationale: string;
  evidence: string[];
}

export interface IncidentDetail {
  incident: IncidentSummary;
  summary: string | null;
  summaryData: {
    headline?: string;
    hypotheses?: Hypothesis[];
    nextSteps?: string[];
    statusCodes?: { code: string; count: number }[];
    endpoints?: { endpoint: string; count: number }[];
    deploys?: { service: string; at: string; version: string | null }[];
  } | null;
  summaryModel: string | null;
  summaryError: string | null;
  summaryGeneratedAt: string | null;
  anomalies: Anomaly[];
  chart: {
    buckets: string[];
    bucketSeconds: number;
    start: string;
    end: string;
    series: ChartSeries[];
    deploys: { service: string; at: string; version: string | null }[];
  };
  samples: { signatureId: string; template: string; service: string; lines: string[] }[];
}

export interface PipelineStatus {
  redis: boolean;
  stream: { length?: number; pending?: number; lag?: number; consumers?: number; deadLetters?: number };
  totals: { in?: number; out?: number };
  detector: { lastBucket: string | null; evaluatedAt: string | null; bucketSeconds: number };
  vectorBackend: string;
  summarizer: { mode: 'local' | 'llm'; model: string | null };
  inProcess: boolean;
}

export interface Overview {
  hours: number;
  stepSeconds: number;
  totals: {
    signatures: number;
    newSignatures: number;
    mergedSignatures: number;
    events: number;
    errorEvents: number;
    openIncidents: number;
    incidents: number;
  };
  volume: { t: string; total: number; errors: number; warnings: number }[];
  incidents: IncidentSummary[];
  topSignatures: SignatureListItem[];
  pipeline: PipelineStatus;
}

export interface DetectorConfig {
  zThreshold: number;
  ewmaThreshold: number;
  ewmaAlpha: number;
  minVolume: number;
  minRatio: number;
  baselineBuckets: number;
  minBaselineBuckets: number;
  seasonality: 'none' | 'daily';
  seasonalPeriods: number;
  seasonalHalfWindow: number;
  newSignatureEnabled: boolean;
  newSignatureMinCount: number;
  newSignatureMinLevel: Level;
  newSignatureWindowBuckets: number;
  newSignatureTrackBuckets: number;
  warmupBuckets: number;
  mergeEnabled: boolean;
  mergeThreshold: number;
  episodeGapBuckets: number;
  incidentGapMinutes: number;
  incidentQuietMinutes: number;
}

export interface Paged<T> {
  data: T[];
  page: number;
  pageSize: number;
  total: number;
  totalPages: number;
}

/** Dispatched on window whenever an API call reports an expired or missing session. */
export const UNAUTHORIZED_EVENT = 'lad:unauthorized';

export class ApiError extends Error {
  constructor(
    public status: number,
    public code: string,
    message: string,
    public details?: { path: string; message: string }[],
  ) {
    super(message);
  }
}

/** Fetch wrapper for the same-origin /api proxy; the session rides in an httpOnly cookie. */
export async function api<T>(path: string, init: RequestInit & { json?: unknown } = {}): Promise<T> {
  const { json, ...rest } = init;
  const res = await fetch(`/api${path}`, {
    ...rest,
    credentials: 'same-origin',
    headers: { ...(json !== undefined ? { 'content-type': 'application/json' } : {}), ...rest.headers },
    body: json !== undefined ? JSON.stringify(json) : rest.body,
  });
  if (res.status === 204) return undefined as T;
  const data = (await res.json().catch(() => ({}))) as {
    error?: { code: string; message: string; details?: { path: string; message: string }[] };
  };
  if (!res.ok) {
    const err = data.error ?? { code: 'HTTP_ERROR', message: `Request failed (${res.status})` };
    const detail = err.details?.[0];
    const message = detail ? `${detail.path ? `${detail.path}: ` : ''}${detail.message}` : err.message;
    if (res.status === 401 && typeof window !== 'undefined' && !path.startsWith('/auth/')) {
      window.dispatchEvent(new Event(UNAUTHORIZED_EVENT));
    }
    throw new ApiError(res.status, err.code, message, err.details);
  }
  return data as T;
}
