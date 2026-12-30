import pytest
from pydantic import ValidationError

from app.schemas.extraction import (
    DocumentExtraction,
    ExtractedId,
    TypedDate,
    resolve_primary_tax_id,
)
from app.services.rule_engine import evaluate_compliance
from tests import helpers as h


def test_closed_document_type_rejects_free_text():
    with pytest.raises(ValidationError):
        DocumentExtraction(
            organization_name=h.VENDOR,
            document_type="Tax Form",
            tax_id=h.GSTIN,
        )


def test_low_ai_confidence_no_longer_penalizes():
    doc = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="GST Certificate",
        important_dates=[h.RECENT],
        tax_id=h.GSTIN,
        confidence_score=10,
    )
    report = evaluate_compliance(doc)
    rule_ids = {f.rule_id for f in report.flags}
    assert report.status == "APPROVED" and report.compliance_score == 100
    assert "LOW_AI_CONFIDENCE" not in rule_ids
    assert "MODERATE_AI_CONFIDENCE" not in rule_ids


def test_printed_status_cancelled_forces_review():
    doc = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="GST Certificate",
        important_dates=[h.RECENT],
        tax_id=h.GSTIN,
        printed_status="CANCELLED",
    )
    report = evaluate_compliance(doc)
    assert "L1_PRINTED_STATUS_INACTIVE" in {f.rule_id for f in report.flags}
    assert report.status == "REVIEW_REQUIRED"


def test_typed_expiry_date_drives_freshness_on_expiring_doc():
    expired = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="Trade License",
        important_dates=[h.RECENT],
        typed_dates=[TypedDate(date_type="expiry", value="01/01/2024")],
    )
    assert "STALE_DOCUMENT" in {f.rule_id for f in evaluate_compliance(expired).flags}

    valid = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="Trade License",
        important_dates=["01/01/2019"],
        typed_dates=[TypedDate(date_type="expiry", value="31/12/2029")],
    )
    assert "STALE_DOCUMENT" not in {f.rule_id for f in evaluate_compliance(valid).flags}


def test_gst_without_gstin_does_not_satisfy_checklist(client, db):
    vid = h.seed_vendor(
        db,
        [("GST", h.extracted(tax_id=None)), h.pan(), h.incorporation()],
    )
    checklist = client.get(f"/api/v1/vendors/{vid}/checklist").json()
    assert "GST" in checklist["missing"] and "GST" not in checklist["received"]

    verdict, _, flags, _ = h.evaluate(client, vid)
    assert "X_MISSING_REQUIRED_DOC" in flags and verdict == "REVIEW_REQUIRED"


def test_invoice_prefers_supplier_id_over_buyer_id():
    buyer = h.make_gstin("29AABCT1332L1Z")
    both = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="Invoice",
        ids=[
            ExtractedId(id_type="GSTIN", value=buyer, role="buyer"),
            ExtractedId(id_type="GSTIN", value=h.GSTIN, role="supplier"),
        ],
    )
    assert resolve_primary_tax_id(both, "INVOICE") == h.GSTIN

    buyer_only = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="Invoice",
        tax_id=buyer,
        ids=[ExtractedId(id_type="GSTIN", value=buyer, role="buyer")],
    )
    assert resolve_primary_tax_id(buyer_only, "INVOICE") is None


def test_legacy_tax_form_doc_type_does_not_crash_evaluation(client, db):
    vid = h.seed_vendor(
        db,
        [("OTHER", h.extracted(doc_type="Tax Form", tax_id=None))],
    )
    verdict, _, flags, _ = h.evaluate(client, vid)
    assert verdict == "REVIEW_REQUIRED" and "UNAPPROVED_DOC_TYPE" in flags


def test_repaired_gstin_inside_ids_clears_checksum_fail(client, db):
    gst_ext = h.extracted(tax_id=None)
    gst_ext["ids"] = [{"id_type": "GSTIN", "value": "27AABCU9603RIZN", "role": "entity"}]
    vid = h.seed_vendor(db, [("GST", gst_ext), h.pan(), h.incorporation()])

    verdict, _, flags, body = h.evaluate(client, vid)
    assert "L2_GSTIN_AUTOCORRECTED" in flags
    assert "L2_GSTIN_CHECKSUM_FAIL" not in flags
    assert verdict == "APPROVED"
    assert h.GSTIN in (body["canonical_tax_ids"] or {}).values()


def test_derived_confidence_uses_ocr_stats_not_llm():
    doc = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="GST Certificate",
        important_dates=[h.RECENT],
        tax_id=h.GSTIN,
        confidence_score=10,
    )
    ocr_stats = {"ocr_span_count": 5, "avg_confidence": 0.88}
    assert evaluate_compliance(doc, ocr_stats=ocr_stats).derived_confidence == 88
    assert evaluate_compliance(doc, ocr_stats=None).derived_confidence is None

def test_null_list_fields_coerce_to_empty_lists():
    doc = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="PAN Card",
        important_dates=None,
        typed_dates=None,
        ids=None,
    )
    assert doc.important_dates == []
    assert doc.typed_dates == []
    assert doc.ids == []

def test_resolve_primary_tax_id_skips_non_registry_ids():
    extracted = {
        "document_type": "Udyam Registration Certificate",
        "tax_id": None,
        "ids": [{"id_type": "UDYAM", "value": "UDYAM-MH-12-0012345", "role": "entity"}],
    }
    assert resolve_primary_tax_id(extracted, "UDYAM") is None

