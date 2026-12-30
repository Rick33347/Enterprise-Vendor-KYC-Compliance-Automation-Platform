import re
from datetime import datetime
from typing import Optional

from rapidfuzz import fuzz

from app.schemas.extraction import (
    DocumentExtraction,
    FieldEvidence,
    resolve_organization_name,
    resolve_primary_tax_id,
)
from app.services.document_parser import PageArtifact, ParsedDocument, TextSpan

_DOC_TYPE_HINTS: dict[str, tuple[str, ...]] = {
    "gst": (
        "goodsandservicestax",
        "gstregistration",
        "gstcertificate",
        "gstin",
    ),
    "pan": (
        "permanentaccountnumber",
        "incometaxdepartment",
        "pancard",
    ),
    "incorporation": (
        "certificateofincorporation",
        "incorporationcertificate",
        "corporateidentitynumber",
        "cin",
    ),
    "udyam": ("udyamregistration", "udyam"),
    "msme": ("msme", "microsmallandmedium"),
    "partnership": ("partnershipdeed", "llpagreement"),
    "bank statement": ("bankstatement", "statementofaccount", "accountstatement"),
    "shop and establishment": ("shopandestablishment", "shopsandestablishments"),
    "trade license": ("tradelicense", "municipallicense"),
    "cancelled cheque": ("ifsc", "micr", "cheque", "pay"),
    "invoice": ("taxinvoice", "invoice"),
    "contract": ("agreement", "contract"),
}

_DATE_INPUT_FORMATS = (
    "%Y-%m-%d",
    "%d-%m-%Y",
    "%d/%m/%Y",
    "%d.%m.%Y",
    "%d %b %Y",
    "%d %B %Y",
    "%d-%b-%Y",
    "%d-%B-%Y",
    "%b %d, %Y",
    "%B %d, %Y",
    "%m/%d/%Y",
)


def _normalize_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).strip()


def _compact_text(text: str) -> str:
    return re.sub(r"[^a-z0-9]+", "", (text or "").lower())


def _to_evidence(
    span: TextSpan,
    page_map: dict[int, PageArtifact],
    match_score: float,
) -> FieldEvidence:
    page = page_map[span.page]
    return FieldEvidence(
        page=span.page,
        bbox=list(span.bbox),
        image_width=page.width,
        image_height=page.height,
        matched_text=span.text,
        match_score=round(float(match_score), 2),
        ocr_confidence=span.confidence,
        source=span.source,
    )


def _ground_by_query(
    query: str,
    spans: list[TextSpan],
    page_map: dict[int, PageArtifact],
    min_score: float = 75.0,
) -> Optional[FieldEvidence]:
    q_norm = _normalize_text(query)
    q_compact = _compact_text(query)
    if not q_compact or not spans:
        return None

    exact_matches: list[tuple[int, float, TextSpan]] = []
    best_fuzzy: Optional[tuple[float, int, float, TextSpan]] = None

    for span in spans:
        s_norm = _normalize_text(span.text)
        s_compact = _compact_text(span.text)
        if not s_compact:
            continue

        if q_compact in s_compact:
            exact_matches.append((len(s_compact), -span.confidence, span))
            continue

        if len(q_compact) < 4:
            continue

        compact_partial = float(fuzz.partial_ratio(q_compact, s_compact))
        token_score = float(fuzz.token_set_ratio(q_norm, s_norm))
        score = max(compact_partial, token_score)

        if score >= min_score:
            candidate = (score, -len(s_compact), span.confidence, span)
            if best_fuzzy is None or candidate[:3] > best_fuzzy[:3]:
                best_fuzzy = candidate

    if exact_matches:
        exact_matches.sort(key=lambda item: (item[0], item[1]))
        return _to_evidence(exact_matches[0][2], page_map, 100.0)

    if best_fuzzy is not None:
        return _to_evidence(best_fuzzy[3], page_map, best_fuzzy[0])

    return None


def _date_compact_variants(date_str: str) -> list[str]:
    cleaned = " ".join((date_str or "").strip().split())
    if not cleaned:
        return []

    variants: list[str] = [_compact_text(cleaned)]
    parsed_dt = None
    for fmt in _DATE_INPUT_FORMATS:
        try:
            parsed_dt = datetime.strptime(cleaned, fmt)
            break
        except ValueError:
            continue

    if parsed_dt is not None:
        d, m, y = parsed_dt.day, parsed_dt.month, parsed_dt.year
        variants.extend(
            [
                parsed_dt.strftime("%d%m%Y"),
                parsed_dt.strftime("%Y%m%d"),
                f"{d}{m}{y}",
                parsed_dt.strftime("%d%b%Y").lower(),
                parsed_dt.strftime("%d%B%Y").lower(),
                parsed_dt.strftime("%b%d%Y").lower(),
                parsed_dt.strftime("%B%d%Y").lower(),
            ]
        )

    seen: set[str] = set()
    unique: list[str] = []
    for v in variants:
        if v and v not in seen:
            seen.add(v)
            unique.append(v)
    return unique


def ground_date(
    date_str: str,
    spans: list[TextSpan],
    page_map: dict[int, PageArtifact],
) -> Optional[FieldEvidence]:
    variants = _date_compact_variants(date_str)
    if not variants:
        return None

    matches: list[tuple[int, float, TextSpan]] = []
    for span in spans:
        s_compact = _compact_text(span.text)
        if any(v in s_compact for v in variants):
            matches.append((len(s_compact), -span.confidence, span))

    if matches:
        matches.sort(key=lambda item: (item[0], item[1]))
        return _to_evidence(matches[0][2], page_map, 100.0)

    return _ground_by_query(date_str, spans, page_map, min_score=85.0)


def ground_document_type(
    doc_type: str,
    spans: list[TextSpan],
    page_map: dict[int, PageArtifact],
) -> Optional[FieldEvidence]:
    key_norm = _normalize_text(doc_type)
    hints: tuple[str, ...] = ()
    for hint_key, hint_values in _DOC_TYPE_HINTS.items():
        if hint_key in key_norm:
            hints = hint_values
            break

    if hints:
        best_span: Optional[tuple[int, int, float, TextSpan]] = None
        for span in spans:
            s_compact = _compact_text(span.text)
            matched_idx = next(
                (i for i, h in enumerate(hints) if h in s_compact),
                None,
            )
            if matched_idx is not None:
                candidate = (matched_idx, span.page, -span.confidence, span)
                if best_span is None or candidate[:3] < best_span[:3]:
                    best_span = candidate
        if best_span is not None:
            return _to_evidence(best_span[3], page_map, 100.0)

    return _ground_by_query(doc_type, spans, page_map, min_score=80.0)


def build_field_evidence(
    extracted: DocumentExtraction,
    parsed_doc: ParsedDocument,
) -> dict:
    """
    Ground each extracted field onto its best-matching OCR/PDF text span.
    Returns a JSON-serializable dict stored under extracted_json['_evidence'].
    """
    page_map = {p.page_num: p for p in parsed_doc.pages}
    spans = parsed_doc.spans

    org_name = resolve_organization_name(extracted)
    primary_tax_id = resolve_primary_tax_id(extracted)

    org_ev = (
        _ground_by_query(org_name, spans, page_map, min_score=75.0)
        if org_name
        else None
    )
    tax_ev = (
        _ground_by_query(primary_tax_id, spans, page_map, min_score=82.0)
        if primary_tax_id
        else None
    )
    doc_type_ev = (
        ground_document_type(extracted.document_type, spans, page_map)
        if extracted.document_type
        else None
    )
    bank_ev = (
        _ground_by_query(extracted.bank_account, spans, page_map, min_score=90.0)
        if extracted.bank_account
        else None
    )
    ifsc_ev = (
        _ground_by_query(extracted.ifsc, spans, page_map, min_score=90.0)
        if extracted.ifsc
        else None
    )

    dates_ev: dict[str, dict] = {}
    for raw_date in extracted.important_dates or []:
        ev = ground_date(raw_date, spans, page_map)
        if ev is not None:
            dates_ev[raw_date] = ev.model_dump()

    for td in extracted.typed_dates or []:
        if td.value and td.value not in dates_ev:
            ev = ground_date(td.value, spans, page_map)
            if ev is not None:
                dates_ev[td.value] = ev.model_dump()

    return {
        "organization_name": org_ev.model_dump() if org_ev else None,
        "tax_id": tax_ev.model_dump() if tax_ev else None,
        "document_type": doc_type_ev.model_dump() if doc_type_ev else None,
        "important_dates": dates_ev,
        "bank_account": bank_ev.model_dump() if bank_ev else None,
        "ifsc": ifsc_ev.model_dump() if ifsc_ev else None,
    }
