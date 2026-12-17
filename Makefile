.PHONY: install migrate seed dev-api dev-worker dev-web demo lint typecheck test build up

install:            ## API virtualenv + web dependencies
	cd apps/api && python3 -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
	cd apps/web && npm ci

migrate:            ## Apply database migrations
	cd apps/api && .venv/bin/alembic upgrade head

seed:               ## ~26 h of generated logs with three incidents (skips if data exists)
	cd apps/api && .venv/bin/python -m app.seed

dev-api:            ## API on :4600 (set PIPELINE_IN_PROCESS=true to run the pipeline inside it)
	cd apps/api && .venv/bin/uvicorn app.main:app --reload --port 4600

dev-worker:         ## Stream consumer + detector as a separate process
	cd apps/api && .venv/bin/python -m app.worker

dev-web:            ## Web on :3600
	cd apps/web && npm run dev

demo:               ## Stream live logs with a DB-pool incident in 2 minutes (API_KEY=lad_...)
	cd apps/api && .venv/bin/python -m app.generator live --api-key $(API_KEY) --incident db-pool@+2m

lint:
	cd apps/api && .venv/bin/ruff check . && .venv/bin/ruff format --check .
	cd apps/web && npm run lint

typecheck:
	cd apps/api && .venv/bin/mypy app tests
	cd apps/web && npm run typecheck

test:
	cd apps/api && .venv/bin/pytest -q
	cd apps/web && npm test

build:
	cd apps/web && npm run build

up:                 ## Whole stack in Docker
	docker compose up --build -d
