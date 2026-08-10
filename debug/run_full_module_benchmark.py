"""Results-and-analysis support script for the IEEE paper: measures real
wall-clock execution time (time.perf_counter()) of the 7 modules the paper
reports on, on real sample legal documents, against the live MongoDB +
ChromaDB + Groq backends this app actually uses in production. No values
here are estimated -- every number is a measured duration from an actual
call into the corresponding production code path:

  - Document Parsing            -> agents.orchestrator.parse_document_node
  - Clause Identification       -> agents.clause_identifier_agent.identify_clauses
                                    (timed via a monkeypatch around the call
                                    clause_processing_node already makes --
                                    see _timed_clause_processing)
  - Legal Risk Assessment       -> agents.analyzer_agent.assess_clauses_batch
                                    (timed the same way)
  - Document Authenticity Ver.  -> agents.orchestrator.authenticity_check_node
  - Contradiction Detection     -> agents.orchestrator.contradiction_detection_node
  - Comparison Center           -> agents.comparison_agent.compare_documents
  - Legal Question Answering    -> agents.qa_agent.answer_legal_question

Design constraints this script respects (same as debug/run_latency_benchmark.py,
which this supersedes for paper purposes):
  - Only ever processes copies made into a scratch directory first --
    crud.delete_document() removes the file at doc["path"] from disk, and
    must never be pointed at a file a real, already-persisted document also
    references.
  - Every document this script creates in MongoDB/ChromaDB is deleted again
    before the script exits -- net effect on the live database is zero.
  - Runs under dedicated sentinel user_ids (never a real account), a fresh
    one per repeat, so get_document_by_hash()'s per-user dedup can never
    short-circuit and skip a node on a repeat run of the same file.

Methodology:
  - One full discarded warm-up pass (pipeline + one QA call + one comparison
    call) primes model loading (HuggingFace embeddings, BGE reranker),
    Mongo/Chroma connection pools, and Python import caches, so the first
    real measurement isn't penalized by one-time setup cost.
  - Each module is measured REPEATS times per document (or per document-pair
    for Comparison Center); the reported per-document value is the mean of
    those repeats, not the first execution. Raw per-repeat numbers are kept
    in the JSON output for transparency.
  - Document Parsing for the Tamil-origin sample includes an extra machine-
    translation step (see services/document_translation_service.py) that the
    English samples don't run -- it is measured and reported, but kept out
    of the English-only Document Parsing avg/min/max so that row stays
    apples-to-apples. Every other module operates on already-translated
    English text for that document, so it IS included in every other row.

Usage:
    python -m debug.run_full_module_benchmark <scratch_dir_with_bench_*.{pdf,docx}>
"""
import itertools
import json
import os
import shutil
import statistics
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BENCH_USER_BASE = 900100  # dedicated sentinel range, never used by a real account
OUT_DIR = "debug_output"
REPEATS = 3

PIPELINE_MODULES = [
    "parse_document",
    "clause_identification",
    "risk_assessment",
    "authenticity_check",
    "contradiction_detection",
]

QA_QUERY = "What are the key obligations, termination conditions, and risk factors described in this document?"


_copy_counter = itertools.count()


def _disposable_copy(master_path, runs_dir):
    """crud.delete_document() removes the file at doc["path"] from disk (see
    database/crud.py) -- so every pipeline run must own its own throwaway
    copy of the sample file, never the shared master scratch copy. Reusing
    one path across repeats means the first repeat's cleanup deletes the
    file the next repeat tries to parse."""
    os.makedirs(runs_dir, exist_ok=True)
    ext = os.path.splitext(master_path)[1]
    dest = os.path.join(runs_dir, f"run_{next(_copy_counter)}{ext}")
    shutil.copy2(master_path, dest)
    return dest


def _timed(fn, *args, **kwargs):
    t0 = time.perf_counter()
    result = fn(*args, **kwargs)
    return result, time.perf_counter() - t0


def _timed_clause_processing(state):
    """Calls the real clause_processing_node, but with identify_clauses and
    assess_clauses_batch monkeypatched (module-level, in agents.orchestrator,
    which is what the node actually calls) to record their own durations --
    without duplicating any of the node's control flow, persistence, or
    aggregation logic. Restores the originals in a finally block regardless
    of outcome."""
    import agents.orchestrator as orch

    sub_timings = {}
    real_identify_clauses = orch.identify_clauses
    real_assess_clauses_batch = orch.assess_clauses_batch

    def timed_identify_clauses(*args, **kwargs):
        r, dt = _timed(real_identify_clauses, *args, **kwargs)
        sub_timings["clause_identification"] = dt
        return r

    def timed_assess_clauses_batch(*args, **kwargs):
        r, dt = _timed(real_assess_clauses_batch, *args, **kwargs)
        sub_timings["risk_assessment"] = dt
        return r

    orch.identify_clauses = timed_identify_clauses
    orch.assess_clauses_batch = timed_assess_clauses_batch
    try:
        update = orch.clause_processing_node(state)
    finally:
        orch.identify_clauses = real_identify_clauses
        orch.assess_clauses_batch = real_assess_clauses_batch

    return update, sub_timings


def _fresh_state(file_path, user_id):
    return {
        "file_path": file_path, "user_id": user_id,
        "doc_name": "", "doc_hash": "", "doc_id": -1,
        "raw_sections": [], "original_raw_sections": None, "identified_clauses": [],
        "db_clauses": [], "contradictions": [],
        "audit_score": 0, "error": "",
        "parsing_quality_warning": None,
        "document_type": "General Contract", "language": "unknown",
        "original_language": "unknown", "processed_language": None,
        "was_translated": False, "translation_status": "skipped",
        "document_risk_score": 0, "document_risk_level": "Low", "document_risk_recommendations": "",
        "authenticity_score": 0, "authenticity_level": "Unknown", "authenticity_warnings": [],
        "clause_count": 0,
    }


def _run_timed_pipeline(file_path, user_id):
    """Runs parse_document -> clause_identification/risk_assessment ->
    authenticity_check -> contradiction_detection node-by-node (same
    functions, same state-merging contract the live LangGraph pipeline
    uses), stopping before graph/impact/audit -- those aren't among the 7
    modules the paper reports. Returns (timings, doc_id, user_id, legal
    clauses-with-risk-fields for Comparison Center use)."""
    from agents.orchestrator import (
        parse_document_node, authenticity_check_node, contradiction_detection_node,
        _is_legal_clause,
    )

    state = _fresh_state(file_path, user_id)
    timings = {}

    update, dt = _timed(parse_document_node, state)
    timings["parse_document"] = dt
    state.update(update)
    if state.get("error"):
        return timings, state.get("doc_id"), user_id, [], state

    update, sub_timings = _timed_clause_processing(state)
    timings.update(sub_timings)
    state.update(update)

    update, dt = _timed(authenticity_check_node, state)
    timings["authenticity_check"] = dt
    state.update(update)

    update, dt = _timed(contradiction_detection_node, state)
    timings["contradiction_detection"] = dt
    state.update(update)

    legal_clauses = [c for c in state["db_clauses"] if _is_legal_clause(c)]
    return timings, state.get("doc_id"), user_id, legal_clauses, state


def _mean(xs):
    return statistics.fmean(xs) if xs else 0.0


def _stats(values):
    if not values:
        return {"avg": 0.0, "min": 0.0, "max": 0.0, "n": 0}
    return {"avg": _mean(values), "min": min(values), "max": max(values), "n": len(values)}


def run(files, out_dir=OUT_DIR):
    from database import crud
    from agents.comparison_agent import compare_documents
    from agents.qa_agent import answer_legal_question

    created_doc_ids = []
    next_user_id = [BENCH_USER_BASE]
    runs_dir = os.path.join(os.path.dirname(files[0]["path"]), "_runs")

    def _next_user_id():
        next_user_id[0] += 1
        return next_user_id[0]

    try:
        # ---- Warm-up (discarded): primes embedding/reranker model loads,
        # Mongo/Chroma connection pools, import caches. ----
        print("[warmup] priming models/connections (not measured) ...")
        warm_path = _disposable_copy(files[0]["path"], runs_dir)
        _, warm_doc_id, warm_user_id, warm_clauses, warm_state = _run_timed_pipeline(
            warm_path, _next_user_id()
        )
        if warm_doc_id and warm_doc_id != -1:
            try:
                answer_legal_question(QA_QUERY, str(warm_doc_id), warm_user_id)
            except Exception as e:
                print(f"  warmup QA call failed (non-fatal): {e}")
            if warm_clauses:
                try:
                    compare_documents(warm_clauses, warm_clauses, "warmup", "warmup")
                except Exception as e:
                    print(f"  warmup comparison call failed (non-fatal): {e}")
            crud.delete_document(warm_doc_id)
        print("[warmup] done\n")

        # ---- Phase A: per-module timing, REPEATS runs per document ----
        per_doc_repeats = {}  # label -> {module: [t, t, t]}
        for f in files:
            label, path = f["label"], f["path"]
            print(f"[phase A] {label} ({os.path.basename(path)}) x{REPEATS} ...")
            repeats = {}
            for r in range(REPEATS):
                uid = _next_user_id()
                run_path = _disposable_copy(path, runs_dir)
                timings, doc_id, _, _, state = _run_timed_pipeline(run_path, uid)
                if state.get("error"):
                    print(f"  repeat {r}: ERROR: {state['error']}")
                else:
                    for k, v in timings.items():
                        repeats.setdefault(k, []).append(v)
                    print(f"  repeat {r}: " + ", ".join(f"{k}={v:.3f}s" for k, v in timings.items()))
                if doc_id and doc_id != -1:
                    created_doc_ids.append(doc_id)
                    crud.delete_document(doc_id)
                    created_doc_ids.remove(doc_id)
            per_doc_repeats[label] = repeats

        # ---- Phase B: one fresh live-indexed run per document for QA +
        # Comparison Center (kept alive until Phase C/D finish) ----
        print("\n[phase B] re-indexing one live copy per document for QA/Comparison ...")
        live_docs = []  # (label, doc_id, user_id, legal_clauses)
        for f in files:
            label, path = f["label"], f["path"]
            uid = _next_user_id()
            run_path = _disposable_copy(path, runs_dir)
            _, doc_id, _, legal_clauses, state = _run_timed_pipeline(run_path, uid)
            if state.get("error"):
                print(f"  {label}: ERROR: {state['error']}, skipping for QA/Comparison")
                if doc_id and doc_id != -1:
                    crud.delete_document(doc_id)
                continue
            created_doc_ids.append(doc_id)
            live_docs.append((label, doc_id, uid, legal_clauses))
            print(f"  {label}: doc_id={doc_id}, {len(legal_clauses)} legal clauses indexed")

        # ---- Phase C: Legal Q&A, REPEATS calls per live document ----
        print("\n[phase C] Legal Q&A x{} per document ...".format(REPEATS))
        qa_repeats = {}  # label -> [t, t, t]
        for label, doc_id, uid, _ in live_docs:
            times = []
            for r in range(REPEATS):
                _, dt = _timed(answer_legal_question, QA_QUERY, str(doc_id), uid)
                times.append(dt)
            qa_repeats[label] = times
            print(f"  {label}: " + ", ".join(f"{t:.3f}s" for t in times))

        # ---- Phase D: Comparison Center, REPEATS calls per consecutive pair ----
        print("\n[phase D] Comparison Center x{} per document pair ...".format(REPEATS))
        comparison_repeats = {}  # "labelA vs labelB" -> [t, t, t]
        for i in range(len(live_docs) - 1):
            label_a, _, _, clauses_a = live_docs[i]
            label_b, _, _, clauses_b = live_docs[i + 1]
            pair_label = f"{label_a} vs {label_b}"
            times = []
            for r in range(REPEATS):
                _, dt = _timed(compare_documents, clauses_a, clauses_b, label_a, label_b)
                times.append(dt)
            comparison_repeats[pair_label] = times
            print(f"  {pair_label}: " + ", ".join(f"{t:.3f}s" for t in times))

    finally:
        print("\nCleaning up benchmark documents ...")
        for doc_id in list(dict.fromkeys(created_doc_ids)):
            try:
                crud.delete_document(doc_id)
                print(f"  deleted doc_id={doc_id}")
            except Exception as e:
                print(f"  WARNING: failed to delete doc_id={doc_id}: {e}")

    # ---- Aggregate ----
    doc_means = {label: {k: _mean(v) for k, v in repeats.items()} for label, repeats in per_doc_repeats.items()}
    qa_means = {label: _mean(v) for label, v in qa_repeats.items()}
    comparison_means = {label: _mean(v) for label, v in comparison_repeats.items()}

    english_labels = [f["label"] for f in files if not f.get("non_english_parsing")]
    all_labels = [f["label"] for f in files]

    module_stats = {}
    for module in PIPELINE_MODULES:
        labels = english_labels if module == "parse_document" else all_labels
        values = [doc_means[label][module] for label in labels if module in doc_means.get(label, {})]
        module_stats[module] = _stats(values)

    module_stats["comparison_center"] = _stats(list(comparison_means.values()))
    module_stats["legal_qa"] = _stats(list(qa_means.values()))

    total_per_doc = {
        label: sum(doc_means[label][m] for m in PIPELINE_MODULES if m in doc_means[label])
        for label in all_labels
    }
    module_stats["total_pipeline"] = _stats(list(total_per_doc.values()))

    tamil_labels = [f["label"] for f in files if f.get("non_english_parsing")]
    tamil_parse_note = {
        label: doc_means[label].get("parse_document") for label in tamil_labels
    }

    results = {
        "repeats": REPEATS,
        "per_document_repeats": per_doc_repeats,
        "per_document_means": doc_means,
        "qa_repeats": qa_repeats,
        "qa_means": qa_means,
        "comparison_repeats": comparison_repeats,
        "comparison_means": comparison_means,
        "total_pipeline_per_doc": total_per_doc,
        "module_stats": module_stats,
        "tamil_parse_note_seconds": tamil_parse_note,
    }

    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, "full_module_benchmark.json")
    with open(out_path, "w", encoding="utf-8") as fh:
        json.dump(results, fh, indent=2, default=str)
    print(f"\nWrote {out_path}")

    print("\n=== Module summary (seconds) ===")
    for module, s in module_stats.items():
        print(f"  {module:<24} avg={s['avg']:.3f}  min={s['min']:.3f}  max={s['max']:.3f}  n={s['n']}")

    return results


if __name__ == "__main__":
    scratch = sys.argv[1] if len(sys.argv) > 1 else None
    if not scratch:
        raise SystemExit("Usage: python -m debug.run_full_module_benchmark <scratch_dir_with_bench_*.{pdf,docx}>")

    candidates = sorted(
        f for f in os.listdir(scratch)
        if f.startswith("bench_") and f.lower().endswith((".pdf", ".docx"))
    )
    if not candidates:
        raise SystemExit(f"No bench_*.pdf/.docx files found in {scratch}")

    files = [
        {
            "label": os.path.splitext(name)[0],
            "path": os.path.join(scratch, name),
            "non_english_parsing": "tamil" in name.lower(),
        }
        for name in candidates
    ]
    run(files)
