# Enterprise Vendor KYC & Compliance Automation Platform

A policy-driven vendor onboarding (KYB) prototype for Indian vendors. Upload a vendor's documents (PDF / JPG / PNG); the system extracts text (digital PDF text or OCR), has an LLM pull out structured fields, validates them with deterministic checks, cross-checks the documents against each other, and produces an explainable verdict (`APPROVED`, `REVIEW_REQUIRED`, `REJECTED`) with every flag linked back to the exact spot on the source document.

> **Status:** working prototype. Registry and sanctions data are **simulated** (see the table below). Accuracy has not yet been measured on a benchmark.

## How it works

```
upload ─► parse (PDF text, or OCR fallback) ─► LLM extraction (Pydantic schema)
      ─► evidence grounding (bounding boxes) ─► per-document rules (L1–L3)
      ─► cross-document rules (PAN↔GSTIN, names, entity type, checklist)
      ─► knockout / forced-review / score thresholds ─► verdict + flags + audit row
```

| Layer | What it checks |
|---|---|
| L1 – Hygiene | OCR confidence, AI confidence, organisation present, approved document type, date freshness |
| L2 – Registry | GSTIN / PAN / CIN format, GSTIN mod-36 checksum, simulated cancelled-ID list |
| L3 – Sanctions | Name vs a simulated watch-list |
| Cross-document | PAN embedded in GSTIN, entity type from PAN, name consistency, required-document checklist per entity type, single-character OCR auto-repair of GSTINs |

All weights, thresholds, whitelists, knockout rules and forced-review rules live in [`backend/app/config/policy.json`](backend/app/config/policy.json). A **knockout** rule forces `REJECTED` regardless of score; a **review-required** rule prevents `APPROVED`.

## Real vs simulated

| Capability | State |
|---|---|
| PDF text extraction, OCR fallback for scans, page rendering | Real |
| LLM structured extraction (Groq, Instructor + Pydantic) | Real |
| Evidence grounding and bounding-box viewer | Real |
| GSTIN checksum, PAN/GSTIN/CIN format, PAN↔GSTIN cross-check | Real |
| GSTIN / CIN "active or cancelled" status | **Simulated** (three hard-coded IDs) |
| Sanctions screening | **Simulated** (five hard-coded names, substring match) |
| Authentication, roles, human override | Not implemented yet |

## Run locally

**Backend** (Python 3.12 recommended)

```bash
cd backend
python -m venv .venv && source .venv/bin/activate     # Windows: .venv\Scripts\activate
pip install -r requirements.txt
cp .env.example .env                                   # then set GROQ_API_KEY
uvicorn app.main:app --reload                          # http://127.0.0.1:8000/docs
```

**Frontend**

```bash
cd frontend
cp .env.example .env        # VITE_API_URL, defaults to http://127.0.0.1:8000/api/v1
npm ci
npm run dev                 # http://localhost:5173
```

**Docker (backend)**

```bash
docker build -t vendor-kyc-api backend
docker run -p 8000:8000 -e GROQ_API_KEY=... -v kyc-data:/data vendor-kyc-api
```

## Tests

```bash
cd backend
pip install -r requirements-dev.txt
python -m pytest -rxX
```

The suite runs without the LLM or network. `tests/test_scenarios.py` encodes real-world vendor scenarios. Tests marked `xfail(strict=True)` document **known bugs** and state the desired behaviour; when a bug is fixed its test starts passing, the strict marker fails the build, and the marker is deleted. CI runs the backend tests and the frontend build on every push.

## API (main endpoints)

| Method | Path | Purpose |
|---|---|---|
| POST | `/api/v1/vendors` | Create a vendor case |
| POST | `/api/v1/vendors/{id}/documents` | Upload and extract one document (no verdict) |
| POST | `/api/v1/vendors/{id}/evaluate` | Run document + cross-document rules, store the verdict |
| GET | `/api/v1/vendors/{id}` · `/checklist` | Case detail and required-vs-received documents |
| GET | `/api/v1/vendors/{id}/documents/{doc}/pages/{n}` | Rendered page image for highlighting |
| POST | `/api/v1/evaluate-document` | Legacy single-document evaluation |

## Known limitations

See `tests/test_scenarios.py` for the executable list. Highlights: legitimate vendors can currently be penalised for old (non-expiring) document dates; a single OCR misread can trigger an automatic rejection; invoices with a buyer GSTIN are not handled; there is no authentication; personal data is stored unencrypted; processing is synchronous.

## Project layout

```
backend/app/        API routers, services (parser, extractor, rules, evidence), schemas, db models, policy.json
backend/tests/      pytest suite
frontend/src/       React (Vite) pages and components
.github/workflows/  CI
```
