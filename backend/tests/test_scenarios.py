"""Vendor-level regression scenarios (see Vendor_eKYC_Updated_Report, section 7).

Convention:
  * plain test  -> behaviour is already correct and must stay correct.
  * xfail(strict=True) -> a KNOWN BUG: the test states the DESIRED behaviour.
    When the bug is fixed the test starts passing, strict mode fails the build,
    and you simply delete the xfail marker.
"""
import pytest

from app.services.cross_doc_rules import normalize_doc_type
from app.services.rule_engine import evaluate_compliance
from app.schemas.extraction import DocumentExtraction
from app.services.verification_service import screen_sanctions
from tests import helpers as h


def known_bug(reason):
    return pytest.mark.xfail(strict=True, reason=reason)


# ---------------------------------------------------------------- working today
def test_s0_complete_clean_dossier_is_approved(client, db):
    vid = h.seed_vendor(db, [h.gst(), h.pan(), h.incorporation()])
    verdict, score, flags, _ = h.evaluate(client, vid)
    assert verdict == "APPROVED" and score == 100 and not flags


def test_s11_cancelled_registry_id_is_a_knockout(client, db):
    vid = h.seed_vendor(
        db, [h.gst(tax_id="27AAACX9999X1Z5"), h.pan(tax_id="AAACX9999X"), h.incorporation()]
    )
    verdict, _, flags, body = h.evaluate(client, vid)
    assert verdict == "REJECTED"
    assert "L2_CANCELLED_REGISTRY_ID" in body["knockout_triggered"]


def test_s6_identity_swap_is_never_approved(client, db):
    other = "Zenith Textiles Pvt Ltd"
    other_gstin = h.make_gstin("27AABCZ1234Q1Z")
    docs = [
        h.pan(org=other, tax_id="AABCZ1234Q"),
        h.gst(org=other, tax_id=other_gstin),
        h.incorporation(org=other),
    ]
    verdict, _, flags, _ = h.evaluate(client, h.seed_vendor(db, docs))
    assert verdict != "APPROVED" and "X_NAME_MISMATCH" in flags


def test_pan_gstin_mismatch_is_a_knockout(client, db):
    wrong_gstin = h.make_gstin("29AABCT1332L1Z")  # valid number, different PAN
    verdict, _, flags, body = h.evaluate(
        client, h.seed_vendor(db, [h.gst(tax_id=wrong_gstin), h.pan(), h.incorporation()])
    )
    assert verdict == "REJECTED" and "X_PAN_GSTIN_MISMATCH" in body["knockout_triggered"]


def test_ocr_typo_gstin_is_auto_repaired_when_pan_confirms(client, db):
    verdict, _, flags, _ = h.evaluate(
        client, h.seed_vendor(db, [h.gst(tax_id="27AABCU9603RIZN"), h.pan(), h.incorporation()])
    )
    assert "L2_GSTIN_AUTOCORRECTED" in flags and "L2_GSTIN_CHECKSUM_FAIL" not in flags
    assert verdict == "APPROVED"


def test_each_evaluation_records_the_policy_version(client, db):
    _, _, _, body = h.evaluate(client, h.seed_vendor(db, [h.gst(), h.pan(), h.incorporation()]))
    assert body["policy_version"]


# ---------------------------------------------------------------- known bugs
@known_bug("F1: GST/incorporation certificates never expire but old dates are penalised per document")
def test_s1_legit_vendor_with_old_registration_dates_is_approved(client, db):
    docs = [h.gst(dates=[h.OLD]), h.pan(dates=[]), h.incorporation(dates=[h.OLD])]
    verdict, _, _, _ = h.evaluate(client, h.seed_vendor(db, docs))
    assert verdict == "APPROVED"


@known_bug("F2: a one-letter OCR misread of the PAN triggers an automatic rejection")
def test_s2_pan_ocr_misread_goes_to_human_review_not_rejection(client, db):
    docs = [h.gst(), h.pan(tax_id="AABCU9603K"), h.incorporation()]
    verdict, _, _, _ = h.evaluate(client, h.seed_vendor(db, docs))
    assert verdict == "REVIEW_REQUIRED"


@known_bug("F2: invoice buyer GSTIN (different PAN) is treated as the vendor's identity")
def test_s3_invoice_with_buyer_gstin_does_not_reject_vendor(client, db):
    buyer = h.make_gstin("29AABCT1332L1Z")
    docs = [h.gst(), h.pan(), h.incorporation(), h.invoice(tax_id=buyer)]
    verdict, _, _, _ = h.evaluate(client, h.seed_vendor(db, docs))
    assert verdict != "REJECTED"


@known_bug("F5: missing required document still reaches APPROVED at 85")
def test_s4_missing_incorporation_certificate_needs_review(client, db):
    verdict, _, flags, _ = h.evaluate(client, h.seed_vendor(db, [h.gst(), h.pan()]))
    assert "X_MISSING_REQUIRED_DOC" in flags and verdict == "REVIEW_REQUIRED"


@known_bug("F2: checksum failure with nothing to corroborate it is auto-rejected by score")
def test_s5_checksum_failure_alone_goes_to_review(client, db):
    verdict, _, flags, _ = h.evaluate(client, h.seed_vendor(db, [h.gst(tax_id="27AABCU9603RIZN")]))
    assert "L2_GSTIN_CHECKSUM_FAIL" in flags and verdict == "REVIEW_REQUIRED"


@known_bug("F8: cancelled cheque names the bank, which is compared to the vendor name")
def test_s7_cheque_showing_bank_name_does_not_cause_name_mismatch(client, db):
    docs = [h.gst(), h.pan(), h.incorporation(), h.cheque(org="HDFC Bank Ltd")]
    verdict, _, flags, _ = h.evaluate(client, h.seed_vendor(db, docs))
    assert "X_NAME_MISMATCH" not in flags and verdict == "APPROVED"


@known_bug("F3: any type containing 'GST' (e.g. GST Tax Invoice) is counted as the GST certificate")
def test_s8_gst_tax_invoice_is_classified_as_invoice():
    assert normalize_doc_type("GST Tax Invoice") == "INVOICE"


@known_bug("F3: Udyam certificate is not a whitelisted type and is penalised")
def test_s9_udyam_certificate_is_an_accepted_document_type():
    doc = DocumentExtraction(
        organization_name=h.VENDOR,
        document_type="Udyam Registration Certificate",
        important_dates=[h.RECENT],
        tax_id=None,
        confidence_score=95,
    )
    flags = {f.rule_id for f in evaluate_compliance(doc).flags}
    assert "UNAPPROVED_DOC_TYPE" not in flags


@known_bug("F7: sanctions screening is substring-only on one spelling")
@pytest.mark.parametrize("name", ["Offshore Holdings Limited", "Shell Corp Pvt Ltd"])
def test_s10_sanctioned_name_variants_are_matched(name):
    assert screen_sanctions(name)["hit"] is True
