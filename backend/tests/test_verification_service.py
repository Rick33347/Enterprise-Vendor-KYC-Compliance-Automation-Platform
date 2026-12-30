from app.services.verification_service import (
    entity_type_from_pan,
    find_gstin_repair_candidates,
    gstin_checksum_valid,
    pan_from_gstin,
    screen_sanctions,
    verify_tax_registry,
)
from tests.helpers import GSTIN, PAN, make_gstin

def test_sanctions_matches_when_ocr_drops_spaces():
    assert screen_sanctions("OffshoreHoldingsLimited")["hit"] is True

def test_valid_gstin_passes_checksum():
    assert gstin_checksum_valid(GSTIN)


def test_any_single_character_change_breaks_checksum():
    assert not gstin_checksum_valid("27AABCU9603R1ZM")


def test_make_gstin_helper_produces_valid_numbers():
    assert gstin_checksum_valid(make_gstin("29AABCT1332L1Z"))


def test_ocr_typo_is_repaired_to_single_candidate():
    # 'I' read instead of '1'
    assert find_gstin_repair_candidates("27AABCU9603RIZN") == [GSTIN]


def test_pan_embedded_in_gstin():
    assert pan_from_gstin(GSTIN) == PAN


def test_pan_entity_type():
    assert entity_type_from_pan("AABCU9603R") == "COMPANY"
    assert entity_type_from_pan("ABCPK1234F") == "INDIVIDUAL"


def test_checksum_failure_is_reported_with_candidates():
    result = verify_tax_registry("27AABCU9603RIZN", "GST Certificate")
    assert result["status"] == "CHECKSUM_FAIL"
    assert result["repair_candidates"] == [GSTIN]


def test_known_cancelled_id_is_flagged():
    assert verify_tax_registry("27AAACX9999X1Z5", "GST Certificate")["status"] == "CANCELLED"


def test_invalid_format_is_flagged():
    assert verify_tax_registry("NOT-AN-ID", "GST Certificate")["status"] == "INVALID_FORMAT"


def test_missing_id_required_only_on_strict_document_types():
    assert verify_tax_registry(None, "GST Certificate")["status"] == "MISSING"
    assert verify_tax_registry(None, "Trade License")["status"] == "NOT_APPLICABLE"


def test_sanctions_exact_watchlist_name_hits():
    assert screen_sanctions("Offshore Holdings Ltd")["hit"] is True


def test_sanctions_clean_name_passes():
    assert screen_sanctions("Bharat Precision Components Pvt Ltd")["hit"] is False
