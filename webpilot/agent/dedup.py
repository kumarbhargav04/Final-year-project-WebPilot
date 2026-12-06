"""Record deduplication and validation engine."""

from __future__ import annotations

import re
from typing import Optional

from webpilot.models import (
    DeduplicationGroup,
    DeduplicationSummary,
    ExtractedRecord,
    ProvenanceType,
    SchemaColumn,
    ValidationStatus,
    ValidationSummary,
)


def _norm_text(val: object) -> str:
    s = str(val or "").lower().strip()
    s = re.sub(r"https?://(www\.)?", "", s)
    s = re.sub(r"\b(inc|llc|ltd|corp|co|pvt|gmbh)\b\.?", "", s)
    s = re.sub(r"[^a-z0-9]+", " ", s)
    return " ".join(s.split())


def _primary_identity(rec: ExtractedRecord, schema: list[SchemaColumn]) -> str:
    candidate_keys = [
        "company_name",
        "product_name",
        "job_title",
        "topic",
        "name",
        "title",
    ]
    if schema:
        candidate_keys = [schema[0].key] + [k for k in candidate_keys if k != schema[0].key]

    primary_val = ""
    for k in candidate_keys:
        if rec.fields.get(k):
            primary_val = _norm_text(rec.fields[k])
            if primary_val:
                break

    if not primary_val:
        # Fall back to concatenation of non-source_url fields
        parts = [_norm_text(v) for k, v in sorted(rec.fields.items()) if k != "source_url" and v]
        primary_val = "|".join(parts)[:180]

    # Include secondary url/company discriminator for jobs or products with same title
    secondary = ""
    for sec_key in ("company", "brand", "website", "product_url", "application_url"):
        if rec.fields.get(sec_key):
            secondary = _norm_text(rec.fields[sec_key])
            if secondary:
                break

    return f"{primary_val}::{secondary}" if secondary else primary_val


def _token_similarity(a: str, b: str) -> float:
    ta = set(a.split())
    tb = set(b.split())
    if not ta or not tb:
        return 0.0
    return len(ta & tb) / len(ta | tb)


def deduplicate_and_validate(
    raw_records: list[ExtractedRecord],
    schema: list[SchemaColumn],
) -> tuple[list[ExtractedRecord], DeduplicationSummary, ValidationSummary]:
    """Deduplicate raw extracted records and compute validation summary."""
    if not raw_records:
        return (
            [],
            DeduplicationSummary(total_raw_records=0, unique_records=0, duplicates_removed=0),
            ValidationSummary(total_checked=0),
        )

    kept: list[ExtractedRecord] = []
    kept_keys: list[str] = []
    groups_map: dict[str, list[str]] = {}
    group_reasons: dict[str, str] = {}
    duplicates_removed = 0

    for raw in raw_records:
        rec = raw.model_copy(deep=True)
        ident = _primary_identity(rec, schema)
        matched_idx: Optional[int] = None
        match_reason = ""

        if ident:
            for idx, existing_key in enumerate(kept_keys):
                if ident == existing_key:
                    matched_idx = idx
                    match_reason = f"Exact normalized key match ({ident.split('::')[0][:40]})"
                    break
                p1 = ident.split("::")[0]
                p2 = existing_key.split("::")[0]
                if p1 and p2 and _token_similarity(p1, p2) >= 0.9:
                    # Only merge fuzzy title match if secondary keys don't conflict
                    s1 = ident.split("::")[1] if "::" in ident else ""
                    s2 = existing_key.split("::")[1] if "::" in existing_key else ""
                    if not s1 or not s2 or s1 == s2:
                        matched_idx = idx
                        match_reason = f"High token similarity ({p1[:35]} ~ {p2[:35]})"
                        break

        if matched_idx is not None:
            canonical = kept[matched_idx]
            duplicates_removed += 1
            rec.is_duplicate = True
            rec.duplicate_of = canonical.record_id
            groups_map.setdefault(canonical.record_id, []).append(rec.record_id)
            group_reasons[canonical.record_id] = match_reason

            # Enrich canonical record with any missing non-empty fields or additional evidence
            for k, v in rec.fields.items():
                if v and not canonical.fields.get(k):
                    canonical.fields[k] = v
                    canonical.field_provenance[k] = rec.field_provenance.get(k, ProvenanceType.DIRECTLY_EXTRACTED)
            existing_ev = {(e.source_url, e.extracted_evidence) for e in canonical.evidence}
            for ev in rec.evidence:
                if (ev.source_url, ev.extracted_evidence) not in existing_ev:
                    canonical.evidence.append(ev)
                    existing_ev.add((ev.source_url, ev.extracted_evidence))
        else:
            rec.is_duplicate = False
            rec.duplicate_of = None
            kept.append(rec)
            kept_keys.append(ident)

    # Re-evaluate validation status on canonical records
    valid_count = 0
    verified_count = 0
    needs_val_count = 0
    missing_count = 0
    issues: list[str] = []

    for rec in kept:
        missing: list[str] = []
        required_missing: list[str] = []
        for col in schema:
            val = rec.fields.get(col.key)
            if val is None or (isinstance(val, str) and not val.strip()):
                rec.field_provenance[col.key] = ProvenanceType.MISSING
                missing.append(col.label)
                if col.required:
                    required_missing.append(col.label)

        rec.missing_fields = missing
        if rec.validation_status == ValidationStatus.VERIFIED:
            verified_count += 1
        elif required_missing:
            rec.validation_status = ValidationStatus.MISSING_INFO
            missing_count += 1
            issues.append(f"Record {rec.record_id} missing required: {', '.join(required_missing)}")
        elif missing or any(p == ProvenanceType.INFERRED for p in rec.field_provenance.values()):
            rec.validation_status = ValidationStatus.NEEDS_VALIDATION
            needs_val_count += 1
        else:
            rec.validation_status = ValidationStatus.VALID
            valid_count += 1

    groups = [
        DeduplicationGroup(
            kept_record_id=kid,
            removed_record_ids=rids,
            match_reason=group_reasons.get(kid, "Duplicate record"),
        )
        for kid, rids in groups_map.items()
    ]

    dedup_summary = DeduplicationSummary(
        total_raw_records=len(raw_records),
        unique_records=len(kept),
        duplicates_removed=duplicates_removed,
        groups=groups,
    )
    val_summary = ValidationSummary(
        total_checked=len(kept),
        valid_count=valid_count,
        verified_count=verified_count,
        needs_validation_count=needs_val_count,
        missing_info_count=missing_count,
        issues=issues[:20],
    )
    return kept, dedup_summary, val_summary
