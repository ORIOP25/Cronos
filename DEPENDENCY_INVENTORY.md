# Dependency inventory

Last reviewed: 2026-12-29

The committed lockfiles are the complete transitive dependency inventories. The input manifests below are the maintained direct-dependency inventories.

## Runtime baselines

| Component | Baseline | Source |
| --- | --- | --- |
| Node.js | 24.19.0 (`.nvmrc`); `>=24.15.0` engine floor | `.nvmrc`, `frontend/package.json`, `frontend/Dockerfile` |
| Python | 3.14.7 in containers; `>=3.12` remains the package support floor | `backend/Dockerfile`, `backend/pyproject.toml` |
| PostgreSQL | 18-alpine, digest-pinned | Compose files and CI |
| Redis | 8.2-alpine, digest-pinned | Compose files and CI |
| Nginx | `nginx-unprivileged` 1.31-alpine, digest-pinned | `frontend/Dockerfile` |

## Frontend direct dependencies (`frontend/package.json`)

### Production

| Package | Version |
| --- | --- |
| `@clerk/localizations` | `^4.30.0` |
| `@clerk/react` | `^6.22.4` |
| `@coreui/coreui` | `^5.10.0` |
| `@coreui/icons` | `^3.1.0` |
| `@coreui/icons-react` | `^2.3.3` |
| `@coreui/react` | `^5.14.0` |
| `@tanstack/react-query` | `^5.108.9` |
| `axios` | `^1.23.0` |
| `react` | `^19.3.1` |
| `react-dom` | `^19.3.1` |
| `react-hot-toast` | `^2.6.1` |
| `react-router-dom` | `^7.18.8` |

### Development and quality tooling

| Package | Version |
| --- | --- |
| `@axe-core/playwright` | `^4.14.1` |
| `@clerk/backend` | `^3.41.0` |
| `@clerk/testing` | `^2.3.22` |
| `@eslint/js` | `^9.39.5` |
| `@playwright/test` | `^1.66.1` |
| `@testing-library/jest-dom` | `^8.0.0` |
| `@testing-library/react` | `^16.3.3` |
| `@testing-library/user-event` | `14.6.15` |
| `@vitejs/plugin-react` | `^6.4.0` |
| `@vitest/coverage-v8` | `^5.1.2` |
| `eslint` | `^9.39.5` |
| `eslint-plugin-react` | `^7.37.5` |
| `eslint-plugin-react-hooks` | `^7.1.1` |
| `eslint-plugin-react-refresh` | `^0.5.8` |
| `globals` | `^17.15.1` |
| `jsdom` | `^31.3.0` |
| `knip` | `^6.58.0` |
| `msw` | `3.0.13` |
| `vite` | `^8.4.6` |
| `vitest` | `^5.1.2` |

## Backend direct dependencies

### Runtime (`backend/requirements.in`)

`alembic==1.20.1`, `asyncpg==0.32.0`, `celery==5.7.0`, `clerk-backend-api==7.3.0`, `defusedxml==0.7.1`, `email-validator==2.4.0`, `fastapi==0.168.4`, `holidays==0.111`, `httpx==0.29.0`, `limits==5.8.0`, `openpyxl==3.1.5`, `ortools==9.15.6755`, `psycopg2-binary==2.9.13`, `pydantic==2.14.4`, `pydantic-settings==2.16.4`, `redis==8.2.1`, `slowapi==0.1.10`, `sqlalchemy[asyncio]==2.1.10`, `standardwebhooks==1.4.2`, `starlette==1.11.2`, `structlog==26.1.0`, `uvicorn==0.58.0`.

Every package the code imports is declared here, including `sqlalchemy`, `pydantic`, `starlette` and `limits`, which also arrive through `alembic`, `fastapi` and `slowapi`.

### Development and security tooling (`backend/requirements-dev.in`)

It includes `requirements.in`, then adds `pip==26.3.1`, `pip-audit==2.10.1`, `pip-tools==7.6.2`, `pytest==9.2.0`, `pytest-asyncio==1.5.0`, `pytest-cov==7.1.0`, `pytest-socket==0.8.1`, `pytest-xdist==3.9.0`, and `ruff==0.17.8`.

## Update and security controls

- Dependabot checks GitHub Actions, Docker (`/backend` and `/frontend`), root Docker Compose, npm, and pip weekly.
- npm and pip updates use production/development grouping.
- `frontend/package-lock.json`, `backend/requirements.txt`, and `backend/requirements-dev.txt` are regenerated lockfiles; Python locks include hashes.
- `npm run audit:production` in `frontend/` audits the production dependencies. `pip-audit` in the backend development tooling audits the Python lock.
- ESLint remains on the 9.x line.
