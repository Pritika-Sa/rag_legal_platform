# LQ-LegalAI — Legal Intelligence Platform

A retrieval-augmented platform for analyzing legal documents: clause extraction and classification, risk scoring, document authenticity verification, contradiction detection, and multilingual (English/Tamil) support.

## Architecture

The system is mid-migration from a Streamlit monolith to a React + FastAPI stack. Both are fully functional today.

- **`api/`** + **`frontend/`** — current stack. FastAPI backend (routers for auth, chat, clauses, comparison, contradictions, documents, risk, translation) with a React + TypeScript + Vite frontend (MUI, React Query, Zustand, Plotly).
- **`app.py`** + **`views/`** — legacy Streamlit app. Deprecated as of 2026-07-25 but left fully intact and runnable pending retirement.

Core analysis logic is shared by both frontends:

- **`agents/`** — LangGraph-based agents for analysis, clause identification, contradiction detection, feature extraction, hallucination checking, impact/dependency analysis, and document comparison.
- **`risk_engine/`** — Legal Risk Severity Index (LRSI). Fuses a structured-feature signal and a semantic-embedding signal across 5 risk dimensions, combined via entropy-derived weights, and classified Low/Medium/High using Jenks natural-breaks cut points computed from the installation's own score history. No hand-assigned weights.
- **`authenticity/`** — Document Authenticity Index (DAI), 0–100, from 7 independent factors (structure, mandatory clauses, cross-field consistency, entity verification, digital verification, metadata validation, semantic consistency), fused with the same entropy-weighting approach against a reference corpus. Architecturally independent from LRSI — a document can be high-authenticity/high-risk or the reverse.
- **`services/`** — retrieval, document classification, translation (IndicTrans2), PII masking, prompt building, semantic similarity.
- **`rules/`** — JSON rule tables (clause, cross-field, dependency, document structure, escalation, impact, importance, mandatory-clause, mitigation).
- **`tamil/`** — Tamil-language contract sample and support for the translation pipeline.
- **`database/`** — SQLite-backed models, auth, and CRUD.
- **`vectorstore/`** — Chroma vector store wrapper and data directory.
- **`utils/`** — confidence scoring, hybrid search, LLM client, reranker, document classifier, theming/visualization helpers.

## Stack

- **LLM orchestration**: LangChain, LangGraph, Groq
- **Embeddings / retrieval**: sentence-transformers, BM25 hybrid search, BAAI reranker, ChromaDB
- **Database**: MongoDB (documents), SQLite (app/auth data)
- **Document processing**: pdfplumber, PyPDF2, pikepdf, pytesseract (OCR)
- **NLP**: spaCy (NER), langdetect
- **Translation**: IndicTrans2
- **Reports**: fpdf2
- **Frontend**: React 19, TypeScript, Vite, MUI, React Query, Zustand, Plotly

## Setup

1. Install Python dependencies:
   ```bash
   pip install -r requirements.txt
   pip install -r api/requirements-api.txt
   ```
2. Copy `.env.example` to `.env` and fill in the required values (Groq API key, MongoDB URI, JWT secret, etc.).
3. Install frontend dependencies:
   ```bash
   cd frontend && npm install
   ```

## Running

**Current stack (FastAPI + React):**

```bash
# terminal 1 — backend
python -m uvicorn api.main:app --port 8000

# terminal 2 — frontend
cd frontend && npm run dev
```

**Legacy Streamlit app (deprecated, still functional):**

```bash
streamlit run app.py
```

## Testing

```bash
pytest
```

Test coverage spans the authenticity engine (each factor plus fusion), the risk engine, clause extraction/classification, API auth, and session handling. See `tests/`.
