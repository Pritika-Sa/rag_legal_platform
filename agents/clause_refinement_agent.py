import logging
from typing import Any, Dict, List
from pydantic import BaseModel, Field
from utils.llm_client import invoke_llm_structured, get_prompt_budget_chars

logger = logging.getLogger(__name__)

# Deliberately narrower than the general "extract clauses from a noisy
# document" brief this was adapted from: clause_identifier_agent.py /
# rule_engine.py already do boundary detection, classification, and
# similarity-based dedup (DEDUP_SIMILARITY_THRESHOLD + numeric-fingerprint
# guard) against a calibrated corpus. This agent does NOT re-derive
# boundaries or merge clauses across each other -- it only cleans the text
# of each already-identified clause in place (OCR word-splits, spacing,
# in-clause duplicate lines) and improves its title, one-to-one. Re-doing
# dedup/merging here would silently fight the rule engine's own tuned logic.
SYSTEM_PROMPT = """You are a text-cleaning assistant for legal/insurance clause text that an upstream rule engine has already segmented and classified.

You will receive a batch of clauses, each with a clause_id, a title, and content. For EACH clause, clean it up:
- Merge words broken across lines by OCR (e.g. "insur- ance" -> "insurance")
- Normalize spacing and line breaks
- Remove exact duplicate lines/sentences repeated within the SAME clause's content
- ALWAYS retain structured fields: key-value pairs, financial amounts, IDs, policy numbers, dates -- never discard or alter them, even if the content is very short
- Write a short descriptive title (max 8-10 words) that summarizes the clause -- not a copied sentence from the content

STRICT RULES:
- Return exactly one output clause per input clause_id. Never merge two input clauses into one, never split one input clause into several, never add or drop clauses.
- Do not invent, remove, or reword the legal substance -- only clean formatting/noise and retitle.
- Do not alter any number, date, name, or ID that appears in the content.
- If a clause is already clean, return it (or its content) essentially unchanged.
"""


class RefinedClause(BaseModel):
    clause_id: str = Field(description="Echoes the input clause_id this refinement corresponds to.")
    title: str = Field(description="Short descriptive title, max 8-10 words.")
    content: str = Field(description="Cleaned clause text with structured fields preserved.")


class ClauseRefinementBatch(BaseModel):
    clauses: List[RefinedClause] = Field(default_factory=list)


def _format_batch(batch: List[Dict[str, Any]]) -> str:
    parts = []
    for c in batch:
        parts.append(
            f"clause_id: {c['_refine_id']}\n"
            f"title: {c.get('section_name', '')}\n"
            f"content: {c.get('text_content', '')}"
        )
    return "\n\n---\n\n".join(parts)


def _group_into_batches(identified: List[Dict[str, Any]]) -> List[List[Dict[str, Any]]]:
    """Groups clauses into LLM-call batches. Primary grouping is by page_num
    (the document's own pre-chunked sections, per parse_document_node/
    raw_sections) so a single call never spans more of the document than one
    page already did; a page with unusually many/long clauses is further
    split so the batch stays within the model's token budget."""
    budget_chars = get_prompt_budget_chars(SYSTEM_PROMPT)

    pages: Dict[Any, List[Dict[str, Any]]] = {}
    page_order: List[Any] = []
    for c in identified:
        key = c.get("page_num")
        if key not in pages:
            pages[key] = []
            page_order.append(key)
        pages[key].append(c)

    batches: List[List[Dict[str, Any]]] = []
    for key in page_order:
        current: List[Dict[str, Any]] = []
        current_len = 0
        for c in pages[key]:
            entry_len = len(c.get("section_name", "")) + len(c.get("text_content", "")) + 50
            if current and current_len + entry_len > budget_chars:
                batches.append(current)
                current, current_len = [], 0
            current.append(c)
            current_len += entry_len
        if current:
            batches.append(current)
    return batches


def refine_clauses(identified: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
    """Stage 2 (LLM, chunk-bounded): cleans OCR/formatting noise out of the
    rule engine's already-identified clauses and improves their titles, in
    place. Never sees more than one page's worth of clause text per call
    (see _group_into_batches), consistent with the platform's rule that the
    LLM never receives full/raw document text. Does not change boundaries,
    classification, page numbers, or any other field -- only section_name
    and text_content. Best-effort: a batch that fails to parse leaves its
    clauses exactly as the rule engine produced them, since this is polish
    on top of identify_clauses(), never a blocker for the rest of the
    pipeline."""
    if not identified:
        return identified

    for idx, c in enumerate(identified):
        c["_refine_id"] = f"CL_{idx}"

    for batch in _group_into_batches(identified):
        by_id = {c["_refine_id"]: c for c in batch}
        try:
            result = invoke_llm_structured(
                SYSTEM_PROMPT,
                _format_batch(batch),
                ClauseRefinementBatch,
            )
            for rc in result.clauses:
                target = by_id.get(rc.clause_id)
                if target is None:
                    continue
                if rc.title.strip():
                    target["section_name"] = rc.title.strip()
                if rc.content.strip():
                    target["text_content"] = rc.content.strip()
        except Exception as e:
            logger.warning(
                f"Clause refinement failed for a batch of {len(batch)} clause(s); "
                f"keeping rule-engine output unchanged: {e}"
            )

    for c in identified:
        c.pop("_refine_id", None)
    return identified
