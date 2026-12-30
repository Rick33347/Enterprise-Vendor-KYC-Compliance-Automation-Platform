from __future__ import annotations

import argparse
import json
import re
import sys
import tempfile
import time
import hashlib
from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from eval.generators import (
    DEGRADATION_MODES,
    FIXED_AS_OF,
    SyntheticCase,
    SyntheticDocSpec,
    apply_degradation,
    generate_benchmark_cases,
    render_document_image,
)
from eval.metrics import CaseOutcome, DocFieldOutcome, format_report, summarize_outcomes

from app.schemas.extraction import (
    DocumentExtraction,
    ExtractedId,
    TypedDate,
    resolve_organization_name,
    resolve_primary_tax_id,
)
from app.services.AI_extractor import extract_structured_data
from app.services.cross_doc_rules import names_match, normalize_doc_type
from app.services.document_parser import parse_document
from app.services.evidence_service import build_field_evidence
from app.services.rule_engine import load_policy
from app.services.vendor_evaluator import CANONICAL_TO_POLICY_LABEL, evaluate_vendor_case

_GSTIN_LIKE_RE = re.compile(r"\b[0-9]{2}[A-Z]{5}[0-9]{4}[A-Z0-9]{2}Z[0-9A-Z]\b")
_PAN_RE = re.compile(r"\b[A-Z]{5}[0-9]{4}[A-Z]\b")
_CIN_RE = re.compile(r"\b[LU][0-9]{5}[A-Z]{2}[0-9]{4}[A-Z]{3}[0-9]{6}\b")
_DATE_RE = re.compile(r"\b\d{2}[-/]\d{2}[-/]\d{4}\b")


def _compact(val: str | None) -> str:
    return re.sub(r"[^A-Z0-9]", "", (val or "").upper())


def _regex_baseline_extract(raw_text: str) -> DocumentExtraction:
    """Zero-LLM baseline extractor for `--mode ocr` so RapidOCR quality is measurable offline."""
    upper = raw_text.upper()
    canonical = normalize_doc_type(raw_text.splitlines()[0] if raw_text else "")
    if canonical == "OTHER":
        canonical = normalize_doc_type(raw_text[:200])
    doc_label = CANONICAL_TO_POLICY_LABEL.get(canonical, "Other")

    org = ""
    for line in raw_text.splitlines():
        m = re.match(
            r"^\s*(?:Legal\s*Name|Company\s*Name|Enterprise\s*Name|Vendor|Account\s*Holder|Supplier|Name|Bank)\s*:\s*(.+)$",
            line,
            flags=re.IGNORECASE,
        )

        if m:
            org = m.group(1).strip()
            break

    ids: list[ExtractedId] = []
    primary_tax_id: Optional[str] = None

    sup_m = re.search(r"Supplier\s+GSTIN\s*:\s*([A-Z0-9]{15})", upper)
    buy_m = re.search(r"Buyer\s+GSTIN\s*:\s*([A-Z0-9]{15})", upper)
    if sup_m:
        ids.append(ExtractedId(id_type="GSTIN", value=sup_m.group(1), role="supplier"))
        primary_tax_id = sup_m.group(1)
    if buy_m:
        ids.append(ExtractedId(id_type="GSTIN", value=buy_m.group(1), role="buyer"))

    if not primary_tax_id:
        for pat, id_type in ((_GSTIN_LIKE_RE, "GSTIN"), (_CIN_RE, "CIN"), (_PAN_RE, "PAN")):
            m = pat.search(upper)
            if m:
                primary_tax_id = m.group(0)
                ids.append(ExtractedId(id_type=id_type, value=primary_tax_id, role="entity"))
                break

    dates = _DATE_RE.findall(raw_text)
    typed_dates = [TypedDate(date_type="other", value=d) for d in dates]

    printed_status: Optional[str] = None
    sm = re.search(r"Status\s*:\s*(Active|Cancelled|Suspended|Provisional)", raw_text, flags=re.IGNORECASE)
    if sm:
        printed_status = sm.group(1).upper()

    return DocumentExtraction(
        organization_name=org,
        legal_name=org or None,
        document_type=doc_label if doc_label in CANONICAL_TO_POLICY_LABEL.values() else "Other",
        important_dates=dates,
        typed_dates=typed_dates,
        tax_id=primary_tax_id,
        ids=ids,
        printed_status=printed_status,
    )


def _score_doc_fields(spec: SyntheticDocSpec, extracted_dict: dict, evidence: dict) -> DocFieldOutcome:
    pred_canonical = normalize_doc_type(extracted_dict.get("document_type"))
    doc_type_ok = pred_canonical == spec.doc_type

    org_checked = spec.expected_org is not None
    pred_org = resolve_organization_name(extracted_dict)
    org_ok = names_match(pred_org, spec.expected_org)[0] if org_checked and pred_org else False

    tax_checked = spec.expected_tax_id is not None
    pred_tax = resolve_primary_tax_id(extracted_dict, pred_canonical)
    tax_id_ok = _compact(pred_tax) == _compact(spec.expected_tax_id) if tax_checked else False

    date_checked = spec.expected_date is not None
    pred_dates = list(extracted_dict.get("important_dates") or []) + [
        td.get("value", "") for td in (extracted_dict.get("typed_dates") or []) if isinstance(td, dict)
    ]
    exp_date_c = _compact(spec.expected_date)
    date_ok = any(exp_date_c in _compact(d) for d in pred_dates) if date_checked else False

    status_checked = spec.expected_printed_status is not None
    pred_status = (extracted_dict.get("printed_status") or "").upper()
    status_ok = pred_status == (spec.expected_printed_status or "").upper() if status_checked else False

    ev_expected = 0
    ev_grounded = 0
    if spec.expected_org:
        ev_expected += 1
        if evidence.get("organization_name"):
            ev_grounded += 1
    if spec.expected_tax_id:
        ev_expected += 1
        if evidence.get("tax_id"):
            ev_grounded += 1
    if spec.expected_date:
        ev_expected += 1
        if evidence.get("important_dates"):
            ev_grounded += 1

    invoice_checked = spec.doc_type == "INVOICE" and spec.buyer_tax_id is not None
    invoice_buyer_isolated = (
        _compact(pred_tax) != _compact(spec.buyer_tax_id)
        if invoice_checked
        else False
    )

    return DocFieldOutcome(
        doc_type=spec.doc_type,
        doc_type_ok=doc_type_ok,
        org_checked=org_checked,
        org_ok=org_ok,
        tax_id_checked=tax_checked,
        tax_id_ok=tax_id_ok,
        date_checked=date_checked,
        date_ok=date_ok,
        status_checked=status_checked,
        status_ok=status_ok,
        evidence_expected=ev_expected,
        evidence_grounded=ev_grounded,
        invoice_checked=invoice_checked,
        invoice_buyer_isolated=invoice_buyer_isolated,
    )


def evaluate_case(
    case: SyntheticCase,
    mode: str,
    degradation: str,
    policy: dict,
    seed: int,
    work_dir: Path,
    sleep_ms: int = 0,
    ocr_cache: Optional[dict[tuple, dict]] = None,
) -> CaseOutcome:
    t_total_start = time.perf_counter()
    ocr_ms = llm_ms = grounding_ms = rules_ms = 0.0
    doc_payloads: list[dict] = []
    doc_outcomes: list[DocFieldOutcome] = []

    try:
        if mode == "rules":
            for idx, spec in enumerate(case.docs, start=1):
                ext = dict(spec.extracted)
                if degradation != "clean":
                    low_conf = 0.60 if degradation in ("blur", "low_res") else 0.74
                    ext["_ocr_stats"] = {
                        "source": "ocr",
                        "ocr_span_count": 4,
                        "avg_confidence": low_conf,
                        "min_confidence": low_conf - 0.05,
                        "lowest_span": None,
                    }
                doc_payloads.append({"id": idx, "doc_type": spec.doc_type, "extracted": ext})
        else:
            for idx, spec in enumerate(case.docs, start=1):
                cache_key = (
                    mode,
                    degradation,
                    spec.doc_type,
                    spec.title,
                    tuple(spec.lines),
                )
                if ocr_cache is not None and cache_key in ocr_cache:
                    cached = ocr_cache[cache_key]
                    ocr_ms += cached["ocr_ms"]
                    llm_ms += cached["llm_ms"]
                    grounding_ms += cached["grounding_ms"]
                    doc_payloads.append(
                        {"id": idx, "doc_type": cached["canonical"], "extracted": cached["stored"]}
                    )
                    doc_outcomes.append(
                        _score_doc_fields(spec, cached["stored"], cached["evidence"])
                    )
                    continue

                img = render_document_image(spec)
                deg_seed = (
                    int(
                        hashlib.md5(
                            f"{spec.title}|{'|'.join(spec.lines)}".encode("utf-8")
                        ).hexdigest()[:8],
                        16,
                    )
                    if ocr_cache is not None
                    else seed + idx
                )
                degraded_img, ext_suffix = apply_degradation(img, degradation, seed=deg_seed)
                img_path = work_dir / f"{case.case_id}_{degradation}_{idx}{ext_suffix}"
                render_dir = work_dir / f"{case.case_id}_{degradation}_{idx}_pages"
                degraded_img.save(img_path)

                t0 = time.perf_counter()
                parsed = parse_document(str(img_path), render_dir=render_dir)
                doc_ocr_ms = (time.perf_counter() - t0) * 1000.0
                ocr_ms += doc_ocr_ms

                doc_llm_ms = 0.0
                if mode == "full":
                    t1 = time.perf_counter()
                    extracted = extract_structured_data(parsed.raw_text)
                    doc_llm_ms = (time.perf_counter() - t1) * 1000.0
                    llm_ms += doc_llm_ms
                    if sleep_ms > 0:
                        time.sleep(sleep_ms / 1000.0)
                else:
                    extracted = _regex_baseline_extract(parsed.raw_text)

                t2 = time.perf_counter()
                evidence = build_field_evidence(extracted, parsed)
                doc_grounding_ms = (time.perf_counter() - t2) * 1000.0
                grounding_ms += doc_grounding_ms

                stored = extracted.model_dump()
                stored["_evidence"] = evidence
                stored["_ocr_stats"] = parsed.to_ocr_stats()

                canonical = normalize_doc_type(extracted.document_type)
                if ocr_cache is not None:
                    ocr_cache[cache_key] = {
                        "ocr_ms": doc_ocr_ms,
                        "llm_ms": doc_llm_ms,
                        "grounding_ms": doc_grounding_ms,
                        "canonical": canonical,
                        "stored": stored,
                        "evidence": evidence,
                    }

                doc_payloads.append({"id": idx, "doc_type": canonical, "extracted": stored})
                doc_outcomes.append(_score_doc_fields(spec, stored, evidence))

        t3 = time.perf_counter()
        result = evaluate_vendor_case(
            vendor_legal_name=case.vendor_legal_name,
            vendor_entity_type=case.vendor_entity_type,
            documents=doc_payloads,
            policy=policy,
            as_of=FIXED_AS_OF,
        )
        rules_ms = (time.perf_counter() - t3) * 1000.0
        total_ms = (time.perf_counter() - t_total_start) * 1000.0

        pred_flags = sorted({f.rule_id for f in result.flags})
        pred_set = set(pred_flags)
        return CaseOutcome(
            case_id=case.case_id,
            archetype=case.archetype,
            category=case.category,
            degradation=degradation,
            expected_verdict=case.expected_verdict,
            predicted_verdict=result.verdict,
            expected_flags=sorted(case.expected_flags),
            predicted_flags=pred_flags,
            missing_expected_flags=sorted(case.expected_flags - pred_set),
            hit_forbidden_flags=sorted(case.forbidden_flags & pred_set),
            has_prompt_injection=case.has_prompt_injection,
            score=result.score,
            ocr_ms=round(ocr_ms, 2),
            llm_ms=round(llm_ms, 2),
            grounding_ms=round(grounding_ms, 2),
            rules_ms=round(rules_ms, 2),
            total_ms=round(total_ms, 2),
            doc_outcomes=doc_outcomes,
        )
    except Exception as exc:
        return CaseOutcome(
            case_id=case.case_id,
            archetype=case.archetype,
            category=case.category,
            degradation=degradation,
            expected_verdict=case.expected_verdict,
            predicted_verdict=None,
            expected_flags=sorted(case.expected_flags),
            predicted_flags=[],
            missing_expected_flags=sorted(case.expected_flags),
            hit_forbidden_flags=[],
            has_prompt_injection=case.has_prompt_injection,
            score=None,
            total_ms=round((time.perf_counter() - t_total_start) * 1000.0, 2),
            error=f"{type(exc).__name__}: {exc}",
        )


def run_benchmark(
    mode: str,
    repeats: int,
    seed: int,
    degradations: list[str],
    sleep_ms: int = 0,
    save_images_dir: Optional[Path] = None,
    show_progress: bool = False,
) -> tuple[dict, list[CaseOutcome]]:
    policy = load_policy()
    cases = generate_benchmark_cases(repeats=repeats, seed=seed)
    outcomes: list[CaseOutcome] = []
    ocr_cache: Optional[dict[tuple, dict]] = {} if mode in ("ocr", "full") else None

    def _run_all(work_dir: Path) -> None:
        total_runs = len(degradations) * len(cases)
        done = 0
        for deg in degradations:
            for idx, case in enumerate(cases):
                t_case = time.perf_counter()
                outcome = evaluate_case(
                    case, mode, deg, policy, seed + idx, work_dir, sleep_ms, ocr_cache=ocr_cache
                )
                outcomes.append(outcome)
                done += 1
                if show_progress:
                    elapsed = time.perf_counter() - t_case
                    status = "ERR" if outcome.error else (outcome.predicted_verdict or "?")
                    print(
                        f"[{done}/{total_runs}] {deg:<8} {case.case_id:<38} "
                        f"-> {status:<15} ({elapsed:.1f}s)",
                        flush=True,
                    )

    if save_images_dir is not None:
        save_images_dir.mkdir(parents=True, exist_ok=True)
        _run_all(save_images_dir)
    else:
        with tempfile.TemporaryDirectory(prefix="ekyc_eval_") as tmp:
            _run_all(Path(tmp))

    summary = summarize_outcomes(outcomes)
    summary["meta"] = {
        "mode": mode,
        "policy_version": policy.get("policy_version"),
        "repeats": repeats,
        "seed": seed,
        "degradations": degradations,
        "evaluated_as_of": FIXED_AS_OF.isoformat(),
        "run_at_utc": datetime.now(timezone.utc).isoformat(),
    }
    return summary, outcomes



def main() -> int:
    parser = argparse.ArgumentParser(description="Synthetic evaluation harness for Vendor eKYC.")
    parser.add_argument("--mode", choices=("rules", "ocr", "full"), default="rules")
    parser.add_argument("--repeats", type=int, default=None, help="Repeats per archetype (default: 3 for rules, 1 for ocr/full).")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--degradations", type=str, default=None, help=f"Comma-separated subset of {DEGRADATION_MODES}.")
    parser.add_argument("--sleep-ms", type=int, default=0, help="Delay between Groq calls in --mode full.")
    parser.add_argument("--output", type=str, default=None, help="Output JSON report path.")
    parser.add_argument("--save-images", type=str, default=None, help="Keep generated images in this directory.")
    parser.add_argument("--max-far", type=float, default=None, help="Fail (exit 1) if FAR exceeds this threshold.")
    parser.add_argument("--max-frr", type=float, default=None, help="Fail (exit 1) if FRR exceeds this threshold.")
    args = parser.parse_args()

    repeats = args.repeats if args.repeats is not None else (3 if args.mode == "rules" else 1)
    if args.degradations:
        degradations = [d.strip() for d in args.degradations.split(",") if d.strip()]
    elif args.mode == "rules":
        degradations = ["clean"]
    elif args.mode == "ocr":
        degradations = list(DEGRADATION_MODES)
    else:
        degradations = ["clean", "blur"]

    output_path = Path(args.output or f"eval/reports/latest_{args.mode}.json")
    output_path.parent.mkdir(parents=True, exist_ok=True)
    save_dir = Path(args.save_images) if args.save_images else None

    summary, _ = run_benchmark(
        mode=args.mode,
        repeats=repeats,
        seed=args.seed,
        degradations=degradations,
        sleep_ms=args.sleep_ms,
        save_images_dir=save_dir,
        show_progress=True,
    )
    output_path.write_text(json.dumps(summary, indent=2), encoding="utf-8")
    print(format_report(args.mode, summary))
    print(f"\nSaved report -> {output_path}")

    ov = summary["overall"]
    if args.max_far is not None and ov["false_approval_rate"] is not None and ov["false_approval_rate"] > args.max_far:
        print(f"FAIL: FAR {ov['false_approval_rate']} exceeded --max-far {args.max_far}", file=sys.stderr)
        return 1
    if args.max_frr is not None and ov["false_rejection_rate"] is not None and ov["false_rejection_rate"] > args.max_frr:
        print(f"FAIL: FRR {ov['false_rejection_rate']} exceeded --max-frr {args.max_frr}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
