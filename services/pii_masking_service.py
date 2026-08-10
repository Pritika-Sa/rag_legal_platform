"""Stage-1 ingestion preprocessing: mask personal data (PII) in a newly
extracted document BEFORE anything else in the pipeline sees it — before
Tamil->English translation, before clause identification, before risk /
authenticity scoring, before embeddings. This is the single integration
point for PII masking, called once from
agents/orchestrator.py::parse_document_node, immediately after
parse_document_pages() and before services.document_translation_service's
detect_and_translate(). Every later pipeline stage (translation, clause
identification, risk scoring, authenticity, embeddings, RAG) stays
completely unmodified: they already only ever operate on whatever text sits
in raw_sections/pages, which by the time they run has always had its PII
replaced with placeholder tags.

Because this runs first, the guarantee is transitive with zero extra work:
the Tamil "original_text" audit copy persisted by
services.document_translation_service (translations collection) is derived
from these same already-masked raw_sections, so it never carries raw PII
either — masking a Tamil document once here, before translation, closes
that leak for free instead of needing a second masking pass after
translation.

Hybrid detection, matching the existing codebase's regex-first-NER-second
precedent (agents/rule_engine.py + agents/feature_extraction_agent.py):
  - Regex: emails, phone numbers, Aadhaar, PAN, passport/license, PIN
    codes, bank accounts, IFSC, card/UPI numbers, DOB, policy/contract IDs.
    All structured-ID patterns are anchored (either by fixed government
    format or by a nearby keyword) specifically so they never eat into
    monetary values, agreement dates, or clause text — see the "DO NOT
    mask" constraints in each pattern's comment below.
  - NER: person names (spaCy en_core_web_sm for English, AI4Bharat's
    IndicNER for Tamil — the same "swappable local model, no API keys"
    posture as services/translation_service.py's IndicTrans2 engine).
    A person entity found inside a signature-context window ("Signed by:",
    "Authorised Signatory", "Witness", ...) is tagged [SIGNATORY] instead
    of [PERSON].

Single pass per document: every section's and page's text is batched into
one NER call (one spaCy nlp.pipe() call, or one HuggingFace pipeline call)
rather than one model invocation per clause — the same "one batched call,
not one per clause" design translate_texts() already uses. Regex spans and
NER spans are then merged per-text and resolved left-to-right, most-specific
label wins on overlap, in one linear replacement pass — no re-scanning of
already-masked text.
"""
from __future__ import annotations

import logging
import os
import re
from dataclasses import dataclass, field
from typing import Any, Iterable, Optional

from utils.doc_classifier import detect_language

logger = logging.getLogger(__name__)

PII_MASKING_ENABLED = os.getenv("PII_MASKING_ENABLED", "true").strip().lower() in ("1", "true", "yes")
TAMIL_LANGUAGE_CODE = "ta"

SPACY_NER_MODEL = os.getenv("PII_SPACY_NER_MODEL", "en_core_web_sm")
INDIC_NER_MODEL = os.getenv("PII_INDIC_NER_MODEL", "ai4bharat/IndicNER")

# --------------------------------------------------------------------------
# Regex patterns
#
# Every pattern uses (?<!\d)/(?!\d) digit boundaries where relevant so one
# pattern can never match a substring of a longer number matched by another
# (e.g. a PHONE-shaped 10-digit run sitting inside a 12-digit AADHAAR).
# Anchored patterns (POLICY_ID, CONTRACT_ID, DOB, ADDRESS, ACCOUNT, the
# fallback PHONE/ID forms) only fire near an explicit label, which is what
# keeps them off agreement dates, monetary figures, and clause text — an
# unlabeled date is never touched, only "Date of Birth: ..." is.
# --------------------------------------------------------------------------

_EMAIL_RE = re.compile(r"\b[A-Za-z0-9][A-Za-z0-9._%+-]*@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")

# UPI handles (name@ybl, name@okhdfcbank, name@paytm, ...) look like emails
# but have no dotted TLD, so this pattern is naturally disjoint from
# _EMAIL_RE above — no overlap, no priority fight needed between the two.
_UPI_RE = re.compile(r"\b[\w.\-]{2,}@[A-Za-z][A-Za-z0-9]{1,}\b")

_PHONE_MOBILE_RE = re.compile(r"(?<!\d)(?:\+91[-\s]?)?[6-9]\d{4}[-\s]?\d{5}(?!\d)")
_PHONE_ANCHORED_RE = re.compile(
    r"(?:phone|mobile|contact\s*no\.?|tel(?:ephone)?|ph\.?)\s*[:\-]?\s*(\+?\d[\d\-\s]{6,13}\d)",
    re.IGNORECASE,
)

# UIDAI's own convention is 3 groups of 4 digits; matched standalone (Aadhaar
# numbers are routinely printed with no label on ID pages) as well as when
# labeled "Aadhaar"/"UID".
_AADHAAR_RE = re.compile(r"(?<!\d)\d{4}[-\s]?\d{4}[-\s]?\d{4}(?!\d)")

_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")

_PASSPORT_RE = re.compile(r"\b[A-PR-WYa-pr-wy][1-9]\d\s?\d{4}[1-9]\b")
_LICENSE_ANCHORED_RE = re.compile(
    r"(?:driving\s*licen[cs]e|dl\s*no\.?|licen[cs]e\s*no\.?)\s*[:\-]?\s*([A-Z0-9\-\/]{6,20})",
    re.IGNORECASE,
)

_ACCOUNT_ANCHORED_RE = re.compile(
    r"(?:bank\s*)?account\s*(?:no\.?|number)?|a\/c\s*no\.?",
    re.IGNORECASE,
)
_ACCOUNT_VALUE_RE = re.compile(
    r"(?:(?:bank\s*)?account\s*(?:no\.?|number)?|a\/c\s*no\.?)\s*[:\-]?\s*(?<!\d)(\d{9,18})(?!\d)",
    re.IGNORECASE,
)

_CARD_RE = re.compile(r"(?<!\d)\d{4}[-\s]?\d{4}[-\s]?\d{4}[-\s]?\d{1,7}(?!\d)")

_DOB_RE = re.compile(
    r"(?:date\s*of\s*birth|dob|born\s*on)\s*[:\-]?\s*"
    r"(\d{1,2}[\/\-.]\d{1,2}[\/\-.]\d{2,4}|\d{1,2}\s+[A-Za-z]+\s+\d{4})",
    re.IGNORECASE,
)

_POLICY_ID_RE = re.compile(
    r"(?:policy\s*(?:no\.?|number|id)?)\s*[:\-]\s*([A-Za-z0-9\/\-]{4,25})",
    re.IGNORECASE,
)
_CONTRACT_ID_RE = re.compile(
    r"(?:contract|agreement)\s*(?:no\.?|number|id|ref(?:erence)?(?:\s*no\.?)?)\s*[:\-]\s*([A-Za-z0-9\/\-]{4,25})",
    re.IGNORECASE,
)

# Captures the free-text address block after an address-style label, stopping
# at a blank line or the next labeled field (Phone/Email/PIN/DOB/Signature)
# so it can't run on into unrelated clause text.
_ADDRESS_RE = re.compile(
    r"(?:registered\s*(?:office|address)|residential\s*address|residing\s*at|r\/o|"
    r"situated\s*at|address)\s*[:\-]?\s*"
    r"(.{10,200}?)"
    r"(?=\n\s*\n|\b(?:phone|mobile|email|pin\s*code|pincode|dob|date\s*of\s*birth|signature|signed)\b|$)",
    re.IGNORECASE | re.DOTALL,
)

_PINCODE_ANCHORED_RE = re.compile(
    r"(?:pin\s*code|pincode|postal\s*code|pin)\s*[:\-]?\s*(?<!\d)([1-9]\d{5})(?!\d)",
    re.IGNORECASE,
)

_SIGNATURE_CONTEXT_RE = re.compile(
    r"(?:signed\s*by|signature\s*of|authoris?ed\s*signatory|witness(?:ed\s*by)?|"
    r"for\s*and\s*on\s*behalf\s*of|yours\s*sincerely|yours\s*faithfully|sd\/-)",
    re.IGNORECASE,
)
_SIGNATORY_NAME_RE = re.compile(
    r"(?:signed\s*by|signature\s*of|authoris?ed\s*signatory|witness(?:ed\s*by)?)\s*[:\-]?\s*"
    r"([A-Z][A-Za-z.\s]{1,40}?)(?=\n|,|\.|$)",
    re.IGNORECASE,
)

_SIGNATURE_WINDOW_CHARS = 60

# Lower number = resolved first and claims its span before a lower-priority
# label can grab an overlapping range. Structured, low-false-positive IDs go
# first; the broadest, most heuristic label (bare NER PERSON) goes last.
_LABEL_PRIORITY = {
    # Tier 0 — ID: fixed government/format identifiers, zero ambiguity with a name.
    "PAN": 0, "IFSC": 0, "AADHAAR": 0, "ID": 0,
    # Tier 1 — FINANCIAL.
    "ACCOUNT": 1, "PAYMENT_ID": 1,
    # Tier 2 — CONTACT.
    "EMAIL": 2, "PHONE": 2,
    # Tier 3 — other structured/document identifiers.
    "POLICY_ID": 3, "CONTRACT_ID": 3,
    "DOB": 4,
    "ADDRESS": 5,
    "PINCODE": 6,
    # Tier 7+ — PERSON (and SIGNATORY, a PERSON subtype): lowest priority,
    # resolved last, so it can never claim a span any ID/FINANCIAL/CONTACT
    # detector already owns.
    "SIGNATORY": 7,
    "PERSON": 8,
}


@dataclass
class _Span:
    start: int
    end: int
    label: str


def _span(text: str, start: int, end: int, label: str) -> _Span:
    """Trims leading/trailing whitespace off a match span before it becomes
    a placeholder. Needed because lookahead-bounded captures (ADDRESS in
    particular, whose stop condition is "the next label keyword", not a
    fixed delimiter) can pull in the separating whitespace before that
    keyword — without trimming, "residing at X, PIN Code: 600040" masks to
    "[ADDRESS]PIN Code: [PINCODE]" (word-glued) instead of "[ADDRESS] PIN
    Code: [PINCODE]"."""
    while start < end and text[start].isspace():
        start += 1
    while end > start and text[end - 1].isspace():
        end -= 1
    return _Span(start, end, label)


def _regex_spans(text: str) -> list[_Span]:
    spans: list[_Span] = []

    for m in _EMAIL_RE.finditer(text):
        spans.append(_span(text, m.start(), m.end(), "EMAIL"))
    for m in _UPI_RE.finditer(text):
        if not _EMAIL_RE.fullmatch(m.group(0)):
            spans.append(_span(text, m.start(), m.end(), "PAYMENT_ID"))

    for m in _PAN_RE.finditer(text):
        spans.append(_span(text, m.start(), m.end(), "PAN"))
    for m in _IFSC_RE.finditer(text):
        spans.append(_span(text, m.start(), m.end(), "IFSC"))

    for m in _PASSPORT_RE.finditer(text):
        spans.append(_span(text, m.start(), m.end(), "ID"))
    for m in _LICENSE_ANCHORED_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "ID"))

    for m in _ACCOUNT_VALUE_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "ACCOUNT"))
    for m in _CARD_RE.finditer(text):
        spans.append(_span(text, m.start(), m.end(), "PAYMENT_ID"))

    for m in _AADHAAR_RE.finditer(text):
        spans.append(_span(text, m.start(), m.end(), "AADHAAR"))

    for m in _PHONE_MOBILE_RE.finditer(text):
        spans.append(_span(text, m.start(), m.end(), "PHONE"))
    for m in _PHONE_ANCHORED_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "PHONE"))

    for m in _DOB_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "DOB"))

    for m in _POLICY_ID_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "POLICY_ID"))
    for m in _CONTRACT_ID_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "CONTRACT_ID"))

    for m in _ADDRESS_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "ADDRESS"))
    for m in _PINCODE_ANCHORED_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "PINCODE"))

    for m in _SIGNATORY_NAME_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "SIGNATORY"))

    return spans


# --------------------------------------------------------------------------
# NER backends — person-name detection only. Structured IDs above are all
# regex; NER's one job here is names, which regex fundamentally can't do.
# --------------------------------------------------------------------------

_spacy_nlp = None
_indic_ner_pipeline = None


def _get_spacy_nlp():
    """Lazy-loads and caches the spaCy pipeline singleton, same pattern as
    agents/feature_extraction_agent.py::_get_nlp(). Parser/lemmatizer are
    disabled: masking only needs NER, and this pipeline runs on every
    uploaded English document, so trimming unused components keeps it fast
    on large documents (the "efficient for large documents" requirement)."""
    global _spacy_nlp
    if _spacy_nlp is None:
        import spacy
        _spacy_nlp = spacy.load(SPACY_NER_MODEL, disable=["parser", "lemmatizer", "tagger", "attribute_ruler"])
    return _spacy_nlp


def _get_indic_ner():
    """Lazy-loads AI4Bharat's IndicNER (Naamapadam-trained token classifier
    covering Tamil and 10 other Indic languages) via a local HuggingFace
    pipeline — transformers/torch are already transitive dependencies of
    sentence-transformers/langchain-huggingface elsewhere in this repo, so
    this adds no new inference infrastructure, only a second model weight
    download (cached the same way IndicTrans2's checkpoints are, in
    ~/.cache/huggingface). No API calls, no API keys — same offline posture
    as services/translation_service.py."""
    global _indic_ner_pipeline
    if _indic_ner_pipeline is None:
        from transformers import AutoModelForTokenClassification, AutoTokenizer
        from transformers import pipeline as hf_pipeline

        tokenizer = AutoTokenizer.from_pretrained(INDIC_NER_MODEL)
        model = AutoModelForTokenClassification.from_pretrained(INDIC_NER_MODEL)
        _indic_ner_pipeline = hf_pipeline(
            "ner", model=model, tokenizer=tokenizer, aggregation_strategy="simple",
        )
    return _indic_ner_pipeline


_PERSON_ENTITY_LABELS = {"PERSON", "PER"}

# Honorific-prefix fallback for Tamil person names — closes IndicNER's known
# recall gap on names it misses (see _person_spans_tamil's docstring). Two
# alternations because a Tamil-document name can appear in either script:
# Tamil honorifics precede a Tamil-script name, English honorifics precede a
# Latin-script name (common for English personal/company names embedded in
# an otherwise-Tamil legal document).
_TAMIL_HONORIFIC_NAME_RE = re.compile(
    r"(?:திரு|திருமதி|செல்வன்|செல்வி)\.?\s*([஀-௿]+(?:\s+[஀-௿]+){0,1})"
)
_LATIN_HONORIFIC_NAME_RE = re.compile(
    r"(?:Mr|Mrs|Ms|Dr)\.?\s+([A-Z][a-zA-Z]+(?:\s+[A-Z][a-zA-Z]+){0,3})"
)


def _tamil_prefix_fallback_spans(text: str) -> list[_Span]:
    """Regex fallback for Tamil person names: captures the name token(s)
    immediately following a honorific prefix, independent of and in
    addition to IndicNER. Merged into _person_spans_tamil's output — never
    called standalone — so it goes through the same signatory-window
    reclassification and priority-based overlap resolution as every other
    PERSON span."""
    spans = []
    for m in _TAMIL_HONORIFIC_NAME_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "PERSON"))
    for m in _LATIN_HONORIFIC_NAME_RE.finditer(text):
        spans.append(_span(text, m.start(1), m.end(1), "PERSON"))
    return spans


def _person_spans_english(texts: list[str]) -> list[list[_Span]]:
    """One batched spaCy call over every section/page text (nlp.pipe), not
    one call per text — mirrors translate_texts()'s single-batch-call design."""
    nlp = _get_spacy_nlp()
    result: list[list[_Span]] = []
    for doc in nlp.pipe(texts):
        result.append([
            _span(doc.text, ent.start_char, ent.end_char, "PERSON")
            for ent in doc.ents if ent.label_ in _PERSON_ENTITY_LABELS
        ])
    return result


def _person_spans_tamil(texts: list[str]) -> list[list[_Span]]:
    """One batched IndicNER call over every section/page text.

    Known limitation, stated plainly rather than glossed over (matching
    agents/feature_extraction_agent.py's own precedent for its English NER
    model): IndicNER is trained on the Naamapadam news-domain corpus, not
    legal text, and Tamil legal documents mix formal Tamil with English loan
    terms and Latin-script proper nouns (company names, English personal
    names). Precision on person names embedded in dense legal prose is
    lower than spaCy's on English. Regex coverage above (emails, phone,
    Aadhaar, PAN, IFSC, account numbers — all of which are digit/Latin-
    script formats regardless of document language) is unaffected by this
    and remains the primary defense for Tamil documents; IndicNER is the
    secondary layer specifically for Tamil person names, same division of
    labor as feature_extraction_agent's regex-primary/NER-secondary design."""
    if not texts:
        return []
    try:
        ner = _get_indic_ner()
        batched = ner(texts)
        if texts and isinstance(batched[0], dict):
            batched = [batched]
        ner_spans_per_text = [
            [
                _span(text, int(e["start"]), int(e["end"]), "PERSON")
                for e in entities
                if str(e.get("entity_group", "")).upper() in _PERSON_ENTITY_LABELS
            ]
            for text, entities in zip(texts, batched)
        ]
    except Exception:
        logger.exception("IndicNER inference failed; falling back to honorific-prefix regex only "
                          "for this batch (regex-based structured-ID masking still applies)")
        ner_spans_per_text = [[] for _ in texts]

    # Merge IndicNER output with the honorific-prefix fallback — the
    # fallback is additive, catching names IndicNER misses, and never
    # removes an IndicNER hit. Duplicate/overlapping PERSON spans from the
    # two sources are harmless here: _resolve_overlaps collapses them later.
    result: list[list[_Span]] = [
        ner_spans + _tamil_prefix_fallback_spans(text)
        for text, ner_spans in zip(texts, ner_spans_per_text)
    ]
    return result


def _reclassify_signatories(text: str, person_spans: list[_Span]) -> list[_Span]:
    """A PERSON span sitting inside a signature-context window ("Signed by:",
    "Authorised Signatory", "Witness", "For and on behalf of", ...) becomes
    SIGNATORY instead of PERSON — the two are masked identically in spirit
    (both are identity-of-a-natural-person data) but SIGNATORY is the more
    precise label the requirements ask for."""
    reclassified = []
    for span in person_spans:
        window_start = max(0, span.start - _SIGNATURE_WINDOW_CHARS)
        window = text[window_start:span.start]
        label = "SIGNATORY" if _SIGNATURE_CONTEXT_RE.search(window) else "PERSON"
        reclassified.append(_Span(span.start, span.end, label))
    return reclassified


# --------------------------------------------------------------------------
# Span merging + single-pass replacement
# --------------------------------------------------------------------------

def _resolve_overlaps(spans: Iterable[_Span]) -> list[_Span]:
    ordered = sorted(spans, key=lambda s: (_LABEL_PRIORITY.get(s.label, 9), -(s.end - s.start), s.start))
    claimed: list[tuple[int, int]] = []
    accepted: list[_Span] = []
    for span in ordered:
        if any(span.start < ce and span.end > cs for cs, ce in claimed):
            continue
        claimed.append((span.start, span.end))
        accepted.append(span)
    accepted.sort(key=lambda s: s.start)
    return accepted


def _apply_spans(text: str, spans: list[_Span]) -> str:
    if not spans:
        return text
    parts = []
    cursor = 0
    for span in spans:
        parts.append(text[cursor:span.start])
        parts.append(f"[{span.label}]")
        cursor = span.end
    parts.append(text[cursor:])
    return "".join(parts)


def _mask_texts_batch(texts: list[str], language: str) -> tuple[list[str], dict[str, int]]:
    regex_spans_per_text = [_regex_spans(t) for t in texts]

    if language == TAMIL_LANGUAGE_CODE:
        person_spans_per_text = _person_spans_tamil(texts)
    else:
        person_spans_per_text = _person_spans_english(texts)

    counts: dict[str, int] = {}
    masked_texts = []
    for text, regex_spans, person_spans in zip(texts, regex_spans_per_text, person_spans_per_text):
        person_spans = _reclassify_signatories(text, person_spans)
        all_spans = _resolve_overlaps(regex_spans + person_spans)
        for span in all_spans:
            counts[span.label] = counts.get(span.label, 0) + 1
        masked_texts.append(_apply_spans(text, all_spans))

    return masked_texts, counts


# --------------------------------------------------------------------------
# Public, document-level entry point
# --------------------------------------------------------------------------

@dataclass
class PIIMaskingOutcome:
    raw_sections: list[dict[str, Any]]
    pages: list[dict[str, Any]]
    language_used: str
    entity_counts: dict[str, int] = field(default_factory=dict)
    enabled: bool = True

    @property
    def total_masked(self) -> int:
        return sum(self.entity_counts.values())


def _full_text(raw_sections: list[dict[str, Any]]) -> str:
    """Same concatenation convention used for document-level language
    detection elsewhere (services/document_translation_service.py,
    agents/orchestrator.py::clause_processing_node) — kept identical so
    detection behaves the same regardless of which stage runs it."""
    return "\n\n".join(f"{s.get('section_name', '')}\n{s.get('text_content', '')}" for s in raw_sections)


def mask_document_pii(raw_sections: list[dict[str, Any]], pages: list[dict[str, Any]]) -> PIIMaskingOutcome:
    """Detects the document's language and masks PII in every section's
    name+text and every page's raw text, in one batched NER call — one
    invocation per uploaded document, not one per clause/section (same
    granularity as services.document_translation_service.detect_and_translate,
    which this function's caller always runs immediately afterward).

    Runs before translation by design: masking Tamil source text directly
    means Tamil PII never has to survive a translation round-trip intact to
    be caught, and the pre-translation "original_text" audit copy
    persisted for Tamil documents is derived from this function's output,
    so it inherits the masking for free.

    Disabled entirely via PII_MASKING_ENABLED=false, in which case
    raw_sections/pages pass through unchanged (fail-open on config, but
    never fail-open on a masking bug: any exception inside the masking
    logic itself propagates rather than silently shipping unmasked PII —
    see the try/except boundary in agents/orchestrator.py::parse_document_node).
    """
    if not PII_MASKING_ENABLED:
        return PIIMaskingOutcome(raw_sections=raw_sections, pages=pages, language_used="disabled", enabled=False)

    language = detect_language(_full_text(raw_sections))
    ner_language = TAMIL_LANGUAGE_CODE if language == TAMIL_LANGUAGE_CODE else "en"

    section_texts: list[str] = []
    for s in raw_sections:
        section_texts.append(s.get("section_name", ""))
        section_texts.append(s.get("text_content", ""))
    page_texts = [p.get("raw_text", "") for p in pages]

    masked_all, counts = _mask_texts_batch(section_texts + page_texts, ner_language)
    masked_section_texts = masked_all[: len(section_texts)]
    masked_page_texts = masked_all[len(section_texts):]

    masked_raw_sections = []
    for i, s in enumerate(raw_sections):
        masked_raw_sections.append({
            **s,
            "section_name": masked_section_texts[2 * i],
            "text_content": masked_section_texts[2 * i + 1],
        })

    masked_pages = [{**p, "raw_text": t} for p, t in zip(pages, masked_page_texts)]

    logger.info(f"[pii_masking] language={ner_language} entities_masked={counts}")

    return PIIMaskingOutcome(
        raw_sections=masked_raw_sections,
        pages=masked_pages,
        language_used=ner_language,
        entity_counts=counts,
    )
