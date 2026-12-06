"""Playwright UI verification test: loads WebPilot AI frontend, clicks presets, runs live automation, and checks all panels."""

from __future__ import annotations

import threading
import time

import httpx
import pytest
import uvicorn
from playwright.async_api import async_playwright

from webpilot.server import app


class _UIServerThread:
    def __init__(self, port: int = 18090) -> None:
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
        raise RuntimeError("UI test server failed to start")

    def __exit__(self, *args) -> None:
        self.server.should_exit = True
        self.thread.join(timeout=5.0)


@pytest.mark.asyncio
async def test_ui_workspace_end_to_end() -> None:
    with _UIServerThread(port=18090) as base_url:
        console_errors: list[str] = []
        page_errors: list[str] = []

        async with async_playwright() as p:
            browser = await p.chromium.launch(channel="msedge", headless=True)
            page = await browser.new_page(viewport={"width": 1440, "height": 900})
            page.on("console", lambda msg: console_errors.append(msg.text) if msg.type == "error" else None)
            page.on("pageerror", lambda exc: page_errors.append(str(exc)))

            await page.goto(base_url, wait_until="networkidle")
            assert "WebPilot AI" in await page.title()

            # Click preset and submit task
            await page.click('button[data-preset="companies"]')
            await page.click("#btn-start-task")

            # Wait for workspace and task completion
            await page.wait_for_selector("#workspace:not(.hidden)", timeout=10000)
            await page.wait_for_function(
                "() => document.getElementById('task-status-badge')?.textContent?.trim() === 'Completed'",
                timeout=45000,
            )

            # Verify Live View screenshot rendered with spacious 16:10 dimensions
            img_src = await page.get_attribute("#vp-screenshot", "src")
            assert img_src and img_src.startswith("data:image/png;base64,")
            vp_box = await page.locator(".browser-canvas").bounding_box()
            assert vp_box and vp_box["width"] >= 700 and vp_box["height"] >= 430

            # Verify Expand button toggles full-width preview
            await page.click("#btn-expand-vp")
            vp_box_expanded = await page.locator(".browser-canvas").bounding_box()
            assert vp_box_expanded and vp_box_expanded["width"] > vp_box["width"]
            await page.click("#btn-expand-vp")

            # Verify Set-of-Mark Grounding tab switches to annotated JPEG
            await page.click("#vp-mode-som")
            som_src = await page.get_attribute("#vp-screenshot", "src")
            assert som_src and som_src.startswith("data:image/jpeg;base64,")

            # Verify DOM & A11y tab displays real snapshot
            await page.click("#vp-mode-a11y")
            a11y_text = await page.inner_text("#vp-a11y-text")
            assert len(a11y_text.strip()) > 20

            await page.click("#vp-mode-live")

            # Verify Extracted Results table has 7 unique rows
            row_count = await page.locator("#results-tbody tr").count()
            assert row_count == 7, f"Expected 7 unique company rows, got {row_count}"

            # Click first row to open Source & Evidence panel
            await page.locator("#results-tbody tr").first.click()
            await page.wait_for_selector("#evidence-panel:not(.hidden)", timeout=5000)
            ev_text = await page.inner_text("#evidence-body")
            assert "Source & Verbatim Evidence" in ev_text

            # Verify View JSON modal opens and contains synchronized validated JSON
            await page.click("#btn-view-json")
            await page.wait_for_selector("#json-modal:not(.hidden)", timeout=5000)
            json_tree_text = await page.inner_text("#json-tree")
            assert "AetherCompute Labs" in json_tree_text
            await page.click("#btn-close-json")

            await browser.close()

        assert not console_errors, f"Browser console errors detected: {console_errors}"
        assert not page_errors, f"Uncaught page errors detected: {page_errors}"
