import re
from pathlib import Path

from app.schemas.extraction import DocumentExtraction
from app.services.cross_doc_rules import names_match
from app.services.rule_engine import evaluate_compliance, load_policy
from tests import helpers as h

APP_DIR = Path(__file__).resolve().parents[1] / "app"


def doc(**kw):
    base = dict(
        organization_name=h.VENDOR,
        document_type="GST Certificate",
        important_dates=[h.RECENT],
        tax_id=h.GSTIN,
        confidence_score=95,
    )
    base.update(kw)
    return DocumentExtraction(**base)


def test_clean_document_is_approved():
    report = evaluate_compliance(doc())
    assert report.status == "APPROVED" and report.compliance_score == 100


def test_checksum_failure_is_high_severity_and_blocks_approval():
    report = evaluate_compliance(doc(tax_id="27AABCU9603RIZN"))
    flag = next(f for f in report.flags if f.rule_id == "L2_GSTIN_CHECKSUM_FAIL")
    assert flag.severity == "HIGH" and report.status != "APPROVED"


def test_sanctions_match_is_a_knockout():
    report = evaluate_compliance(doc(organization_name="Offshore Holdings Ltd"))
    assert report.status == "REJECTED" and "L3_SANCTIONS_MATCH" in report.knockout_triggered


def test_missing_organization_is_penalised():
    report = evaluate_compliance(doc(organization_name=" "))
    assert "MISSING_ORGANIZATION" in {f.rule_id for f in report.flags}


def test_low_ocr_confidence_forces_review_even_with_high_score():
    stats = {"ocr_span_count": 5, "avg_confidence": 0.5, "lowest_span": None}
    report = evaluate_compliance(doc(), ocr_stats=stats)
    assert "LOW_OCR_CONFIDENCE" in {f.rule_id for f in report.flags}
    assert report.status == "REVIEW_REQUIRED"


def test_digital_pdf_skips_ocr_confidence_rule():
    stats = {"ocr_span_count": 0, "avg_confidence": 1.0}
    assert evaluate_compliance(doc(), ocr_stats=stats).status == "APPROVED"


def test_policy_loads_and_has_required_sections():
    policy = load_policy()
    for key in ("policy_version", "verdict_thresholds", "required_documents", "knockout_rules", "rules"):
        assert key in policy


def test_every_policy_rule_id_is_emitted_by_the_code():
    """Guards against typos such as a knockout rule that can never fire."""
    policy = load_policy()
    source = "\n".join(p.read_text(encoding="utf-8") for p in (APP_DIR / "services").glob("*.py"))
    emitted = set(re.findall(r'rule_id="([A-Z0-9_]+)"', source))
    for rule_id in policy["knockout_rules"] + policy["review_required_rules"]:
        assert rule_id in emitted, f"{rule_id} is in policy.json but never produced by the code"


def test_name_matching_handles_punctuation_and_legal_suffix_variants():
    assert names_match("ABC Traders Pvt Ltd", "A.B.C. Traders Private Limited")[0]
    assert names_match("Reliance Retail Ltd", "Reliance Retail Limited")[0]


def test_name_matching_rejects_different_companies():
    assert not names_match(h.VENDOR, "XYZ Pvt Ltd")[0]
