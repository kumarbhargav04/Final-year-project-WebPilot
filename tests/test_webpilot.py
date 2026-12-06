"""Tests for WebPilot AI planning, extraction, deduplication, export, API, and live Playwright flow."""

from __future__ import annotations

import io
import json
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from webpilot.agent.dedup import deduplicate_and_validate
from webpilot.agent.extractor import extract_records_from_observation
from webpilot.agent.planner import generate_task_plan
from webpilot.browser.perception import PageObservation
from webpilot.export.exporter import export_task_csv, export_task_json, export_task_xlsx
from webpilot.llm.provider import MultimodalLLMClient
from webpilot.models import (
    EvidenceItem,
    ExtractedRecord,
    ProvenanceType,
    SchemaColumn,
    TaskDocument,
    TaskStatus,
    ValidationStatus,
)
from webpilot.server import app
from webpilot.storage.db import TaskStore


@pytest.mark.asyncio
async def test_dynamic_plan_adapts_to_task_domain() -> None:
    llm = MultimodalLLMClient("local")
    company_plan = await generate_task_plan(
        "Research AI companies and collect their services and locations",
        target_url=None,
        form_data={},
        max_pages=3,
        llm=llm,
    )
    product_plan = await generate_task_plan(
        "Compare laptop products and prices across pages",
        target_url="https://store.example.com",
        form_data={},
        max_pages=2,
        llm=llm,
    )
    form_plan = await generate_task_plan(
        "Fill out and submit the intake form",
        target_url="https://form.example.com",
        form_data={"full_name": "Alex", "email": "alex@example.com"},
        max_pages=1,
        llm=llm,
    )

    assert company_plan.task_type == "company_research"
    assert company_plan.starting_url.startswith("https://www.google.com/search?q=")
    assert product_plan.task_type == "product_research"
    assert form_plan.task_type == "form_execution"

    assert [s.title for s in company_plan.execution_plan] != [s.title for s in form_plan.execution_plan]
    assert [c.key for c in company_plan.output_schema] != [c.key for c in product_plan.output_schema]


@pytest.mark.asyncio
async def test_grounded_extraction_and_deduplication() -> None:
    schema = [
        SchemaColumn(key="company_name", label="Company Name", required=True),
        SchemaColumn(key="location", label="Location"),
        SchemaColumn(key="services", label="Services"),
        SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
    ]
    obs_p1 = PageObservation(
        url="https://dir.example.com?page=1",
        website="dir.example.com",
        title="AI Directory - Page 1",
        dom_data={"total_dom_elements": 40, "body_text_excerpt": "Directory"},
        a11y_snapshot="- heading 'AI Directory'",
        a11y_nodes_count=1,
        screenshot_bytes=b"",
        screenshot_b64="",
        annotated_screenshot_b64="",
        dom_hash="abc",
        cards=[
            {
                "title": "NordicVector Systems",
                "lines": ["NordicVector Systems", "Location: Stockholm, Sweden", "Services: RAG Pipelines"],
                "text": "NordicVector Systems Location: Stockholm, Sweden Services: RAG Pipelines",
                "links": [],
                "data_fields": {},
            },
            {
                "title": "StrataSynth AI",
                "lines": ["StrataSynth AI", "Services: Synthetic Data"],
                "text": "StrataSynth AI Services: Synthetic Data",
                "links": [],
                "data_fields": {},
            },
        ],
    )
    obs_p2 = PageObservation(
        url="https://dir.example.com?page=2",
        website="dir.example.com",
        title="AI Directory - Page 2",
        dom_data={"total_dom_elements": 30, "body_text_excerpt": "Directory"},
        a11y_snapshot="- heading 'AI Directory'",
        a11y_nodes_count=1,
        screenshot_bytes=b"",
        screenshot_b64="",
        annotated_screenshot_b64="",
        dom_hash="def",
        cards=[
            {
                "title": "NordicVector Systems Inc.",
                "lines": ["NordicVector Systems Inc.", "Location: Stockholm, Sweden", "Services: RAG Pipelines"],
                "text": "NordicVector Systems Inc. Location: Stockholm, Sweden Services: RAG Pipelines",
                "links": [],
                "data_fields": {},
            }
        ],
    )

    llm = MultimodalLLMClient("local")
    r1, schema = await extract_records_from_observation("Research AI companies", obs_p1, schema, llm)
    r2, schema = await extract_records_from_observation("Research AI companies", obs_p2, schema, llm)

    kept, dedup_sum, val_sum = deduplicate_and_validate(r1 + r2, schema)
    assert dedup_sum.total_raw_records == 3
    assert dedup_sum.unique_records == 2
    assert dedup_sum.duplicates_removed == 1
    assert len(kept[0].evidence) == 2  # merged evidence from both pages
    assert val_sum.needs_validation_count >= 1  # StrataSynth missing location


@pytest.mark.asyncio
async def test_article_section_extraction() -> None:
    schema = [
        SchemaColumn(key="topic", label="Topic / Title", required=True),
        SchemaColumn(key="extracted_information", label="Extracted Information", required=True),
        SchemaColumn(key="relevant_details", label="Relevant Details"),
        SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
    ]
    obs = PageObservation(
        url="https://en.wikipedia.org/wiki/Superintelligence",
        website="en.wikipedia.org",
        title="Superintelligence - Wikipedia",
        dom_data={
            "total_dom_elements": 100,
            "body_text_excerpt": "A superintelligence is a hypothetical agent...",
            "sections": [
                {
                    "heading": "Superintelligence",
                    "summary": "A superintelligence is a hypothetical agent that possesses intelligence far surpassing that of the brightest and most gifted human minds.",
                    "details": "Nick Bostrom defines superintelligence as any intellect that greatly exceeds human cognitive performance.",
                }
            ],
        },
        a11y_snapshot="- heading 'Superintelligence'",
        a11y_nodes_count=1,
        screenshot_bytes=b"",
        screenshot_b64="",
        annotated_screenshot_b64="",
        dom_hash="wiki1",
    )
    llm = MultimodalLLMClient("local")
    recs, _ = await extract_records_from_observation("super intelligence", obs, schema, llm)
    assert len(recs) == 1
    assert recs[0].fields["topic"] == "Superintelligence"
    assert "hypothetical agent" in recs[0].fields["extracted_information"]
    assert recs[0].validation_status == ValidationStatus.VALID


def test_exports_and_single_source_of_truth(tmp_path: Path) -> None:
    doc = TaskDocument(
        user_instruction="Extract products",
        status=TaskStatus.COMPLETED,
        output_schema=[
            SchemaColumn(key="product_name", label="Product Name", required=True),
            SchemaColumn(key="price", label="Price"),
            SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
        ],
        records=[
            ExtractedRecord(
                fields={"product_name": "AeroBook M4", "price": "$1,249", "source_url": "https://example.com/p1"},
                field_provenance={"product_name": ProvenanceType.DIRECTLY_EXTRACTED},
                source_website="example.com",
                source_url="https://example.com/p1",
                page_title="Catalog",
                evidence=[EvidenceItem(source_website="example.com", source_url="https://example.com/p1", extracted_evidence="AeroBook M4 $1,249")],
                validation_status=ValidationStatus.VALID,
            )
        ],
    ).recompute_metrics()

    store = TaskStore(tmp_path / "test.db")
    store.save_task(doc)
    loaded = store.get_task(doc.task_id)
    assert loaded is not None
    assert loaded.records[0].fields["product_name"] == "AeroBook M4"

    json_bytes = export_task_json(loaded)
    parsed = json.loads(json_bytes.decode("utf-8"))
    assert parsed["records"][0]["fields"]["product_name"] == "AeroBook M4"

    csv_text = export_task_csv(loaded).decode("utf-8-sig")
    assert "AeroBook M4" in csv_text
    assert "https://example.com/p1" in csv_text

    xlsx_bytes = export_task_xlsx(loaded)
    with zipfile.ZipFile(io.BytesIO(xlsx_bytes), "r") as zf:
        names = zf.namelist()
        assert "xl/workbook.xml" in names
        assert "xl/worksheets/sheet1.xml" in names
        sheet_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        assert "AeroBook M4" in sheet_xml


def test_fastapi_endpoints_and_sandbox_routes() -> None:
    client = TestClient(app)

    health = client.get("/api/health")
    assert health.status_code == 200
    assert health.json()["status"] == "ok"

    root = client.get("/")
    assert root.status_code == 200
    assert "WebPilot AI" in root.text

    comp = client.get("/sandbox/companies?page=1")
    assert comp.status_code == 200
    assert "AetherCompute Labs" in comp.text
    assert "cookie-consent-banner" in comp.text

    prod = client.get("/sandbox/products?page=1")
    assert prod.status_code == 200
    assert "ThinkStation Vision Pro 16" in prod.text

    form = client.get("/sandbox/form")
    assert form.status_code == 200
    assert "Authorized Research Intake Form" in form.text
