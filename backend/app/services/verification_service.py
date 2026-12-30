import re
from rapidfuzz import fuzz

CHARS = "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ"

GSTIN_REGEX = re.compile(r"^[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z]{1}[1-9A-Z]{1}Z[0-9A-Z]{1}$")
PAN_REGEX = re.compile(r"^[A-Z]{5}[0-9]{4}[A-Z]{1}$")
CIN_REGEX = re.compile(r"^[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}$")

SUFFIXES = {
    "PVT": "PRIVATE",
    "LTD": "LIMITED",
    "CO": "COMPANY",
    "&": "AND",
}

LEGAL_SUFFIXES = {
    "PRIVATE",
    "LIMITED",
    "LLP",
    "COMPANY",
    "OPC",
    "INC",
    "INCORPORATED",
    "CORP",
    "CORPORATION",
    "LLC",
    "PLC",
}

# Preserve CORP/CORPORATION in sanctions normalization so "Shell Corp" compacts to "SHELLCORP".
_SANCTIONS_STRIP_SUFFIXES = {
    "PRIVATE",
    "LIMITED",
    "LLP",
    "COMPANY",
    "OPC",
    "INC",
    "INCORPORATED",
    "LLC",
    "PLC",
}

# Common single-character OCR misreads (used for Tier 1 repair)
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


def norm_name(name: str) -> str:
    """Normalize organization names, stripping leading/standalone M/S before punctuation removal."""
    raw = (name or "").upper()
    raw = re.sub(r"\bM\s*/\s*S\.?(?=\s|$)", " ", raw)
    tokens = re.sub(r"[^A-Z0-9& ]", " ", raw).split()
    cleaned = [SUFFIXES.get(t, t) for t in tokens]
    return " ".join(t for t in cleaned if t)


def _sanctions_core(name: str) -> str:
    tokens = [t for t in norm_name(name).split() if t not in _SANCTIONS_STRIP_SUFFIXES]
    return " ".join(tokens) if tokens else norm_name(name)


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

_COMPACT_LEGAL_SUFFIXES = (
    "PRIVATELIMITED",
    "PRIVATELTD",
    "PVTLIMITED",
    "PVTLTD",
    "LIMITED",
    "CORPORATION",
    "COMPANY",
    "CORP",
    "LTD",
    "LLP",
    "OPC",
    "LLC",
    "PLC",
    "PVT",
)


def _strip_compact_suffixes(compact: str) -> str:
    """Strip glued trailing legal-form suffixes when OCR drops whitespace."""
    out = compact
    while True:
        matched = next(
            (s for s in _COMPACT_LEGAL_SUFFIXES if out.endswith(s) and len(out) - len(s) >= 4),
            None,
        )
        if not matched:
            return out
        out = out[: -len(matched)]

def screen_sanctions(organization_name: str | None, threshold: int = 88) -> dict:
    """Normalized + fuzzy watchlist screening with whole-word phrase matching."""
    if not organization_name or not organization_name.strip():
        return {"hit": False, "matched_term": None, "match_score": 0, "match_method": None}

    name_core = _sanctions_core(organization_name)
    name_compact = _strip_compact_suffixes(re.sub(r"[^A-Z0-9]", "", name_core))
    if not name_core:
        return {"hit": False, "matched_term": None, "match_score": 0, "match_method": None}

    best_match: dict | None = None
    for entry in SANCTIONS_WATCHLIST:
        entry_core = _sanctions_core(entry)
        entry_compact = _strip_compact_suffixes(re.sub(r"[^A-Z0-9]", "", entry_core))
        if not entry_core:
            continue

        # Whole-word phrase match for multi-word entries (e.g. "wilful defaulter")
        if len(entry_core.split()) >= 2 and re.search(
            rf"\b{re.escape(entry_core)}\b", name_core
        ):
            return {
                "hit": True,
                "matched_term": entry,
                "match_score": 100,
                "match_method": "phrase",
            }

        sort_score = int(fuzz.token_sort_ratio(name_core, entry_core))
        compact_score = int(fuzz.ratio(name_compact, entry_compact))
        score = max(sort_score, compact_score)
        method = "compact_fuzzy" if compact_score >= sort_score else "token_fuzzy"

        if score >= threshold and (best_match is None or score > best_match["match_score"]):
            best_match = {
                "hit": True,
                "matched_term": entry,
                "match_score": score,
                "match_method": method,
            }

    if best_match is not None:
        return best_match

    return {"hit": False, "matched_term": None, "match_score": 0, "match_method": None}
