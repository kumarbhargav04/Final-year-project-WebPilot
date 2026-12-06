"""End-to-end live Playwright + FastAPI verification across research, pagination, cookie banners, deduplication, exports, and authorized forms."""

from __future__ import annotations

import asyncio
import io
import threading
import time
import zipfile

import httpx
import pytest
import uvicorn

from webpilot.server import app


class _ServerThread:
    def __init__(self, port: int = 18089) -> None:
        self.port = port
        self.config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="warning")
        self.server = uvicorn.Server(self.config)
        self.thread = threading.Thread(target=self.server.run, daemon=True)

    def __enter__(self) -> str:
        self.thread.start()
        base_url = f"http://127.0.0.1:{self.port}"
        for _ in range(50):
            try:
                r = httpx.get(f"{base_url}/api/health", timeout=1.0)
                if r.status_code == 200:
                    return base_url
            except Exception:
                time.sleep(0.15)
        raise RuntimeError("Test server failed to start")

    def __exit__(self, *args) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5.0)


@pytest.mark.asyncio
async def test_e2e_live_playwright_workflows() -> None:
    with _ServerThread(port=18089) as base_url:
        async with httpx.AsyncClient(base_url=base_url, timeout=30.0) as client:
            # 1. Paginated Companies + Cookie Banner + Deduplication
            r1 = await client.post(
                "/api/tasks",
                json={
                    "instruction": "Research AI companies, collect their services and locations across pages, and remove duplicates.",
                    "target_url": f"{base_url}/sandbox/companies?page=1",
                    "max_pages": 4,
                    "max_steps": 16,
                    "cookie_policy": "reject",
                    "headless": True,
                    "llm_provider": "local",
                },
            )
            assert r1.status_code == 200
            t1_id = r1.json()["task_id"]

            doc1 = None
            for _ in range(60):
                await asyncio.sleep(0.5)
                res = await client.get(f"/api/tasks/{t1_id}")
                doc1 = res.json()
                if doc1["status"] in {"Completed", "Failed", "Cancelled"}:
                    break

            assert doc1 is not None
            assert doc1["status"] == "Completed", f"Task 1 failed: {doc1.get('errors')}"
            assert doc1["metrics"]["websites_visited"] == 3
            assert doc1["metrics"]["records_extracted"] == 8
            assert doc1["metrics"]["unique_records"] == 7
            assert doc1["metrics"]["duplicates_removed"] == 1
            assert doc1["browser"]["last_screenshot_b64"]
            assert doc1["browser"]["last_annotated_screenshot_b64"]
            assert doc1["browser"]["a11y_snapshot_excerpt"]

            # Verify exports match single validated JSON
            csv_r = await client.get(f"/api/tasks/{t1_id}/export/csv")
            assert csv_r.status_code == 200
            assert "AetherCompute Labs" in csv_r.text

            xlsx_r = await client.get(f"/api/tasks/{t1_id}/export/xlsx")
            assert xlsx_r.status_code == 200
            with zipfile.ZipFile(io.BytesIO(xlsx_r.content), "r") as zf:
                assert "xl/worksheets/sheet1.xml" in zf.namelist()

            # 2. Product Table Catalog + Pagination
            r2 = await client.post(
                "/api/tasks",
                json={
                    "instruction": "Extract product listings, prices, and features across catalog pages.",
                    "target_url": f"{base_url}/sandbox/products?page=1",
                    "max_pages": 3,
                    "max_steps": 12,
                    "headless": True,
                    "llm_provider": "local",
                },
            )
            assert r2.status_code == 200
            t2_id = r2.json()["task_id"]

            doc2 = None
            for _ in range(50):
                await asyncio.sleep(0.5)
                doc2 = (await client.get(f"/api/tasks/{t2_id}")).json()
                if doc2["status"] in {"Completed", "Failed", "Cancelled"}:
                    break

            assert doc2 is not None
            assert doc2["status"] == "Completed", f"Task 2 failed: {doc2.get('errors')}"
            assert doc2["metrics"]["websites_visited"] == 2
            assert doc2["metrics"]["unique_records"] == 3
            assert doc2["metrics"]["duplicates_removed"] == 1

            # 3. Authorized Form Filling + Human Approval Gate
            r3 = await client.post(
                "/api/tasks",
                json={
                    "instruction": "Fill out and submit the authorized research intake form.",
                    "target_url": f"{base_url}/sandbox/form",
                    "max_pages": 1,
                    "max_steps": 10,
                    "headless": True,
                    "require_form_approval": True,
                    "form_data": {
                        "full_name": "Dr. Maya Patel",
                        "email": "maya.patel@example.org",
                        "organization": "Open Research Lab",
                        "research_topic": "Multimodal Browser Automation",
                    },
                    "llm_provider": "local",
                },
            )
            assert r3.status_code == 200
            t3_id = r3.json()["task_id"]

            approved_sent = False
            doc3 = None
            for _ in range(50):
                await asyncio.sleep(0.5)
                doc3 = (await client.get(f"/api/tasks/{t3_id}")).json()
                if doc3["status"] == "Requires Human Verification" and not approved_sent:
                    app_r = await client.post(f"/api/tasks/{t3_id}/approve", json={"approved": True})
                    assert app_r.status_code == 200
                    approved_sent = True
                if doc3["status"] in {"Completed", "Failed", "Cancelled"}:
                    break

            assert approved_sent, "Expected form submission approval pause"
            assert doc3 is not None
            assert doc3["status"] == "Completed", f"Task 3 failed: {doc3.get('errors')}"
            assert "Submission Confirmed" in (doc3["browser"]["page_title"] or "")
