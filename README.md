# Invoice Intelligence Platform

[![CI](https://github.com/shreyescodes/Invoice-Intelligence-Platform/actions/workflows/ci.yml/badge.svg)](https://github.com/shreyescodes/Invoice-Intelligence-Platform/actions/workflows/ci.yml)
![Python 3.12](https://img.shields.io/badge/python-3.12-3776ab)
![React 19](https://img.shields.io/badge/react-19-149eca)
![PostgreSQL 16](https://img.shields.io/badge/postgresql-16-336791)
[![License: MIT](https://img.shields.io/badge/license-MIT-green)](LICENSE)

Accounts-payable automation for supplier invoices. Every invoice that arrives is read, matched against
the ERP's purchase order and goods receipt, checked for duplicates and arithmetic errors, scored for
anomalies against the vendor's own history, and then either **approved and posted to the ERP
automatically** or **routed to an approver with the exact reasons it was stopped**.

![Overview dashboard](docs/screenshots/04-overview.png)

---

## Contents

- [What it does](#what-it-does)
- [What's real and what's simulated](#whats-real-and-whats-simulated)
- [Extraction accuracy on real invoices](#extraction-accuracy-on-real-invoices)
- [Screenshots](#screenshots)
- [Architecture](#architecture)
- [Quick start](#quick-start)
- [Demo walkthrough](#demo-walkthrough)
- [Configuration](#configuration)
- [Development](#development)
- [Project layout](#project-layout)
- [Engineering notes](#engineering-notes)
- [Limitations](#limitations)

## What it does

| Stage | What happens | Where |
|---|---|---|
| **Capture** | ZUGFeRD / Factur-X / XRechnung e-invoices are read from their embedded XML. Other PDFs are parsed from the text layer, recognising labels in six languages, values beside or below their label, and locale number formats; the subtotal, tax and total are chosen so that they add up. Every field carries a confidence. Low-confidence documents can be refined by an LLM, and scans can go through Azure AI Document Intelligence. | [`extraction/`](backend/app/services/extraction) |
| **Vendor match** | The vendor is resolved against a local replica of the ERP supplier master by GSTIN, falling back to fuzzy name matching (flagged as a warning). | [`vendors.py`](backend/app/services/vendors.py) |
| **Validation** | Ten rules: required fields, vendor master, duplicates (normalised invoice number, or same amount within a week), line totals, invoice total, GST slab, dates, PO reference, **2-way price match** and **3-way goods-receipt match** against quantities received but not yet invoiced. | [`validation.py`](backend/app/services/validation.py) |
| **Risk scoring** | An Isolation Forest scores vendor-relative features (amount vs. the vendor's median, tax-rate drift, re-billing gaps, round sums). The score is calibrated to 0–1 and always comes with plain-language reasons. | [`anomaly.py`](backend/app/services/anomaly.py) |
| **Policy** | Rules in a small typed [policy language](docs/policy-language.md) add custom checks, decide which invoices go to review and set approval limits. The default rules auto-approve only if every check passed, the amount is under the auto-approval limit, extraction is confident and the risk is low. A policy file is compiled and type-checked before it can run, and every decision records the policy version. | [`default_policy.rules`](backend/app/services/default_policy.rules), [`policylang/`](backend/app/policylang) |
| **Approval** | Approvers decide in the UI. Segregation of duties (nobody approves an invoice they uploaded), approval limits by role, optimistic locking against double decisions, and a full audit trail. | [`invoices.py`](backend/app/services/invoices.py) |
| **ERP posting** | Approved invoices are posted to the ERP with an idempotency key, so retries can never double-book. Transient failures retry with exponential backoff; business rejections park the invoice for an operator. | [`pipeline.py`](backend/app/services/pipeline.py) |
| **Analytics** | KPI dashboard (spend, straight-through rate, cycle time, exceptions) and an **Ask** page that answers questions with read-only SQL, curated or LLM-generated, behind an AST-level guard. | [`analytics.py`](backend/app/services/analytics.py), [`ask.py`](backend/app/services/ask.py) |

## What's real and what's simulated

The platform's own logic is real and tested. The systems around it are stand-ins you swap for your own.

| Part | Status |
|---|---|
| Extraction, validation rules, 3-way match, policy language and approval policy, segregation of duties, audit trail, job queue, retries, idempotent posting, auth, SQL guard, API, UI | **Real.** 256 backend and 101 frontend tests with [enforced coverage](#test-coverage), Playwright end-to-end tests; runs locally against SQLite and in CI against PostgreSQL. |
| Extraction on documents this project didn't create | **Measured** on 115 public invoices; see [below](#extraction-accuracy-on-real-invoices). |
| ZUGFeRD / Factur-X e-invoice reading | **Real**, exercised on 104 corpus e-invoices. |
| ERP: ERPNext | **Real.** [`erpnext.py`](backend/app/services/erpnext.py) reads suppliers, purchase orders and goods receipts from ERPNext and posts submitted Purchase Invoices against the PO, idempotently. CI starts ERPNext v16, books a supplier, items, POs and goods receipts, and runs the pipeline against it ([test](backend/tests/integration/test_erpnext_live.py)). |
| ERP: demo stack | **Real ERPNext.** `docker compose` starts ERPNext v16 next to the platform, and [`iip erpnext-setup`](backend/app/demo/erpnext_setup.py) books the demo company into it: 8 suppliers and 10 submitted purchase orders with goods receipts. Approved invoices are posted to ERPNext as Purchase Invoices you can open there. The SAP S/4HANA-shaped [`erp-mock/`](erp-mock) is still used by the backend tests and the no-Docker setup; the `mock-erp-usage` branch runs the whole demo on it. |
| Demo data | **Synthetic.** Twelve months of history are generated straight into the database by `iip seed`, and the 12 sample PDFs are rendered by the project. Company names are fictional. |
| Anomaly model | **Trained on synthetic data** (and so evaluated on it). Retrain on your own approved invoices with `iip train-anomaly --from-db`. |
| LLM refinement, Azure Document Intelligence, Azure Blob Storage | **Adapters**, tested against recorded or fake responses, not against the live services. |
| Azure deployment (Bicep) | **Compiled in CI, not yet deployed.** |

## Extraction accuracy on real invoices

Before this benchmark existed, the extractor had only seen invoices it rendered itself, and it scored
**0%** on real ones (invoice number, date and total all correct). It was then rebuilt on general rules:
multilingual labels, locale number and date formats, values printed under their headings, sender-line
and legal-form vendor detection, EU VAT formats, and totals chosen by consistency. Accuracy was
measured on [115 public invoices](backend/benchmarks/realworld) from the invoice2data project and the
ZUGFeRD e-invoice corpus. **Test** documents come from producers that were never looked at during
development:

| Field | Dev (66 docs) | Held-out test (49 docs) |
|---|---|---|
| Total amount | 98% | 90% |
| Subtotal | 90% | 88% |
| Tax amount | 93% | 82% |
| Vendor name | 91% | 98% |
| Vendor VAT ID | 97% | 96% |
| Invoice number | 91% | 57% |
| Invoice date | 89% | 55% |
| **Invoice number + date + total all correct** | **86%** | **45%** |

The gap on invoice numbers and dates is the honest limit of a rule-based parser on unseen layouts.
Those invoices land in the review queue with a low-confidence flag rather than being approved.
`uv run python -m benchmarks.realworld.run` reproduces the numbers, and CI fails if the held-out rate
drops below 40%. Full method and per-producer results:
[RESULTS.md](backend/benchmarks/realworld/RESULTS.md).

## Screenshots

Every image below was captured by [a Playwright script](frontend/e2e/screenshots.spec.ts) that drives
the real application against a freshly seeded stack. Nothing is mocked up.

| | |
|---|---|
| ![Upload](docs/screenshots/02-upload.png) **Upload.** Drag and drop PDFs; each one is queued and processed in the background. | ![Auto-approved](docs/screenshots/03-invoice-auto-approved.png) **Straight-through.** A clean invoice is matched to its PO, auto-approved and posted to the ERP within seconds. |
| ![Review queue](docs/screenshots/06-review-queue.png) **Review queue.** Exceptions, oldest first, each with the reasons it was stopped and its risk score. | ![Price variance](docs/screenshots/07-invoice-exception.png) **Price variance.** Laptops billed 12% above the PO price, shown beside the rendered document. |
| ![3-way match](docs/screenshots/10-three-way-match-exception.png) **3-way match.** Six trips billed, four received: the affected lines are highlighted. | ![Approval](docs/screenshots/08-approve-override.png) **Override with a reason.** Approving an exception shows what is being overridden and records the comment. |
| ![Audit trail](docs/screenshots/09-invoice-approved-audit-trail.png) **Audit trail.** Every state change, actor and ERP document number. | ![Invoices](docs/screenshots/05-invoices.png) **Invoices.** Filter by status and vendor, search, page; rows refresh while invoices are in flight. |
| ![Ask](docs/screenshots/12-ask.png) **Ask.** Natural-language questions answered with guarded, read-only SQL (shown on demand). | ![Vendors](docs/screenshots/11-vendors.png) **Vendors.** Supplier master replicated from the ERP, with spend and open items. |
| ![Dark theme](docs/screenshots/13-overview-dark.png) **Dark theme.** Every colour is a design token with its own dark value. | ![API docs](docs/screenshots/14-api-docs.png) **API.** Typed OpenAPI 3.1 contract; the frontend's client is generated from it. |

<details>
<summary>Sign-in screen</summary>

![Sign in](docs/screenshots/01-sign-in.png)
</details>

## Architecture

```mermaid
flowchart LR
    user([AP clerk / approver]) --> web["web<br/>React SPA on nginx"]
    web -- "/api (same origin)" --> api["api<br/>FastAPI"]
    api --> pg[("PostgreSQL<br/>invoices, audit, job queue")]
    api --> store[("Document store<br/>local disk / Azure Blob")]
    worker["worker<br/>job runner"] --> pg
    worker --> store
    worker -- "PO lookup, posting<br/>(idempotent)" --> erp["ERP<br/>ERPNext, or SAP-shaped mock"]
    worker -. optional .-> di["Azure AI<br/>Document Intelligence"]
    worker -. optional .-> llm["LLM<br/>OpenAI / Azure OpenAI / Ollama"]
    api -. "Ask: read-only role" .-> pg
    prom["Prometheus + Grafana"] -. scrape /metrics .-> api & worker
```

- **One relational database, one queue.** Invoices, line items, check results, the audit trail and the
  job queue all live in PostgreSQL. A job is inserted in the same transaction as the state change that
  needs it (a transactional outbox), and workers claim jobs with `FOR UPDATE SKIP LOCKED`, so you can
  run any number of replicas. See [ADR 0002](docs/adr/0002-database-job-queue.md).
- **The API never blocks on slow work.** Uploads return `202 Accepted` and the UI polls while an
  invoice is in flight; extraction, ERP calls and scoring all happen in the worker.
- **Adapters at the edges.** Storage (local / Azure Blob), extraction (PDF text / Azure Document
  Intelligence), LLM (any OpenAI-compatible endpoint) and the ERP client are swappable through
  configuration; the core pipeline doesn't know which one it is talking to.

```mermaid
stateDiagram-v2
    [*] --> received: upload
    received --> processing: worker picks up job
    processing --> approved: all checks pass, low risk, under limit
    processing --> needs_review: any exception
    processing --> failed: unreadable document / retries exhausted
    needs_review --> approved: approver
    needs_review --> rejected: approver (reason required)
    approved --> posted: ERP accepts (idempotent)
    approved --> failed: ERP rejects
    failed --> received: admin retry (processing)
    failed --> approved: admin retry (posting)
    posted --> [*]
    rejected --> [*]
```

More detail on the data model, rules and guardrails is in [docs/architecture.md](docs/architecture.md).

## Quick start

### With Docker (recommended)

```bash
git clone https://github.com/shreyescodes/Invoice-Intelligence-Platform.git
cd Invoice-Intelligence-Platform
docker compose up --build
```

Open **http://localhost:8080** and sign in with one of the demo accounts (they're also listed on the
sign-in screen):

| Role | Email | Password | Can |
|---|---|---|---|
| AP clerk | `clerk@acme.test` | `clerk-demo-pass` | upload, view |
| Approver | `approver@acme.test` | `approver-demo-pass` | approve or reject up to ₹10 L |
| Admin | `admin@acme.test` | `admin-demo-pass` | approve any amount, retry failed invoices |

On first start, compose:

1. starts ERPNext and creates its site (the slow part: allow 5 to 10 minutes, and a few GB of memory);
2. runs `iip erpnext-setup`, which completes ERPNext's setup wizard for the demo company, creates an
   integration user with the platform's API key, and books the suppliers, items, purchase orders and
   goods receipts;
3. runs the migrations and the demo seed (users, the vendor master from ERPNext, a year of invoice
   history, and 11 fresh invoices that go through the live pipeline).

Later starts reuse the ERPNext site and take seconds. The API docs are at
http://localhost:8080/api/docs.

ERPNext itself is at **http://localhost:8180** (`Administrator` / `admin`). Suppliers are numbered
100010–100017 and purchase orders 4500012101–4500012110, as in SAP; the invoices the platform posts
appear under **Buying › Purchase Invoice**. `docker compose down -v` deletes everything, ERPNext
included. The credentials in [`docker-compose.yml`](docker-compose.yml) are for local use only.

Optional profiles:

```bash
docker compose --profile observability up   # + Prometheus :9090 and a provisioned Grafana dashboard :3000
docker compose --profile llm up -d ollama && docker compose exec ollama ollama pull qwen2.5-coder:7b
LLM_PROVIDER=openai docker compose --profile llm up   # free-form questions on the Ask page
```

### Without Docker

Needs Python 3.12, [uv](https://docs.astral.sh/uv/) and Node 22. SQLite is used by default.

```bash
# 1. Mock ERP (terminal 1). For ERPNext instead: `docker compose -f deploy/erpnext/compose.yml up -d`,
#    set ERP_PROVIDER=erpnext, ERP_BASE_URL=http://localhost:8180, ERP_API_KEY, ERP_API_SECRET,
#    ERPNEXT_TAX_ACCOUNT="Input GST - AMI", and run `uv run iip erpnext-setup` before seeding.
cd erp-mock && uv sync && uv run uvicorn erp_mock.main:app --port 8100

# 2. API with an in-process worker (terminal 2)
cd backend && uv sync --all-extras
export DEMO_MODE=true EMBEDDED_WORKER=true          # PowerShell: $env:DEMO_MODE="true"; ...
uv run iip migrate && uv run iip seed --process
uv run uvicorn app.main:app --port 8000

# 3. Web app (terminal 3)
cd frontend && npm ci && npm run dev                 # http://localhost:5173
```

## Demo walkthrough

The seed uploads these invoices through the real pipeline. The PDFs are in
[`samples/invoices/`](samples/invoices), and `12-sharda-stationery-try-me.pdf` is left for you to
upload yourself.

| Invoice | What's wrong | Caught by | Outcome |
|---|---|---|---|
| Kaveri, Bluepeak, Sharda, Meridian | nothing | all checks pass | auto-approved, posted |
| Vertex `VIT-HYD-26-0318` | laptops billed 12% above PO price | 2-way price match | review |
| Ganesh `GFL/CHN/1187` | 6 trips billed, 4 received | 3-way goods receipt | review |
| Saffron `SCC-1418` | invoice number already paid | duplicate check | review |
| Orbit `OTS/26/10/0045` | about 9× the vendor's usual amount | anomaly model, auto-approval limit | review |
| Meridian `MFS-DEL-26-0074` | no PO reference | PO check, anomaly model | review |
| Kaveri `KIC/26-27/0419` | subtotal printed ₹200 higher than the lines | line totals | review |
| Nimbus `NPS/2026/118` | vendor not in the master, no PO | vendor match, PO check | review |

Things to try: sign in as the **clerk** and notice you can't approve; as the **approver**, approve the
Vertex invoice and watch it post to the ERP; try to approve something you uploaded yourself; run
`ERP_FAILURE_RATE=0.5 docker compose up erp` and watch the retries in the audit trail.

## Configuration

Settings are environment variables (or a `.env` file in `backend/`); the full list with defaults is
in [`backend/app/config.py`](backend/app/config.py). The important ones:

| Variable | Default | Purpose |
|---|---|---|
| `DATABASE_URL` | `sqlite:///./data/iip.db` | SQLAlchemy URL; `postgresql+psycopg://…` in every deployed environment |
| `ANALYTICS_DATABASE_URL` | — | Connection for the Ask page; point it at a role that can only read the `analytics_*` views |
| `JWT_SECRET` | dev value | Token signing key; **required** (≥ 32 chars) when `ENVIRONMENT=production` |
| `STORAGE_BACKEND` | `local` | `local` or `azure_blob` (`AZURE_STORAGE_ACCOUNT_URL`, managed identity) |
| `EXTRACTOR` | `pdf_text` | `pdf_text` or `azure_document_intelligence` (`AZURE_DI_ENDPOINT`) |
| `LLM_PROVIDER` | `none` | `openai` (any OpenAI-compatible URL via `LLM_BASE_URL`) or `azure_openai` |
| `ERP_PROVIDER` | `sap_mock` (`erpnext` in docker compose) | `sap_mock` (erp-mock) or `erpnext` |
| `ERP_BASE_URL` / `ERP_API_KEY` / `ERP_API_SECRET` | mock | ERP location and credentials (an ERPNext API key and secret) |
| `ERPNEXT_ADMIN_PASSWORD` | `admin` | ERPNext Administrator password, used by `iip erpnext-setup` and the bundled site |
| `ERPNEXT_TAX_ACCOUNT` / `ERPNEXT_COMPANY` | — | ERPNext account head for invoice tax (required), and the company if the site has several |
| `POLICY_FILE` | built-in | Policy rules ([reference](docs/policy-language.md)); check a file with `iip check-policy FILE` |
| `AUTO_APPROVE_LIMIT` | `250000` | Largest invoice that may be approved without a human |
| `APPROVER_LIMIT` | `1000000` | Largest invoice an approver (not admin) may approve |
| `ANOMALY_REVIEW_THRESHOLD` | `0.5` | Risk score at which an invoice goes to review |
| `PRICE_TOLERANCE_PCT` | `2.0` | Allowed unit-price deviation from the PO |
| `EMBEDDED_WORKER` | `false` | Run the worker inside the API process (single-process setups) |
| `DEMO_MODE` | `false` | Show demo accounts on the sign-in page; refused in production |

## Development

```bash
cd backend
uv run pytest --cov           # 256 tests (3 more need live ERPNext); set TEST_DATABASE_URL to run them against PostgreSQL
uv run python -m benchmarks.realworld.run   # extraction accuracy on 115 public invoices
uv run ruff check . && uv run ruff format --check .
uv run mypy app               # strict mode

cd frontend
npm run test:coverage         # Vitest with coverage (npm test without)
npm run lint && npm run typecheck
npm run e2e                   # Playwright smoke tests against a running stack
npm run screenshots           # regenerate docs/screenshots against a freshly seeded stack
npm run gen:api               # regenerate TypeScript types from openapi.json
```

### Test coverage

| Part | Tests | Coverage | CI fails below | Configured in |
|---|---|---|---|---|
| Backend | 256 | 89% (lines and branches) | 85% | [`backend/pyproject.toml`](backend/pyproject.toml) |
| Frontend | 101 | 95% lines, 84% branches | 90% lines, 80% branches | [`frontend/vite.config.ts`](frontend/vite.config.ts) |
| ERP mock | 13 | 99% (lines and branches) | 85% | [`erp-mock/pyproject.toml`](erp-mock/pyproject.toml) |

Each CI run shows the coverage tables in its job summary, and keeps the reports (`coverage.xml`,
`lcov.info`) as downloadable artifacts. Frontend tests render each page against an in-memory fake of the
API ([`src/test/`](frontend/src/test)), so they exercise the real data fetching, routing and auth. The
charts only draw at a real screen size, so they are exercised by the Playwright smoke tests, which load
the overview in a browser, rather than by these unit tests.

[CI](.github/workflows/ci.yml) runs the backend suite on **both PostgreSQL and SQLite**, checks that the
committed OpenAPI contract and generated client types are in sync, lints and builds the frontend,
compiles the Bicep templates, runs the Playwright smoke tests against the full `docker compose`
stack, scores extraction on the public invoice corpus, and runs the pipeline against a live ERPNext
site ([`deploy/erpnext`](deploy/erpnext/compose.yml)).

## Project layout

```
backend/              FastAPI app, worker and CLI (one image, three roles)
  app/api/            HTTP routes and dependencies (auth, roles)
  app/services/       extraction, validation, anomaly model, policy, pipeline, ERP client, analytics
  app/policylang/     the policy language: lexer, parser, type checker, compiler
  app/demo/           invoice PDF renderer and demo seed
  migrations/         Alembic migrations (schema + analytics views)
  tests/              unit, API and end-to-end pipeline tests; integration/ runs against live ERPNext
erp-mock/             SAP S/4HANA-shaped supplier / PO / supplier-invoice API with idempotent posting
frontend/             React 19 + TypeScript + Tailwind v4 SPA, nginx config, Playwright specs
infra/                Bicep: Azure Container Apps, PostgreSQL Flexible Server, Blob, Key Vault, ACR
deploy/               Postgres init, Prometheus rules, Grafana dashboard, ERPNext test site
docs/                 architecture, deployment and operations, ADRs, screenshots
samples/invoices/     the demo PDFs
```

## Engineering notes

- **Money is never a float.** `Decimal` with `NUMERIC(14,2)` columns end to end; the API serialises
  amounts as fixed-point strings.
- **Untrusted input everywhere.** File types are sniffed from magic bytes, not the client's
  `Content-Type`; storage keys are generated server-side; LLM-written SQL is parsed into an AST and
  must be a single `SELECT` over allowlisted views before it runs in a `READ ONLY` transaction with a
  statement timeout ([ADR 0003](docs/adr/0003-guarded-text-to-sql.md)).
- **Exactly-once effects on top of at-least-once jobs.** ERP postings carry an idempotency key (the
  invoice id), and handlers check the current state before acting, so a retried job is harmless.
- **Explainable automation.** Every automated decision stores its reasons (failed checks, risk drivers,
  policy limits), and every state change writes an audit event with the actor.
- **Policy as checked code.** Routing and approval rules are written in a small language that is
  type-checked against the invoice schema before it runs, can't fail at runtime, and treats missing
  data like SQL `NULL` ([ADR 0005](docs/adr/0005-policy-language.md)).
- **Operability.** Structured JSON logs with request ids, Prometheus metrics for HTTP, the pipeline,
  the queue and ERP calls, alert rules, liveness and readiness probes, and stale-lock recovery for
  crashed workers. See [docs/operations.md](docs/operations.md).
- **Typed contract.** The frontend's API types are generated from the backend's OpenAPI document, and
  CI fails if either side drifts.

Architecture decision records: [0001 PostgreSQL instead of Cosmos DB + Snowflake](docs/adr/0001-single-postgres-database.md) ·
[0002 database-backed job queue](docs/adr/0002-database-job-queue.md) ·
[0003 guarded text-to-SQL](docs/adr/0003-guarded-text-to-sql.md) ·
[0004 pluggable extraction](docs/adr/0004-pluggable-extraction.md) ·
[0005 policy language](docs/adr/0005-policy-language.md)

## Limitations

- On layouts it hasn't seen, the text parser finds invoice number, date and total together on about
  half of documents (see the benchmark). Totals, vendors and VAT IDs are far more reliable.
- The anomaly model ships trained on **synthetic** invoice streams. Its metrics (precision 0.98,
  recall 0.70 on a synthetic hold-out) say nothing about real fraud rates. Retrain on real history
  with `iip train-anomaly --from-db` once you have a few hundred approved invoices.
- The built-in extractor reads the PDF text layer. Scanned documents need the Azure Document
  Intelligence extractor (or another OCR adapter) and otherwise go to review.
- ERPNext is the one real ERP integration. SAP is represented only by the SAP-shaped mock; a real
  SAP OData client would be another implementation of the `Erp` protocol. Postings to ERPNext book
  the invoice's tax to a single account head rather than splitting CGST / SGST / IGST.
- Login throttling is per API process. Put a shared store or the edge WAF in front for stricter limits.
- Authentication is local accounts with JWTs; single sign-on (Entra ID / OIDC) is the natural next step.

## License

[MIT](LICENSE)
