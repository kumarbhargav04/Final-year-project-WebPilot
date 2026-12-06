"""Grounded structured record extraction from DOM, Accessibility Tree, and Visual Multimodal LLMs."""

from __future__ import annotations

import json
import re
from typing import Any

from webpilot.browser.perception import PageObservation
from webpilot.llm.provider import MultimodalLLMClient
from webpilot.models import (
    EvidenceItem,
    ExtractedRecord,
    ProvenanceType,
    SchemaColumn,
    ValidationStatus,
    utc_now_iso,
)


def _slug_key(label: str) -> str:
    slug = re.sub(r"[^a-z0-9]+", "_", label.lower()).strip("_")
    return slug or "field"


def _infer_field_map_from_text(lines: list[str], full_text: str, title: str, links: list[dict[str, str]], data_fields: dict[str, str], schema: list[SchemaColumn], source_url: str) -> tuple[dict[str, Any], dict[str, ProvenanceType]]:
    """Map card/list DOM content into schema fields without fabricating missing data."""
    fields: dict[str, Any] = {}
    provenance: dict[str, ProvenanceType] = {}

    # 1. Start with explicit data-field attributes if page provides them
    for k, v in data_fields.items():
        if v:
            fields[_slug_key(k)] = v
            provenance[_slug_key(k)] = ProvenanceType.DIRECTLY_EXTRACTED

    # 2. Extract Key: Value pairs from card lines
    kv_pairs: dict[str, str] = {}
    remaining_lines: list[str] = []
    for line in lines:
        if ":" in line and len(line.split(":", 1)[0]) <= 28:
            k_part, v_part = line.split(":", 1)
            k_slug = _slug_key(k_part)
            v_clean = v_part.strip()
            if v_clean:
                kv_pairs[k_slug] = v_clean
                continue
        remaining_lines.append(line)

    price_match = re.search(r"(?:[$€£₹]\s?\d[\d,]*(?:\.\d{1,2})?|\d[\d,]*(?:\.\d{1,2})?\s?(?:USD|EUR|INR))", full_text)
    loc_match = re.search(r"\b(?:San Francisco|New York|London|Bengaluru|Bangalore|Austin|Seattle|Berlin|Toronto|Remote|Hybrid|USA|UK|India|Germany|CA|NY|TX)\b[^|\n]{0,30}", full_text, re.IGNORECASE)
    primary_link = next((l["href"] for l in links if l.get("href") and l["href"].startswith("http")), "")

    for col in schema:
        k = col.key
        if k == "source_url":
            fields[k] = source_url
            provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
            continue

        if k in fields:
            continue

        if k in kv_pairs:
            fields[k] = kv_pairs[k]
            provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
            continue

        # Semantic matching against common dynamic schema keys
        if k in {"company_name", "product_name", "job_title", "topic", "name", "title"}:
            val = title or (remaining_lines[0] if remaining_lines else "")
            if val:
                fields[k] = val
                provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
        elif k in {"website", "product_url", "application_url", "url"}:
            if primary_link:
                fields[k] = primary_link
                provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
        elif k == "price" and price_match:
            fields[k] = price_match.group(0).strip()
            provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
        elif k == "location":
            if "location" in kv_pairs:
                fields[k] = kv_pairs["location"]
                provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
            elif loc_match:
                fields[k] = loc_match.group(0).strip(" ,.-")
                provenance[k] = ProvenanceType.INFERRED
        elif k in {"services", "features", "extracted_information", "description", "relevant_details"}:
            detail_lines = [ln for ln in remaining_lines if ln != title]
            if detail_lines:
                fields[k] = " | ".join(detail_lines[:3])[:260]
                provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
        elif k in {"brand", "company"}:
            for candidate_k in ("brand", "company", "organization", "employer", "vendor"):
                if candidate_k in kv_pairs:
                    fields[k] = kv_pairs[candidate_k]
                    provenance[k] = ProvenanceType.DIRECTLY_EXTRACTED
                    break

    # Include any extra explicit key-value pairs discovered on the page so dynamic schemas adapt
    for k_slug, v_val in kv_pairs.items():
        if k_slug not in fields:
            fields[k_slug] = v_val
            provenance[k_slug] = ProvenanceType.DIRECTLY_EXTRACTED

    return fields, provenance


def _finalize_record_validation(
    record: ExtractedRecord,
    schema: list[SchemaColumn],
) -> ExtractedRecord:
    missing: list[str] = []
    notes: list[str] = []
    for col in schema:
        val = record.fields.get(col.key)
        if val is None or (isinstance(val, str) and not val.strip()) or (isinstance(val, list) and len(val) == 0):
            record.field_provenance[col.key] = ProvenanceType.MISSING
            if col.required:
                missing.append(col.label)
            else:
                missing.append(col.label)
        elif col.key not in record.field_provenance:
            record.field_provenance[col.key] = ProvenanceType.DIRECTLY_EXTRACTED

    required_missing = [
        col.label for col in schema
        if col.required and (not str(record.fields.get(col.key, "")).strip())
    ]

    if required_missing:
        record.validation_status = ValidationStatus.MISSING_INFO
        notes.append(f"Missing required field(s): {', '.join(required_missing)}")
    elif missing:
        record.validation_status = ValidationStatus.NEEDS_VALIDATION
        notes.append(f"Optional field(s) not present on source page: {', '.join(missing)}")
    elif any(p == ProvenanceType.INFERRED for p in record.field_provenance.values()):
        record.validation_status = ValidationStatus.NEEDS_VALIDATION
        notes.append("Contains inferred field(s) derived from page text.")
    else:
        record.validation_status = ValidationStatus.VALID

    record.missing_fields = missing
    record.validation_notes = notes
    return record


async def extract_records_from_observation(
    instruction: str,
    obs: PageObservation,
    schema: list[SchemaColumn],
    llm: MultimodalLLMClient,
) -> tuple[list[ExtractedRecord], list[SchemaColumn]]:
    """Extract grounded structured records from the live PageObservation."""
    now = utc_now_iso()
    records: list[ExtractedRecord] = []
    updated_schema = list(schema)

    # 1. Try Multimodal LLM extraction when remote LLM is enabled
    if llm.is_remote_enabled:
        system_prompt = (
            "You are WebPilot AI's Structured Information Extractor. "
            "Extract ONLY facts directly observed in the provided screenshot, DOM tables, cards, and page text. "
            "NEVER invent, hallucinate, or guess records or values. If no relevant records are visible, return an empty records array.\n"
            "Return strict JSON with:\n"
            "- schema_columns: optional refined list of {key, label, data_type, required} fitting the page data\n"
            "- records: array of objects, each having:\n"
            "  - fields: dict mapping schema keys to extracted values (omit or set null if absent)\n"
            "  - field_provenance: dict mapping each key to 'directly_extracted' or 'inferred' or 'missing'\n"
            "  - evidence_snippet: exact verbatim quote from the page supporting this record"
        )
        user_prompt = json.dumps({
            "instruction": instruction,
            "source_url": obs.url,
            "page_title": obs.title,
            "current_schema": [c.model_dump() for c in schema],
            "tables": obs.tables[:4],
            "cards": obs.cards[:25],
            "body_text_excerpt": obs.dom_data.get("body_text_excerpt", "")[:4500],
        })
        try:
            res = await llm.complete_json(
                system_prompt,
                user_prompt,
                image_b64=obs.screenshot_b64,
                image_mime="image/png",
                temperature=0.0,
            )
            if isinstance(res.get("schema_columns"), list) and res["schema_columns"]:
                new_cols = []
                for i, c in enumerate(res["schema_columns"]):
                    if isinstance(c, dict) and c.get("key"):
                        dt = c.get("data_type", "text")
                        new_cols.append(SchemaColumn(
                            key=_slug_key(str(c["key"])),
                            label=str(c.get("label", c["key"])),
                            data_type=dt if dt in {"text", "url", "number", "list", "badge"} else "text",
                            required=bool(c.get("required", False)),
                        ))
                if new_cols:
                    if not any(c.key == "source_url" for c in new_cols):
                        new_cols.append(SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True))
                    updated_schema = new_cols

            for item in res.get("records") or []:
                if not isinstance(item, dict):
                    continue
                raw_fields = dict(item.get("fields") or {})
                raw_fields["source_url"] = obs.url
                prov_map: dict[str, ProvenanceType] = {}
                for k, v in (item.get("field_provenance") or {}).items():
                    if v in {p.value for p in ProvenanceType}:
                        prov_map[k] = ProvenanceType(v)
                prov_map["source_url"] = ProvenanceType.DIRECTLY_EXTRACTED
                snippet = str(item.get("evidence_snippet") or "")[:400] or json.dumps(raw_fields)[:300]
                rec = ExtractedRecord(
                    fields=raw_fields,
                    field_provenance=prov_map,
                    source_website=obs.website,
                    source_url=obs.url,
                    page_title=obs.title,
                    evidence=[
                        EvidenceItem(
                            source_website=obs.website,
                            source_url=obs.url,
                            page_title=obs.title,
                            extracted_evidence=snippet,
                            extraction_timestamp=now,
                            provenance=ProvenanceType.DIRECTLY_EXTRACTED,
                        )
                    ],
                    extraction_timestamp=now,
                )
                records.append(_finalize_record_validation(rec, updated_schema))
            if records:
                return records, updated_schema
        except Exception:
            pass

    # 2. Grounded DOM Table extraction
    for tbl in obs.tables:
        headers = tbl.get("headers") or []
        rows = tbl.get("rows") or []
        if not rows:
            continue

        # Dynamically adapt schema if table headers are informative
        if headers and len(headers) >= 2:
            table_cols = [
                SchemaColumn(
                    key=_slug_key(h),
                    label=h,
                    data_type="url" if "url" in h.lower() or "website" in h.lower() else "text",
                    required=(idx == 0),
                )
                for idx, h in enumerate(headers)
            ]
            if not any(c.key == "source_url" for c in table_cols):
                table_cols.append(SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True))
            updated_schema = table_cols

        for row in rows:
            fields: dict[str, Any] = {}
            provenance: dict[str, ProvenanceType] = {}
            evidence_parts: list[str] = []
            for idx, cell in enumerate(row):
                col_key = updated_schema[idx].key if idx < len(updated_schema) else f"column_{idx + 1}"
                val = cell.get("href") if (updated_schema[idx].data_type == "url" and cell.get("href")) else cell.get("text", "")
                if not val:
                    val = cell.get("text", "")
                if val:
                    fields[col_key] = val
                    provenance[col_key] = ProvenanceType.DIRECTLY_EXTRACTED
                    evidence_parts.append(f"{updated_schema[idx].label if idx < len(updated_schema) else col_key}: {cell.get('text', '')}")
            fields["source_url"] = obs.url
            provenance["source_url"] = ProvenanceType.DIRECTLY_EXTRACTED

            if any(v for k, v in fields.items() if k != "source_url"):
                rec = ExtractedRecord(
                    fields=fields,
                    field_provenance=provenance,
                    source_website=obs.website,
                    source_url=obs.url,
                    page_title=obs.title,
                    evidence=[
                        EvidenceItem(
                            source_website=obs.website,
                            source_url=obs.url,
                            page_title=obs.title,
                            extracted_evidence=" | ".join(evidence_parts)[:400],
                            extraction_timestamp=now,
                            provenance=ProvenanceType.DIRECTLY_EXTRACTED,
                        )
                    ],
                    extraction_timestamp=now,
                )
                records.append(_finalize_record_validation(rec, updated_schema))

    if records:
        return records, updated_schema

    # 3. Grounded DOM Card / List / Article extraction
    discovered_extra_keys: list[str] = []
    for card in obs.cards:
        title = card.get("title") or ""
        text = card.get("text") or ""
        if len(text) < 15:
            continue
        fields, prov = _infer_field_map_from_text(
            lines=card.get("lines") or [],
            full_text=text,
            title=title,
            links=card.get("links") or [],
            data_fields=card.get("data_fields") or {},
            schema=updated_schema,
            source_url=obs.url,
        )
        for k in fields:
            if not any(c.key == k for c in updated_schema) and k not in discovered_extra_keys:
                discovered_extra_keys.append(k)

        non_source_vals = [v for k, v in fields.items() if k != "source_url" and str(v).strip()]
        if not non_source_vals:
            continue

        rec = ExtractedRecord(
            fields=fields,
            field_provenance=prov,
            source_website=obs.website,
            source_url=obs.url,
            page_title=obs.title,
            evidence=[
                EvidenceItem(
                    source_website=obs.website,
                    source_url=obs.url,
                    page_title=obs.title,
                    extracted_evidence=text[:400],
                    extraction_timestamp=now,
                    provenance=ProvenanceType.DIRECTLY_EXTRACTED,
                )
            ],
            extraction_timestamp=now,
        )
        records.append(rec)

    # Expand schema with any genuine extra fields discovered on the page (e.g. price, rating, category)
    for extra_key in discovered_extra_keys[:5]:
        updated_schema.insert(
            max(0, len(updated_schema) - 1),
            SchemaColumn(
                key=extra_key,
                label=extra_key.replace("_", " ").title(),
                data_type="url" if "url" in extra_key or "website" in extra_key else "text",
                required=False,
            ),
        )

    records = [_finalize_record_validation(r, updated_schema) for r in records]
    if records:
        return records, updated_schema

    # 4. Grounded Article / Section extraction (when page is prose/encyclopedia rather than cards/tables)
    for sec in obs.dom_data.get("sections") or []:
        heading = str(sec.get("heading") or "").strip()
        summary = str(sec.get("summary") or "").strip()
        details = str(sec.get("details") or "").strip()
        if not summary:
            continue

        fields: dict[str, Any] = {}
        prov: dict[str, ProvenanceType] = {}
        for col in updated_schema:
            if col.key in {"topic", "title", "name", "company_name", "product_name", "job_title"}:
                fields[col.key] = heading or obs.title
                prov[col.key] = ProvenanceType.DIRECTLY_EXTRACTED
            elif col.key in {"extracted_information", "description", "services", "features"}:
                fields[col.key] = summary
                prov[col.key] = ProvenanceType.DIRECTLY_EXTRACTED
            elif col.key in {"relevant_details"} and details:
                fields[col.key] = details
                prov[col.key] = ProvenanceType.DIRECTLY_EXTRACTED
            elif col.key == "source_url":
                fields[col.key] = obs.url
                prov[col.key] = ProvenanceType.DIRECTLY_EXTRACTED

        rec = ExtractedRecord(
            fields=fields,
            field_provenance=prov,
            source_website=obs.website,
            source_url=obs.url,
            page_title=obs.title,
            evidence=[
                EvidenceItem(
                    source_website=obs.website,
                    source_url=obs.url,
                    page_title=obs.title,
                    extracted_evidence=(f"{heading}: {summary}")[:400],
                    extraction_timestamp=now,
                    provenance=ProvenanceType.DIRECTLY_EXTRACTED,
                )
            ],
            extraction_timestamp=now,
        )
        records.append(_finalize_record_validation(rec, updated_schema))

    return records, updated_schema
