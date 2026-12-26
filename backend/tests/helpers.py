"""Builders for realistic synthetic vendor data (no real PAN/GSTIN data)."""
from datetime import datetime

from app.db.models import Vendor, VendorDocument
from app.services.verification_service import CHARS, gstin_checksum_valid

VENDOR = "Bharat Precision Components Pvt Ltd"
PAN = "AABCU9603R"            # company-type PAN (4th char C)
GSTIN = "27AABCU9603R1ZN"      # valid checksum, embeds PAN above
CIN = "U12345MH2019PTC123456"
RECENT = f"15/03/{datetime.now().year}"
OLD = "01/07/2019"            # legitimate registration date, never "expires"


def make_gstin(base14: str) -> str:
    """Append the correct mod-36 check character to a 14-char GSTIN prefix."""
    return base14 + next(c for c in CHARS if gstin_checksum_valid(base14 + c))


def extracted(org=VENDOR, doc_type="GST Certificate", tax_id=None, dates=(RECENT,), conf=95):
    return {
        "organization_name": org,
        "document_type": doc_type,
        "important_dates": list(dates),
        "tax_id": tax_id,
        "confidence_score": conf,
    }


def gst(**kw):
    kw.setdefault("tax_id", GSTIN)
    return ("GST", extracted(doc_type="GST Certificate", **kw))


def pan(**kw):
    kw.setdefault("tax_id", PAN)
    return ("PAN", extracted(doc_type="PAN Card", **kw))


def incorporation(**kw):
    kw.setdefault("tax_id", CIN)
    return ("INCORPORATION", extracted(doc_type="Incorporation Certificate", **kw))


def cheque(**kw):
    return ("CANCELLED_CHEQUE", extracted(doc_type="Cancelled Cheque", **kw))


def invoice(**kw):
    return ("INVOICE", extracted(doc_type="Invoice", **kw))


def seed_vendor(db, docs, name=VENDOR, entity_type="COMPANY"):
    vendor = Vendor(legal_name=name, entity_type=entity_type)
    db.add(vendor)
    db.flush()
    for canonical, ext in docs:
        db.add(
            VendorDocument(
                vendor_id=vendor.id,
                filename=f"{canonical.lower()}.png",
                doc_type=canonical,
                extracted_json=ext,
            )
        )
    db.commit()
    return vendor.id


def evaluate(client, vendor_id):
    res = client.post(f"/api/v1/vendors/{vendor_id}/evaluate")
    assert res.status_code == 201, res.text
    body = res.json()
    return body["verdict"], body["score"], {f["rule_id"] for f in body["flags"]}, body
