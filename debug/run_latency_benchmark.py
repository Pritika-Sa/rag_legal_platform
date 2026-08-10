"""Results-and-analysis support script: measures real wall-clock latency of
each of the six orchestrator nodes (agents/orchestrator.py) on real,
previously-uploaded documents, without touching the live corpus.

Design constraints this script respects:
  - crud.delete_document() removes the file at doc["path"] from disk (see
    database/crud.py). Never point it at a file inside uploads/ that a real,
    already-persisted document also references -- that would delete a file
    still owned by a live document. This script only ever processes copies
    made into a scratch directory first.
  - Runs under a dedicated, never-before-used user_id so
    get_document_by_hash() (per-user dedup) can never short-circuit
    processing and skip a node.
  - Read/write against the live MongoDB + ChromaDB (same connections the
    app itself uses), but every document it creates is deleted again via
    crud.delete_document() at the end of the run -- net effect on the
    database is zero.

Usage:
    python -m debug.run_latency_benchmark
"""
import os
import shutil
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

BENCH_USER_ID = 900001  # dedicated sentinel, never used by a real account
OUT_DIR = "debug_output"

NODE_ORDER = [
    "parse_document",
    "clause_processing",
    "authenticity_check",
    "contradiction_detection",
    "graph_and_impact",
    "audit_agent",
]


def _run_timed(file_path: str, user_id: int) -> dict:
    """Re-implements agents.orchestrator.run_orchestration's control flow
    node-by-node (same functions, same state-merging contract LangGraph
    uses) so each node can be individually timed. Not a copy of pipeline
    logic -- it imports and calls the exact same node functions the live
    StateGraph invokes."""
    from agents.orchestrator import (
        parse_document_node, clause_processing_node, authenticity_check_node,
        contradiction_detection_node, graph_and_impact_node, audit_agent_node,
    )

    nodes = {
        "parse_document": parse_document_node,
        "clause_processing": clause_processing_node,
        "authenticity_check": authenticity_check_node,
        "contradiction_detection": contradiction_detection_node,
        "graph_and_impact": graph_and_impact_node,
        "audit_agent": audit_agent_node,
    }

    state = {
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

    timings = {}
    for name in NODE_ORDER:
        t0 = time.perf_counter()
        update = nodes[name](state)
        timings[name] = time.perf_counter() - t0
        state.update(update)
        if state.get("error") and name == "parse_document":
            break

    return {
        "doc_id": state.get("doc_id"),
        "doc_name": state.get("doc_name"),
        "document_type": state.get("document_type"),
        "clause_count": state.get("clause_count"),
        "error": state.get("error"),
        "timings": timings,
        "total": sum(timings.values()),
    }


def run(files: list[str], out_dir: str = OUT_DIR) -> list[dict]:
    from database import crud

    results = []
    created_doc_ids = []
    try:
        for i, path in enumerate(files):
            label = "cold" if i == 0 else "warm"
            print(f"[{label}] processing {os.path.basename(path)} ...")
            r = _run_timed(path, BENCH_USER_ID)
            r["run_label"] = label
            results.append(r)
            if r["doc_id"] and r["doc_id"] != -1:
                created_doc_ids.append(r["doc_id"])
            print(f"  doc_id={r['doc_id']} type={r['document_type']} clauses={r['clause_count']} "
                  f"total={r['total']:.2f}s")
            for name in NODE_ORDER:
                if name in r["timings"]:
                    print(f"    {name:<24} {r['timings'][name]:.3f}s")
    finally:
        print("\nCleaning up benchmark documents ...")
        for doc_id in created_doc_ids:
            try:
                crud.delete_document(doc_id)
                print(f"  deleted doc_id={doc_id}")
            except Exception as e:
                print(f"  WARNING: failed to delete doc_id={doc_id}: {e}")

    os.makedirs(out_dir, exist_ok=True)
    import json
    out_path = os.path.join(out_dir, "latency_benchmark.json")
    with open(out_path, "w", encoding="utf-8") as f:
        json.dump(results, f, indent=2, default=str)
    print(f"\nWrote {out_path}")
    return results


if __name__ == "__main__":
    scratch = sys.argv[1] if len(sys.argv) > 1 else None
    if not scratch:
        raise SystemExit("Usage: python -m debug.run_latency_benchmark <scratch_dir_with_bench_*.pdf>")
    candidates = sorted(
        os.path.join(scratch, f) for f in os.listdir(scratch)
        if f.startswith("bench_") and f.lower().endswith(".pdf")
    )
    if not candidates:
        raise SystemExit(f"No bench_*.pdf files found in {scratch}")
    run(candidates)
