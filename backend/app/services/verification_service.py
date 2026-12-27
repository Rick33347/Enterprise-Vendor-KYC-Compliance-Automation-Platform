import re

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]{1}$")
CIN_REGEX = re.compile(r"^[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}$")

# Common single-character OCR misreads (used for Tier 1 repair in Phase 1)
OCR_CONFUSION_MAP = {
    "0": ("O", "D", "Q"),
    "O": ("0", "D", "Q"),
    "1": ("I", "L"),
    "I": ("1", "L"),
    "L": ("1", "I"),
    "5": ("S",),
    "S": ("5",),
    "8": ("B",),
    "B": ("8",),
    "2": ("Z",),
    "Z": ("2",),
    "6": ("G",),
    "G": ("6",),
}

PAN_ENTITY = {
    "P": "INDIVIDUAL",
    "C": "COMPANY",
    "F": "FIRM_LLP",
    "H": "HUF",
    "T": "TRUST",
    "A": "AOP",
    "B": "BOI",
    "G": "GOVT",
    "L": "LOCAL_AUTH",
    "J": "AJP",
}

STRICT_REGISTRY_DOC_TYPES = (
    "gst",
    "pan",
    "invoice",
    "incorporation",
    "tax certificate",
)

MOCK_CANCELLED_IDS = {
    "27AAACX9999X1Z5",
    "AAACX9999X",
    "U12345MH2020PTC999999",
}

SANCTIONS_WATCHLIST = [
    "shellcorp",
    "phantom logistics",
    "blacklisted traders",
    "offshore holdings ltd",
    "wilful defaulter",
]


def gstin_checksum_valid(gstin: str) -> bool:
    """Validate the 15th mod-36 check character of an Indian GSTIN."""
    if not GSTIN_REGEX.match(gstin):
        return False
    total = 0
    for i, ch in enumerate(gstin[:14]):
        p = CHARS.index(ch) * (1 if i % 2 == 0 else 2)
        total += p // 36 + p % 36
    return CHARS[(36 - total % 36) % 36] == gstin[14]


def find_gstin_repair_candidates(gstin: str) -> list[str]:
    """
    Tests single-character swaps from OCR_CONFUSION_MAP.
    Returns all unique 15-char candidates that pass both regex and mod-36 checksum.
    (Phase 1 will auto-apply if len == 1 and embedded PAN matches the vendor's PAN.)
    """
    cleaned = (gstin or "").strip().upper().replace(" ", "")
    if len(cleaned) != 15:
        return []

    candidates: set[str] = set()
    for idx, ch in enumerate(cleaned):
        for replacement in OCR_CONFUSION_MAP.get(ch, ()):
            candidate = cleaned[:idx] + replacement + cleaned[idx + 1 :]
            if gstin_checksum_valid(candidate):
                candidates.add(candidate)
    return sorted(candidates)


def pan_from_gstin(gstin: str) -> str | None:
    return gstin[2:12] if GSTIN_REGEX.match(gstin) else None


def state_code_from_gstin(gstin: str) -> str | None:
    return gstin[:2] if GSTIN_REGEX.match(gstin) else None


def entity_type_from_pan(pan: str) -> str | None:
    return PAN_ENTITY.get(pan[3]) if PAN_REGEX.match(pan) else None


def _requires_registry_id(document_type: str | None) -> bool:
    doc = (document_type or "").strip().lower()
    return any(keyword in doc for keyword in STRICT_REGISTRY_DOC_TYPES)


def verify_tax_registry(tax_id: str | None, document_type: str | None = None) -> dict:
    if not tax_id or not tax_id.strip():
        if _requires_registry_id(document_type):
            return {
                "status": "MISSING",
                "id_type": None,
                "detail": f"No GSTIN, PAN, or CIN was found on this '{document_type}' document.",
            }
        return {
            "status": "NOT_APPLICABLE",
            "id_type": None,
            "detail": f"Registry ID verification is optional for '{document_type}' documents.",
        }

    cleaned = tax_id.strip().upper().replace(" ", "")

    if cleaned in MOCK_CANCELLED_IDS:
        return {
            "status": "CANCELLED",
            "id_type": None,
            "detail": f"Registry ID '{cleaned}' is flagged as CANCELLED/INACTIVE in the local mock registry.",
        }

    if GSTIN_REGEX.match(cleaned):
        if not gstin_checksum_valid(cleaned):
            candidates = find_gstin_repair_candidates(cleaned)
            hint = (
                f" Possible OCR-typo candidate(s): {', '.join(candidates)}."
                if candidates
                else ""
            )
            return {
                "status": "CHECKSUM_FAIL",
                "id_type": "GSTIN",
                "repair_candidates": candidates,
                "detail": (
                    f"GSTIN '{cleaned}' failed mod-36 checksum validation "
                    f"(likely OCR misread or invalid ID). Request a clearer re-upload "
                    f"or manual review.{hint}"
                ),
            }
        return {
            "status": "VERIFIED",
            "id_type": "GSTIN",
            "detail": (
                f"GSTIN '{cleaned}' passed format + checksum validation "
                "(registry status NOT CHECKED)."
            ),
        }

    if PAN_REGEX.match(cleaned):
        return {
            "status": "VERIFIED",
            "id_type": "PAN",
            "detail": (
                f"PAN '{cleaned}' ({entity_type_from_pan(cleaned) or 'UNKNOWN'}) "
                "passed format validation (registry status NOT CHECKED)."
            ),
        }

    if CIN_REGEX.match(cleaned):
        return {
            "status": "VERIFIED",
            "id_type": "CIN",
            "detail": (
                f"CIN '{cleaned}' passed MCA format validation "
                "(registry status NOT CHECKED)."
            ),
        }

    return {
        "status": "INVALID_FORMAT",
        "id_type": None,
        "detail": f"Extracted ID '{cleaned}' does not match a valid GSTIN, PAN, or CIN format.",
    }



def screen_sanctions(organization_name: str | None) -> dict:
    if not organization_name or not organization_name.strip():
        return {"hit": False, "matched_term": None}

    normalized = organization_name.strip().lower()
    for entry in SANCTIONS_WATCHLIST:
        if entry in normalized:
            return {"hit": True, "matched_term": entry}

    return {"hit": False, "matched_term": None}
