"""Initial schema: users, API keys, signatures + time series, incidents, anomalies.

Revision ID: 0001
Revises:
Create Date: 2026-12-06
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0001"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

EMBEDDING_DIM = 512


def upgrade() -> None:
    op.execute("CREATE TYPE role AS ENUM ('ADMIN', 'ANALYST', 'VIEWER')")
    op.execute("CREATE TYPE incident_status AS ENUM ('OPEN', 'ACKNOWLEDGED', 'RESOLVED')")
    op.execute("CREATE TYPE severity AS ENUM ('LOW', 'MEDIUM', 'HIGH', 'CRITICAL')")
    op.execute("CREATE TYPE anomaly_kind AS ENUM ('SPIKE', 'NEW_SIGNATURE')")
    op.execute(
        """
        CREATE TABLE users (
          id varchar(40) PRIMARY KEY,
          email varchar(254) NOT NULL UNIQUE,
          name varchar(100) NOT NULL,
          password_hash varchar(100) NOT NULL,
          role role NOT NULL DEFAULT 'VIEWER',
          created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE TABLE api_keys (
          id varchar(40) PRIMARY KEY,
          name varchar(100) NOT NULL,
          prefix varchar(20) NOT NULL,
          key_hash varchar(64) NOT NULL UNIQUE,
          created_by varchar(40) REFERENCES users(id) ON DELETE SET NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          last_used_at timestamptz,
          revoked_at timestamptz
        );
        CREATE TABLE signatures (
          id varchar(40) PRIMARY KEY,
          service varchar(100) NOT NULL,
          level varchar(10) NOT NULL,
          kind varchar(10) NOT NULL,
          template text NOT NULL,
          template_hash varchar(40) NOT NULL,
          token_count integer NOT NULL,
          embedding real[] NOT NULL,
          first_seen timestamptz NOT NULL,
          last_seen timestamptz NOT NULL,
          total_count bigint NOT NULL DEFAULT 0,
          merged_into_id varchar(40) REFERENCES signatures(id) ON DELETE SET NULL,
          merged_similarity double precision,
          merged_at timestamptz,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now(),
          CONSTRAINT signatures_identity_key UNIQUE (service, level, template_hash)
        );
        CREATE INDEX signatures_last_seen_idx ON signatures (last_seen);
        CREATE INDEX signatures_merged_into_idx ON signatures (merged_into_id);
        CREATE INDEX signatures_updated_at_idx ON signatures (updated_at);
        CREATE TABLE signature_counts (
          signature_id varchar(40) NOT NULL REFERENCES signatures(id) ON DELETE CASCADE,
          bucket timestamptz NOT NULL,
          count integer NOT NULL,
          PRIMARY KEY (signature_id, bucket)
        );
        CREATE INDEX signature_counts_bucket_idx ON signature_counts (bucket);
        CREATE TABLE signature_facets (
          signature_id varchar(40) NOT NULL REFERENCES signatures(id) ON DELETE CASCADE,
          bucket timestamptz NOT NULL,
          facet varchar(20) NOT NULL,
          value varchar(200) NOT NULL,
          count integer NOT NULL,
          PRIMARY KEY (signature_id, bucket, facet, value)
        );
        CREATE INDEX signature_facets_bucket_idx ON signature_facets (bucket);
        CREATE TABLE samples (
          id bigserial PRIMARY KEY,
          signature_id varchar(40) NOT NULL REFERENCES signatures(id) ON DELETE CASCADE,
          bucket timestamptz NOT NULL,
          ts timestamptz NOT NULL,
          line text NOT NULL
        );
        CREATE INDEX samples_signature_bucket_idx ON samples (signature_id, bucket);
        CREATE TABLE processed_entries (
          stream_id varchar(40) PRIMARY KEY,
          processed_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX ix_processed_entries_processed_at ON processed_entries (processed_at);
        CREATE TABLE incidents (
          id varchar(40) PRIMARY KEY,
          title varchar(300) NOT NULL,
          status incident_status NOT NULL DEFAULT 'OPEN',
          severity severity NOT NULL DEFAULT 'MEDIUM',
          started_at timestamptz NOT NULL,
          last_activity_at timestamptz NOT NULL,
          resolved_at timestamptz,
          services jsonb NOT NULL DEFAULT '[]',
          peak_score double precision NOT NULL DEFAULT 0,
          summary text,
          summary_data jsonb,
          summary_source varchar(20),
          summary_model varchar(100),
          summary_error varchar(300),
          summary_generated_at timestamptz,
          summary_stale boolean NOT NULL DEFAULT true,
          status_changed_by varchar(40) REFERENCES users(id) ON DELETE SET NULL,
          created_at timestamptz NOT NULL DEFAULT now(),
          updated_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX incidents_started_idx ON incidents (started_at);
        CREATE TABLE anomalies (
          id varchar(40) PRIMARY KEY,
          incident_id varchar(40) NOT NULL REFERENCES incidents(id) ON DELETE CASCADE,
          signature_id varchar(40) NOT NULL REFERENCES signatures(id) ON DELETE CASCADE,
          kind anomaly_kind NOT NULL,
          start_bucket timestamptz NOT NULL,
          end_bucket timestamptz NOT NULL,
          peak_bucket timestamptz NOT NULL,
          peak_count integer NOT NULL,
          total_count integer NOT NULL,
          expected double precision NOT NULL,
          score double precision NOT NULL,
          details jsonb NOT NULL DEFAULT '{}',
          created_at timestamptz NOT NULL DEFAULT now()
        );
        CREATE INDEX anomalies_signature_idx ON anomalies (signature_id, kind);
        CREATE INDEX anomalies_incident_idx ON anomalies (incident_id);
        CREATE TABLE kv (
          key varchar(60) PRIMARY KEY,
          value jsonb NOT NULL,
          updated_at timestamptz NOT NULL DEFAULT now(),
          updated_by varchar(40) REFERENCES users(id) ON DELETE SET NULL
        );
        """
    )
    # pgvector is optional: when the server ships it, enable it and index the embeddings for
    # in-database cosine search. Without it the app falls back to in-process search over real[].
    op.execute(
        f"""
        DO $$
        BEGIN
          IF EXISTS (SELECT 1 FROM pg_available_extensions WHERE name = 'vector') THEN
            BEGIN
              CREATE EXTENSION IF NOT EXISTS vector;
              EXECUTE 'CREATE INDEX signatures_embedding_hnsw ON signatures USING hnsw ((embedding::vector({EMBEDDING_DIM})) vector_cosine_ops)';
            EXCEPTION WHEN insufficient_privilege OR feature_not_supported OR undefined_object THEN
              RAISE NOTICE 'pgvector not enabled: %', SQLERRM;
            END;
          END IF;
        END $$;
        """
    )


def downgrade() -> None:
    op.execute(
        "DROP TABLE IF EXISTS kv, anomalies, incidents, processed_entries, samples, signature_facets, signature_counts, signatures, api_keys, users CASCADE"
    )
    op.execute("DROP TYPE IF EXISTS anomaly_kind, severity, incident_status, role")
