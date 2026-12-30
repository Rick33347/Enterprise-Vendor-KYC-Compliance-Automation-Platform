import logging
import os
import re
import shutil
import uuid
from typing import Optional

import filetype
from fastapi import APIRouter, Depends, File, Form, HTTPException, UploadFile
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.core.config import VENDOR_UPLOAD_ROOT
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
from app.services.cross_doc_rules import doc_satisfies_checklist, normalize_doc_type
from app.services.document_parser import DocumentParseError, parse_document
from app.services.evidence_service import build_field_evidence
from app.services.rule_engine import evaluate_compliance, load_policy
from app.services.vendor_evaluator import (
    apply_canonical_label,
    ensure_evaluation_columns,
    evaluate_vendor_case,
)

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/v1/vendors", tags=["Vendors"])

ALLOWED_EXTENSIONS = (".pdf", ".jpg", ".jpeg", ".png")
ALLOWED_MIMES = {"application/pdf", "image/jpeg", "image/png"}
MAX_FILE_SIZE_BYTES = 10 * 1024 * 1024  # 10 MB
_HEX_UUID_RE = re.compile(r"^[0-9a-f]{32}$")


def _get_vendor_or_404(vendor_id: int, db: Session) -> Vendor:
    vendor = db.query(Vendor).filter(Vendor.id == vendor_id).first()
    if not vendor:
        raise HTTPException(status_code=404, detail=f"Vendor {vendor_id} not found.")
    return vendor


def _build_checklist(vendor: Vendor, policy: dict) -> VendorChecklistOut:
    required_map = policy.get("required_documents", {})
    required = list(required_map.get(vendor.entity_type.upper(), []))
    received_set = {
        doc.doc_type
        for doc in vendor.documents
        if doc_satisfies_checklist({"doc_type": doc.doc_type, "extracted": doc.extracted_json})
    }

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
    ensure_evaluation_columns(db)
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
    ensure_evaluation_columns(db)
    vendors = db.query(Vendor).order_by(Vendor.updated_at.desc(), Vendor.id.desc()).all()
    return [_to_summary(v) for v in vendors]


@router.get("/{vendor_id}", response_model=VendorDetailOut)
def get_vendor(vendor_id: int, db: Session = Depends(get_db)):
    ensure_evaluation_columns(db)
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
def upload_vendor_document(
    vendor_id: int,
    file: UploadFile = File(...),
    doc_type: Optional[str] = Form(default=None),
    db: Session = Depends(get_db),
):
    """
    Runs synchronously in FastAPI's thread pool so blocking OCR/LLM calls do not
    stall the event loop. Does not compute or save a vendor-level verdict.
    """
    vendor = _get_vendor_or_404(vendor_id, db)

    if not file.filename or not file.filename.lower().endswith(ALLOWED_EXTENSIONS):
        raise HTTPException(
            status_code=400,
            detail="Only PDF, JPG, JPEG, and PNG files are supported.",
        )

    contents = file.file.read(MAX_FILE_SIZE_BYTES + 1)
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

        eval_extracted = apply_canonical_label(extracted, canonical_type)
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
    except Exception:
        logger.exception("Document processing failed for vendor %s", vendor_id)
        raise HTTPException(
            status_code=500,
            detail="Document processing error. Check server logs for details.",
        )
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
    Delegates evaluation to evaluate_vendor_case(), persists the reproducible policy
    hash/snapshot and normalized Flag rows, and updates vendor.status.
    """
    ensure_evaluation_columns(db)
    vendor = _get_vendor_or_404(vendor_id, db)
    if not vendor.documents:
        raise HTTPException(
            status_code=400,
            detail="Cannot evaluate a vendor with no uploaded documents.",
        )

    doc_payloads = [
        {"id": doc.id, "doc_type": doc.doc_type, "extracted": doc.extracted_json}
        for doc in vendor.documents
    ]
    result = evaluate_vendor_case(
        vendor_legal_name=vendor.legal_name,
        vendor_entity_type=vendor.entity_type,
        documents=doc_payloads,
    )

    status_map = {
        "APPROVED": "APPROVED",
        "REVIEW_REQUIRED": "IN_REVIEW",
        "REJECTED": "REJECTED",
    }
    vendor.status = status_map[result.verdict]

    evaluation = VendorEvaluation(
        vendor_id=vendor.id,
        score=result.score,
        verdict=result.verdict,
        knockout_triggered=result.knockout_triggered,
        policy_version=result.policy_version,
        policy_hash=result.policy_hash,
        policy_snapshot=result.policy_snapshot,
        evaluated_as_of=result.evaluated_as_of,
        canonical_tax_ids=result.canonical_tax_ids or None,
        evaluated_by=evaluated_by,
    )
    db.add(evaluation)
    db.flush()

    for flag in result.flags:
        db.add(
            Flag(
                evaluation_id=evaluation.id,
                document_id=flag.document_id,
                rule_id=flag.rule_id,
                severity=flag.severity,
                message=flag.message,
                evidence=flag.evidence,
            )
        )

    db.commit()
    db.refresh(evaluation)
    return evaluation
