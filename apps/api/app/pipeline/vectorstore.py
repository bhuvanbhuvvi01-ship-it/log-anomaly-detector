"""Nearest-neighbour search over signature embeddings.

Embeddings are stored portably as PostgreSQL `real[]`. Two interchangeable backends:

* `PgVectorStore`: when the pgvector extension is installed, cosine distance runs in the database
  (`embedding::vector(256) <=> query`), served by an HNSW expression index created by the migration.
* `PythonVectorStore`: loads candidate vectors and computes cosine similarity in-process. Fine for the
  thousands of signatures a typical deployment mines; the README documents pgvector for larger ones.

`VECTOR_BACKEND=auto` picks pgvector when the extension is present.
"""

from dataclasses import dataclass
from typing import Protocol

from sqlalchemy import text
from sqlalchemy.orm import Session

from app.pipeline.embedding import EMBEDDING_DIM, cosine


@dataclass(frozen=True)
class VectorFilter:
    service: str | None = None
    level: str | None = None
    kind: str | None = None
    exclude_id: str | None = None


def _where(f: VectorFilter) -> tuple[str, dict[str, object]]:
    clauses = ["merged_into_id IS NULL"]
    params: dict[str, object] = {}
    for col in ("service", "level", "kind"):
        value = getattr(f, col)
        if value is not None:
            clauses.append(f"{col} = :{col}")
            params[col] = value
    if f.exclude_id is not None:
        clauses.append("id <> :exclude_id")
        params["exclude_id"] = f.exclude_id
    return " AND ".join(clauses), params


class VectorStore(Protocol):
    name: str

    def nearest(self, db: Session, query: list[float], k: int, where: VectorFilter = VectorFilter()) -> list[tuple[str, float]]: ...


class PythonVectorStore:
    name = "python"

    def nearest(self, db: Session, query: list[float], k: int, where: VectorFilter = VectorFilter()) -> list[tuple[str, float]]:
        clause, params = _where(where)
        rows = db.execute(text(f"SELECT id, embedding FROM signatures WHERE {clause}"), params).all()  # noqa: S608 (fixed column names)
        scored = [(str(r[0]), cosine(query, list(r[1]))) for r in rows]
        scored.sort(key=lambda x: (-x[1], x[0]))
        return scored[:k]


class PgVectorStore:
    name = "pgvector"

    def nearest(self, db: Session, query: list[float], k: int, where: VectorFilter = VectorFilter()) -> list[tuple[str, float]]:
        clause, params = _where(where)
        literal = "[" + ",".join(f"{v:.6f}" for v in query) + "]"
        expr = f"(embedding::vector({EMBEDDING_DIM}))"
        sql = (
            f"SELECT id, 1 - ({expr} <=> CAST(:q AS vector({EMBEDDING_DIM}))) AS sim FROM signatures "  # noqa: S608 (fixed column names)
            f"WHERE {clause} ORDER BY {expr} <=> CAST(:q AS vector({EMBEDDING_DIM})), id LIMIT :k"
        )
        rows = db.execute(text(sql), {**params, "q": literal, "k": k}).all()
        return [(str(r[0]), float(r[1])) for r in rows]


def pgvector_installed(db: Session) -> bool:
    return bool(db.scalar(text("SELECT EXISTS (SELECT 1 FROM pg_extension WHERE extname = 'vector')")))


def make_vector_store(db: Session, backend: str) -> VectorStore:
    if backend == "python":
        return PythonVectorStore()
    if backend == "pgvector":
        if not pgvector_installed(db):
            raise RuntimeError("VECTOR_BACKEND=pgvector but the pgvector extension is not installed in this database")
        return PgVectorStore()
    return PgVectorStore() if pgvector_installed(db) else PythonVectorStore()
