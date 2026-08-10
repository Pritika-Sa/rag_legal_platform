"""Stage-1 ingestion preprocessing: detect a newly-uploaded document's
language and, if it's Tamil, translate it to English before anything else
in the pipeline (clause identification, risk scoring, authenticity,
contradiction detection, knowledge graph, embeddings) ever sees it.

This is the single integration point for multilingual ingestion — called
once from agents/orchestrator.py::parse_document_node, immediately after
text extraction. Every later pipeline stage stays completely unmodified:
they already only ever operate on raw_sections/pages text content, which
by the time they run is always English.

Reuses two existing modules as-is, with zero changes to either:
  - utils/doc_classifier.py::detect_language() — the same document-level
    langdetect call already used to tag clause/document "language" metadata.
  - services/translation_service.py::translate_texts() — the same
    IndicTrans2 engine the "View in Tamil" presentation feature uses,
    just in the already-wired indic->en direction instead of en->indic.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Literal, Optional

from services.translation_service import TranslationError, translate_texts
from utils.doc_classifier import detect_language

TAMIL_LANGUAGE_CODE = "ta"
PIPELINE_LANGUAGE = "en"

TranslationStatus = Literal["skipped", "completed", "failed"]


@dataclass
class TranslationOutcome:
    raw_sections: list[dict[str, Any]]
    pages: list[dict[str, Any]]
    original_language: str
    processed_language: Optional[str]
    was_translated: bool
    translation_status: TranslationStatus
    original_text: Optional[str] = None
    error: Optional[str] = None


def _full_text(raw_sections: list[dict[str, Any]]) -> str:
    """Same concatenation convention clause_processing_node already uses for
    its own detect_language() call, kept identical so detection behaves the
    same regardless of which stage runs it."""
    return "\n\n".join(f"{s['section_name']}\n{s['text_content']}" for s in raw_sections)


def detect_and_translate(raw_sections: list[dict[str, Any]], pages: list[dict[str, Any]]) -> TranslationOutcome:
    """Detects language once on the full extracted text. English (or any
    non-Tamil result) passes through untouched. Tamil is translated in
    exactly one batched translate_texts() call covering every section's
    name+text and every page's raw text — one IndicTrans2 invocation per
    uploaded Tamil document, not one per clause/section."""
    original_language = detect_language(_full_text(raw_sections))

    if original_language != TAMIL_LANGUAGE_CODE:
        return TranslationOutcome(
            raw_sections=raw_sections,
            pages=pages,
            original_language=original_language,
            processed_language=original_language,
            was_translated=False,
            translation_status="skipped",
        )

    original_text = _full_text(raw_sections)

    section_texts: list[str] = []
    for s in raw_sections:
        section_texts.append(s.get("section_name", ""))
        section_texts.append(s.get("text_content", ""))
    page_texts = [p.get("raw_text", "") for p in pages]

    try:
        translated = translate_texts(
            section_texts + page_texts,
            target_language=PIPELINE_LANGUAGE,
            source_language=TAMIL_LANGUAGE_CODE,
        )
    except TranslationError as e:
        return TranslationOutcome(
            raw_sections=raw_sections,
            pages=pages,
            original_language=original_language,
            processed_language=None,
            was_translated=False,
            translation_status="failed",
            original_text=original_text,
            error=str(e),
        )

    translated_section_texts = translated[: len(section_texts)]
    translated_page_texts = translated[len(section_texts):]

    translated_raw_sections = []
    for i, s in enumerate(raw_sections):
        translated_raw_sections.append({
            **s,
            "section_name": translated_section_texts[2 * i],
            "text_content": translated_section_texts[2 * i + 1],
        })

    translated_pages = [
        {**p, "raw_text": t} for p, t in zip(pages, translated_page_texts)
    ]

    return TranslationOutcome(
        raw_sections=translated_raw_sections,
        pages=translated_pages,
        original_language=original_language,
        processed_language=PIPELINE_LANGUAGE,
        was_translated=True,
        translation_status="completed",
        original_text=original_text,
    )
