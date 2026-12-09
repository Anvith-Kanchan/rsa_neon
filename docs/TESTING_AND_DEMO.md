# Testing and Demo

## Docker-based integration suite

Linux/macOS:

```bash
export REQUIREMENTS_FILE=requirements-ci.txt
export AUTH_ENABLED=true
export EMBEDDING_PROVIDER=hash
export EMBEDDING_DIMENSIONS=384
export LLM_PROVIDER=none
docker compose up --build -d
docker compose exec -T postgres createdb -U rsa_user rsa_neon_test
docker compose exec -T api alembic upgrade head
docker compose exec -T api python -m compileall -q app scripts tests
node --check app/frontend/app.js
node --test tests/frontend_smoke.test.cjs
docker compose exec -T api python -m unittest discover -s tests -v
docker compose down --volumes --remove-orphans
```

Windows PowerShell:

```powershell
$env:REQUIREMENTS_FILE = "requirements-ci.txt"
$env:AUTH_ENABLED = "true"
$env:EMBEDDING_PROVIDER = "hash"
$env:EMBEDDING_DIMENSIONS = "384"
$env:LLM_PROVIDER = "none"
docker compose up --build -d
docker compose exec -T postgres createdb -U rsa_user rsa_neon_test
docker compose exec -T api alembic upgrade head
docker compose exec -T api python -m compileall -q app scripts tests
node --check app/frontend/app.js
node --test tests/frontend_smoke.test.cjs
docker compose exec -T api python -m unittest discover -s tests -v
docker compose down --volumes --remove-orphans
```

The integration suite uses deterministic hash embeddings and a null LLM provider; external credentials are not required. The synthetic analytics dashboard is seeded automatically with a separate 180-day dataset and never creates fake customer requests. Use the Dataset selector to switch between synthetic demo and live PostgreSQL data. The Windows CI job runs Python compilation, frontend syntax/smoke tests, and Python unit tests without Docker Desktop; the full PostgreSQL/Redis integration suite remains covered by the Linux Compose job.
