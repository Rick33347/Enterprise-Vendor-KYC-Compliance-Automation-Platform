import os
import re
import shutil
import uuid
from pathlib import Path
from typing import Optional

import filetype
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.db.database import get_db
from app.db.models import Flag, Vendor, VendorDocument, VendorEvaluation
from app.schemas.extraction import DocumentExtraction
from app.schemas.vendor import (
    VendorChecklistOut,
    VendorCreate,
    VendorDetailOut,
    VendorDocumentUploadOut,
    VendorEvaluationOut,
    VendorSummaryOut,
)
from app.services.AI_extractor import extract_structured_data
from app.services.cross_doc_rules import evaluate_cross_document_rules, normalize_doc_type
from app.services.document_parser import DocumentParseError, parse_document
from app.services.evidence_service import build_field_evidence
from app.services.rule_engine import evaluate_compliance, load_policy

router = APIRouter(prefix="/api/v1/vendors", tags=["Vendors"])

VENDOR_UPLOAD_ROOT = Path("uploads") / "vendors"
ALLOWED_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png")
ALLOWED_MIMES = {"application/pdf", "image/jpeg", "image/png"}
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
_HEX_UUID_RE = re.compile(r"^[0-9a-f]{32}$")

# Values aligned with approved_document_types.whitelist in backend/app/config/policy.json
CANONICAL_TO_POLICY_LABEL = {
    "GST": "GST Certificate",
    "PAN": "PAN Card",
    "INCORPORATION": "Incorporation Certificate",
    "TRADE_LICENSE": "Trade License",
    "CANCELLED_CHEQUE": "Cancelled Cheque",
    "INVOICE": "Invoice",
    "CONTRACT": "Contract",
}


def _apply_canonical_label(
    extracted: DocumentExtraction,
    canonical_type: str,
) -> DocumentExtraction:
    """
    Use the manually assigned canonical label for rule evaluation only when the LLM
    returned an unmapped generic type (such as 'Tax Form'), leaving the stored raw
    extracted_json unchanged for audit integrity.
    """
    if (
        canonical_type in CANONICAL_TO_POLICY_LABEL
        and normalize_doc_type(extracted.document_type) == "OTHER"
    ):
        return extracted.model_copy(
            update={"document_type": CANONICAL_TO_POLICY_LABEL[canonical_type]}
        )
    return extracted


def _get_vendor_or_404(vendor_id: int, db: Session) -> Vendor:
    vendor = db.query(Vendor).filter(Vendor.id == vendor_id).first()
    if not vendor:
        raise HTTPException(status_code=404, detail=f"Vendor {vendor_id} not found.")
    return vendor


def _build_checklist(vendor: Vendor, policy: dict) -> VendorChecklistOut:
    required_map = policy.get("required_documents", {})
    required = list(required_map.get(vendor.entity_type.upper(), []))
    received_set = {doc.doc_type for doc in vendor.documents}
    received = sorted(received_set)
    missing = [doc_type for doc_type in required if doc_type not in received_set]
    extra = sorted(received_set - set(required))

    if required:
        completion_pct = int(((len(required) - len(missing)) / len(required)) * 100)
    else:
        completion_pct = 100 if received else 0

    return VendorChecklistOut(
        vendor_id=vendor.id,
        entity_type=vendor.entity_type,
        required=required,
        received=received,
        missing=missing,
        extra=extra,
        completion_pct=completion_pct,
    )


def _to_summary(vendor: Vendor) -> VendorSummaryOut:
    latest_eval = (
        max(vendor.evaluations, key=lambda e: (e.created_at, e.id))
        if vendor.evaluations
        else None
    )
    return VendorSummaryOut(
        id=vendor.id,
        legal_name=vendor.legal_name,
        entity_type=vendor.entity_type,
        status=vendor.status,
        created_by=vendor.created_by,
        created_at=vendor.created_at,
        updated_at=vendor.updated_at,
        document_count=len(vendor.documents),
        latest_score=latest_eval.score if latest_eval else None,
        latest_verdict=latest_eval.verdict if latest_eval else None,
    )


@router.post("", response_model=VendorSummaryOut, status_code=201)
def create_vendor(payload: VendorCreate, db: Session = Depends(get_db)):
    vendor = Vendor(
        legal_name=payload.legal_name.strip(),
        entity_type=payload.entity_type,
        status="DRAFT",
        created_by=payload.created_by,
    )
    db.add(vendor)
    db.commit()
    db.refresh(vendor)
    return _to_summary(vendor)


@router.get("", response_model=list[VendorSummaryOut])
def list_vendors(db: Session = Depends(get_db)):
    vendors = db.query(Vendor).order_by(Vendor.updated_at.desc(), Vendor.id.desc()).all()
    return [_to_summary(v) for v in vendors]


@router.get("/{vendor_id}", response_model=VendorDetailOut)
def get_vendor(vendor_id: int, db: Session = Depends(get_db)):
    vendor = _get_vendor_or_404(vendor_id, db)
    policy = load_policy()
    docs_sorted = sorted(vendor.documents, key=lambda d: (d.created_at, d.id), reverse=True)
    evals_sorted = sorted(vendor.evaluations, key=lambda e: (e.created_at, e.id), reverse=True)

    return VendorDetailOut(
        id=vendor.id,
        legal_name=vendor.legal_name,
        entity_type=vendor.entity_type,
        status=vendor.status,
        created_by=vendor.created_by,
        created_at=vendor.created_at,
        updated_at=vendor.updated_at,
        documents=docs_sorted,
        evaluations=evals_sorted,
        checklist=_build_checklist(vendor, policy),
    )


@router.get("/{vendor_id}/checklist", response_model=VendorChecklistOut)
def get_vendor_checklist(vendor_id: int, db: Session = Depends(get_db)):
    vendor = _get_vendor_or_404(vendor_id, db)
    policy = load_policy()
    return _build_checklist(vendor, policy)


@router.get("/{vendor_id}/documents/{doc_id}/pages/{page_num}")
def get_document_page_image(
    vendor_id: int,
    doc_id: int,
    page_num: int,
    db: Session = Depends(get_db),
):
    """Safely serve a rendered PNG page image for bounding-box source highlighting."""
    if page_num < 1:
        raise HTTPException(status_code=400, detail="page_num must be >= 1.")

    vendor = _get_vendor_or_404(vendor_id, db)
    doc = (
        db.query(VendorDocument)
        .filter(VendorDocument.id == doc_id, VendorDocument.vendor_id == vendor.id)
        .first()
    )
    if not doc:
        raise HTTPException(
            status_code=404,
            detail=f"Document {doc_id} not found for vendor {vendor_id}.",
        )

    ocr_stats = (doc.extracted_json or {}).get("_ocr_stats") or {}
    render_folder = ocr_stats.get("render_folder", "")
    if not isinstance(render_folder, str) or not _HEX_UUID_RE.fullmatch(render_folder):
        raise HTTPException(
            status_code=404,
            detail="Rendered page images are unavailable for this document (uploaded before Phase 2).",
        )

    pages = ocr_stats.get("pages") or []
    expected_name = f"page_{page_num}.png"
    matching_page = next(
        (
            p
            for p in pages
            if p.get("page_num") == page_num and p.get("image_filename") == expected_name
        ),
        None,
    )
    if not matching_page:
        raise HTTPException(
            status_code=404,
            detail=f"Page {page_num} not found for document {doc_id}.",
        )

    root_resolved = VENDOR_UPLOAD_ROOT.resolve()
    image_path = (
        root_resolved / str(vendor.id) / "pages" / render_folder / expected_name
    ).resolve()
    if root_resolved not in image_path.parents or not image_path.is_file():
        raise HTTPException(
            status_code=404,
            detail="Rendered page image file is missing on disk.",
        )

    return FileResponse(
        path=str(image_path),
        media_type="image/png",
        headers={"Cache-Control": "private, max-age=3600"},
    )


@router.post("/{vendor_id}/documents", response_model=VendorDocumentUploadOut, status_code=201)
async def upload_vendor_document(
    vendor_id: int,
    file: UploadFile = File(...),
    doc_type: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
):
    """
    Renders page PNGs, extracts OCR spans + bounding boxes, grounds LLM fields
    back to source spans, and runs preview validation. Does not save a verdict.
    """
    vendor = _get_vendor_or_404(vendor_id, db)

    if not file.filename or not file.filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(
            status_code=400,
            detail="Only PDF, JPG, JPEG, and PNG files are supported.",
        )

    contents = await file.read()
    if not contents:
        raise HTTPException(status_code=400, detail="Uploaded file is empty.")

    if len(contents) > MAX_FILE_SIZE_BYTES:
        raise HTTPException(
            status_code=413,
            detail="File exceeds the maximum allowed size of 10 MB.",
        )

    kind = filetype.guess(contents)
    if not kind or kind.mime not in ALLOWED_MIMES:
        raise HTTPException(
            status_code=400,
            detail="File content does not match a valid PDF, JPEG, or PNG signature.",
        )

    vendor_dir = VENDOR_UPLOAD_ROOT / str(vendor.id)
    vendor_dir.mkdir(parents=True, exist_ok=True)
    safe_name = os.path.basename(file.filename)
    doc_stem = uuid.uuid4().hex
    save_path = vendor_dir / f"{doc_stem}_{safe_name}"
    render_dir = vendor_dir / "pages" / doc_stem

    saved_successfully = False
    try:
        with open(save_path, "wb") as buffer:
            buffer.write(contents)

        parsed_doc = parse_document(str(save_path), render_dir=render_dir)
        if not parsed_doc.raw_text:
            raise HTTPException(
                status_code=422,
                detail="Could not extract readable text from the uploaded document.",
            )

        extracted: DocumentExtraction = extract_structured_data(parsed_doc.raw_text)
        evidence_map = build_field_evidence(extracted, parsed_doc)
        ocr_stats = parsed_doc.to_ocr_stats()
        ocr_stats["render_folder"] = doc_stem

        manual_type = (doc_type or "").strip()
        if manual_type and manual_type.lower() != "string":
            canonical_type = normalize_doc_type(manual_type)
        else:
            canonical_type = normalize_doc_type(extracted.document_type)

        eval_extracted = _apply_canonical_label(extracted, canonical_type)
        preview_report = evaluate_compliance(
            eval_extracted,
            evidence=evidence_map,
            ocr_stats=ocr_stats,
        )

        stored_extracted = extracted.model_dump()
        stored_extracted["_evidence"] = evidence_map
        stored_extracted["_ocr_stats"] = ocr_stats

        record = VendorDocument(
            vendor_id=vendor.id,
            filename=safe_name,
            doc_type=canonical_type,
            file_ref=str(save_path),
            extracted_json=stored_extracted,
        )
        db.add(record)
        db.commit()
        db.refresh(record)
        saved_successfully = True

        return VendorDocumentUploadOut(
            id=record.id,
            vendor_id=record.vendor_id,
            filename=record.filename,
            doc_type=record.doc_type,
            file_ref=record.file_ref,
            extracted_json=record.extracted_json,
            created_at=record.created_at,
            preview_flags=preview_report.flags,
        )

    except DocumentParseError as e:
        raise HTTPException(status_code=400, detail=str(e))
    except HTTPException:
        raise
    except Exception as e:
        raise HTTPException(status_code=500, detail=f"Document processing error: {str(e)}")
    finally:
        if not saved_successfully:
            if save_path.exists():
                os.remove(save_path)
            if render_dir.exists():
                shutil.rmtree(render_dir, ignore_errors=True)


@router.post("/{vendor_id}/evaluate", response_model=VendorEvaluationOut, status_code=201)
def evaluate_vendor(
    vendor_id: int,
    evaluated_by: str = "system",
    db: Session = Depends(get_db),
):
    """
    Evaluates all uploaded documents for a vendor plus cross-document consistency rules.
    Persists a VendorEvaluation and normalized Flag rows (including bounding-box evidence),
    and updates vendor.status.
    """
    vendor = _get_vendor_or_404(vendor_id, db)
    if not vendor.documents:
        raise HTTPException(
            status_code=400,
            detail="Cannot evaluate a vendor with no uploaded documents.",
        )

    policy = load_policy()
    base_score = policy.get("base_score", 100)
    policy_version = str(policy.get("policy_version", "unknown"))
    checksum_fail_penalty = (
        policy.get("rules", {})
        .get("tax_registry_verification", {})
        .get("checksum_fail_penalty", 25)
    )

    doc_payloads = [
        {"id": doc.id, "doc_type": doc.doc_type, "extracted": doc.extracted_json}
        for doc in vendor.documents
    ]

    # Run cross-document rules first so Tier 1 GSTIN auto-repairs can reconcile L2 checksum flags
    cross_flags, cross_penalty = evaluate_cross_document_rules(
        vendor_legal_name=vendor.legal_name,
        vendor_entity_type=vendor.entity_type,
        documents=doc_payloads,
        policy=policy,
    )
    auto_repair_messages = [
        f.message for f in cross_flags if f.rule_id == "L2_GSTIN_AUTOCORRECTED"
    ]

    total_penalty = cross_penalty
    # (document_id, rule_id, severity, message, evidence_dict)
    collected_flags: list[tuple[Optional[int], str, str, str, Optional[dict]]] = []

    for doc in vendor.documents:
        raw_json = doc.extracted_json or {}
        evidence_map = raw_json.get("_evidence")
        ocr_stats = raw_json.get("_ocr_stats")
        clean_fields = {k: v for k, v in raw_json.items() if not k.startswith("_")}

        extracted = DocumentExtraction(**clean_fields)
        eval_extracted = _apply_canonical_label(extracted, doc.doc_type)
        doc_report = evaluate_compliance(
            eval_extracted,
            evidence=evidence_map,
            ocr_stats=ocr_stats,
        )
        doc_penalty = max(0, base_score - doc_report.compliance_score)

        cleaned_tax_id = (extracted.tax_id or "").strip().upper().replace(" ", "")
        gstin_was_repaired = bool(
            cleaned_tax_id
            and any(f"GSTIN '{cleaned_tax_id}'" in msg for msg in auto_repair_messages)
        )

        for flag in doc_report.flags:
            if flag.rule_id == "L2_GSTIN_CHECKSUM_FAIL" and gstin_was_repaired:
                doc_penalty = max(0, doc_penalty - checksum_fail_penalty)
                continue
            collected_flags.append(
                (
                    doc.id,
                    flag.rule_id,
                    flag.severity,
                    flag.message,
                    flag.evidence.model_dump() if flag.evidence else None,
                )
            )

        total_penalty += doc_penalty

    for flag in cross_flags:
        collected_flags.append((None, flag.rule_id, flag.severity, flag.message, None))

    score = max(0, min(100, base_score - total_penalty))

    knockout_set = set(policy.get("knockout_rules", []))
    review_set = set(policy.get("review_required_rules", []))

    knockout_triggered = sorted(
        {rule_id for _, rule_id, _, _, _ in collected_flags if rule_id in knockout_set}
    )
    review_triggered = sorted(
        {rule_id for _, rule_id, _, _, _ in collected_flags if rule_id in review_set}
    )

    thresholds = policy["verdict_thresholds"]
    if knockout_triggered:
        verdict = "REJECTED"
    elif score >= thresholds["approved_min_score"]:
        verdict = "REVIEW_REQUIRED" if review_triggered else "APPROVED"
    elif score >= thresholds["review_min_score"]:
        verdict = "REVIEW_REQUIRED"
    else:
        verdict = "REJECTED"

    status_map = {
        "APPROVED": "APPROVED",
        "REVIEW_REQUIRED": "IN_REVIEW",
        "REJECTED": "REJECTED",
    }
    vendor.status = status_map[verdict]

    evaluation = VendorEvaluation(
        vendor_id=vendor.id,
        score=score,
        verdict=verdict,
        knockout_triggered=knockout_triggered,
        policy_version=policy_version,
        evaluated_by=evaluated_by,
    )
    db.add(evaluation)
    db.flush()

    for document_id, rule_id, severity, message, evidence in collected_flags:
        db.add(
            Flag(
                evaluation_id=evaluation.id,
                document_id=document_id,
                rule_id=rule_id,
                severity=severity,
                message=message,
                evidence=evidence,
            )
        )

    db.commit()
    db.refresh(evaluation)
    return evaluation
