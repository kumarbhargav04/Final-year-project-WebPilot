"""Resilient Playwright browser session & verified action execution with fallback strategies."""

from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass, field
from typing import Any, Optional

from playwright.async_api import Browser, BrowserContext, Page, Playwright, async_playwright

from webpilot.browser.perception import PageObservation, capture_multimodal_observation, extract_aria_refs


@dataclass
class ActionExecutionResult:
    success: bool
    verification_result: str
    verified: bool
    duration_ms: int
    error: Optional[str] = None
    recovery_used: Optional[str] = None
    observation_after: Optional[PageObservation] = None
    details: dict[str, Any] = field(default_factory=dict)


class BrowserSession:
    """Manages a real Playwright browser lifecycle and verified multimodal actions."""

    def __init__(
        self,
        headless: bool = True,
        channel: Optional[str] = "msedge",
        timeout_ms: int = 12000,
    ) -> None:
        self.headless = headless
        self.channel = channel
        self.timeout_ms = timeout_ms
        self._playwright: Optional[Playwright] = None
        self._browser: Optional[Browser] = None
        self._context: Optional[BrowserContext] = None
        self.page: Optional[Page] = None

    async def start(self) -> None:
        self._playwright = await async_playwright().start()
        launch_errors: list[str] = []

        candidates: list[dict[str, Any]] = []
        if self.channel:
            candidates.append({"channel": self.channel, "headless": self.headless})
        for fallback_channel in ("msedge", "chrome", None):
            if fallback_channel == self.channel:
                continue
            kwargs: dict[str, Any] = {"headless": self.headless}
            if fallback_channel:
                kwargs["channel"] = fallback_channel
            candidates.append(kwargs)

        for kwargs in candidates:
            try:
                self._browser = await self._playwright.chromium.launch(**kwargs)
                break
            except Exception as exc:
                launch_errors.append(f"{kwargs}: {exc}")

        if not self._browser:
            raise RuntimeError("Unable to launch Playwright Chromium browser: " + " | ".join(launch_errors))

        self._context = await self._browser.new_context(
            viewport={"width": 1280, "height": 800},
            ignore_https_errors=False,
        )
        self._context.set_default_timeout(self.timeout_ms)
        self.page = await self._context.new_page()
        if not self.headless:
            try:
                await self.page.bring_to_front()
            except Exception:
                pass

    async def close(self) -> None:
        for obj in (self._context, self._browser, self._playwright):
            if obj is not None:
                try:
                    await obj.close() if hasattr(obj, "close") else await obj.stop()
                except Exception:
                    pass
        self.page = None
        self._context = None
        self._browser = None
        self._playwright = None

    async def observe(self) -> PageObservation:
        if not self.page:
            raise RuntimeError("Browser page is not initialized.")
        return await capture_multimodal_observation(self.page)

    async def _resolve_locator(
        self,
        obs: PageObservation,
        som_id: Optional[int] = None,
        selector: Optional[str] = None,
        aria_ref: Optional[str] = None,
        role: Optional[str] = None,
        name: Optional[str] = None,
    ):
        assert self.page is not None
        strategies: list[tuple[str, Any]] = []

        target_el: Optional[dict[str, Any]] = None
        if som_id is not None:
            for el in obs.interactive_elements:
                if el.get("som_id") == som_id:
                    target_el = el
                    break

        if aria_ref:
            refs = extract_aria_refs(obs.a11y_snapshot)
            info = refs.get(aria_ref)
            if info and info.get("role"):
                strategies.append((
                    f"aria_ref({aria_ref})",
                    self.page.get_by_role(info["role"], name=info["name"] or None).first,
                ))

        if role and name:
            strategies.append((f"role({role}, {name})", self.page.get_by_role(role, name=name).first))

        if target_el:
            if target_el.get("role") and target_el.get("label"):
                try:
                    strategies.append((
                        f"a11y({target_el['role']}:{target_el['label'][:30]})",
                        self.page.get_by_role(target_el["role"], name=target_el["label"]).first,
                    ))
                except Exception:
                    pass
            if target_el.get("selector"):
                strategies.append((f"css({target_el['selector']})", self.page.locator(target_el["selector"]).first))

        if selector:
            strategies.append((f"css({selector})", self.page.locator(selector).first))

        return strategies, target_el

    async def navigate(self, url: str) -> ActionExecutionResult:
        assert self.page is not None
        t0 = time.perf_counter()
        if not url.startswith(("http://", "https://")):
            url = "https://" + url
        try:
            response = await self.page.goto(url, wait_until="domcontentloaded", timeout=20000)
            try:
                await self.page.wait_for_load_state("networkidle", timeout=3500)
            except Exception:
                pass
            await asyncio.sleep(0.3)
            after = await self.observe()
            status = response.status if response else None
            verified = bool(after.url and (status is None or status < 400))
            return ActionExecutionResult(
                success=True,
                verification_result=f"Loaded {after.url} (HTTP {status or 'OK'}, title: {after.title or 'Untitled'})",
                verified=verified,
                duration_ms=int((time.perf_counter() - t0) * 1000),
                observation_after=after,
                details={"status_code": status, "final_url": after.url},
            )
        except Exception as exc:
            return ActionExecutionResult(
                success=False,
                verification_result=f"Navigation failed for {url}",
                verified=False,
                duration_ms=int((time.perf_counter() - t0) * 1000),
                error=str(exc),
            )

    async def click(
        self,
        obs: PageObservation,
        som_id: Optional[int] = None,
        selector: Optional[str] = None,
        aria_ref: Optional[str] = None,
        role: Optional[str] = None,
        name: Optional[str] = None,
    ) -> ActionExecutionResult:
        assert self.page is not None
        t0 = time.perf_counter()
        strategies, target_el = await self._resolve_locator(obs, som_id, selector, aria_ref, role, name)
        last_err: Optional[str] = None
        recovery_used: Optional[str] = None

        for strat_name, locator in strategies:
            try:
                await locator.scroll_into_view_if_needed(timeout=3000)
                await locator.click(timeout=5000)
                try:
                    await self.page.wait_for_load_state("domcontentloaded", timeout=3000)
                except Exception:
                    pass
                await asyncio.sleep(0.35)
                after = await self.observe()
                changed = (after.url != obs.url) or (after.dom_hash != obs.dom_hash)
                return ActionExecutionResult(
                    success=True,
                    verification_result=(
                        f"Click via {strat_name} verified: "
                        + ("URL navigated" if after.url != obs.url else "DOM updated" if changed else "element clicked")
                    ),
                    verified=True,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    recovery_used=recovery_used,
                    observation_after=after,
                    details={"strategy": strat_name, "url_changed": after.url != obs.url, "dom_changed": changed},
                )
            except Exception as exc:
                last_err = f"{strat_name}: {exc}"
                recovery_used = f"Fallback after {strat_name} failed"

        # Visual coordinate fallback using Set-of-Mark bounding box
        if target_el and target_el.get("box"):
            box = target_el["box"]
            cx = box["x"] + box["width"] / 2
            cy = box["y"] + box["height"] / 2
            try:
                await self.page.mouse.click(cx, cy)
                await asyncio.sleep(0.4)
                after = await self.observe()
                changed = (after.url != obs.url) or (after.dom_hash != obs.dom_hash)
                return ActionExecutionResult(
                    success=True,
                    verification_result=f"Coordinate click fallback at ({int(cx)}, {int(cy)}) executed",
                    verified=changed,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    recovery_used="Visual Set-of-Mark coordinate fallback",
                    observation_after=after,
                )
            except Exception as exc:
                last_err = f"coordinate({cx},{cy}): {exc}"

        return ActionExecutionResult(
            success=False,
            verification_result="Click action failed across all element grounding strategies",
            verified=False,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            error=last_err or "Target element not found",
        )

    async def type_text(
        self,
        obs: PageObservation,
        text: str,
        som_id: Optional[int] = None,
        selector: Optional[str] = None,
        aria_ref: Optional[str] = None,
        press_enter: bool = False,
    ) -> ActionExecutionResult:
        assert self.page is not None
        t0 = time.perf_counter()
        strategies, _ = await self._resolve_locator(obs, som_id, selector, aria_ref)
        last_err: Optional[str] = None

        for strat_name, locator in strategies:
            try:
                await locator.scroll_into_view_if_needed(timeout=3000)
                await locator.fill(text, timeout=5000)
                actual_val = await locator.input_value(timeout=2000)
                if press_enter:
                    await locator.press("Enter")
                    try:
                        await self.page.wait_for_load_state("domcontentloaded", timeout=3500)
                    except Exception:
                        pass
                await asyncio.sleep(0.3)
                after = await self.observe()
                verified = (actual_val == text) or (press_enter and (after.url != obs.url or after.dom_hash != obs.dom_hash))
                return ActionExecutionResult(
                    success=True,
                    verification_result=f"Entered text via {strat_name} (value verified={actual_val == text})",
                    verified=verified,
                    duration_ms=int((time.perf_counter() - t0) * 1000),
                    observation_after=after,
                    details={"strategy": strat_name, "pressed_enter": press_enter},
                )
            except Exception as exc:
                last_err = f"{strat_name}: {exc}"

        return ActionExecutionResult(
            success=False,
            verification_result="Failed to type into target input field",
            verified=False,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            error=last_err or "No matching input element found",
        )

    async def select_option(
        self,
        obs: PageObservation,
        value: str,
        som_id: Optional[int] = None,
        selector: Optional[str] = None,
    ) -> ActionExecutionResult:
        assert self.page is not None
        t0 = time.perf_counter()
        strategies, _ = await self._resolve_locator(obs, som_id, selector)
        last_err: Optional[str] = None
        for strat_name, locator in strategies:
            try:
                await locator.select_option(label=value, timeout=4000)
            except Exception:
                try:
                    await locator.select_option(value=value, timeout=4000)
                except Exception as exc:
                    last_err = f"{strat_name}: {exc}"
                    continue
            await asyncio.sleep(0.25)
            after = await self.observe()
            return ActionExecutionResult(
                success=True,
                verification_result=f"Selected '{value}' via {strat_name}",
                verified=True,
                duration_ms=int((time.perf_counter() - t0) * 1000),
                observation_after=after,
            )
        return ActionExecutionResult(
            success=False,
            verification_result=f"Could not select option '{value}'",
            verified=False,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            error=last_err or "Select element not found",
        )

    async def scroll(self, obs: PageObservation, direction: str = "down", amount: int = 650) -> ActionExecutionResult:
        assert self.page is not None
        t0 = time.perf_counter()
        delta = amount if direction == "down" else -amount
        before_y = obs.dom_data.get("scroll_y", 0)
        before_h = obs.dom_data.get("scroll_height", 0)
        await self.page.evaluate(f"window.scrollBy(0, {delta})")
        await asyncio.sleep(0.45)
        after = await self.observe()
        after_y = after.dom_data.get("scroll_y", 0)
        after_h = after.dom_data.get("scroll_height", 0)
        moved = after_y != before_y or after_h != before_h
        return ActionExecutionResult(
            success=True,
            verification_result=f"Scrolled {direction} (scrollY {before_y} -> {after_y}, height {before_h} -> {after_h})",
            verified=moved,
            duration_ms=int((time.perf_counter() - t0) * 1000),
            observation_after=after,
            details={"before_y": before_y, "after_y": after_y, "height_grew": after_h > before_h},
        )

    async def handle_cookie_banner(self, obs: PageObservation, policy: str = "reject") -> ActionExecutionResult:
        assert self.page is not None
        t0 = time.perf_counter()
        banner = obs.cookie_banner
        if not banner:
            return ActionExecutionResult(
                success=True,
                verification_result="No cookie banner present",
                verified=True,
                duration_ms=int((time.perf_counter() - t0) * 1000),
                observation_after=obs,
            )

        buttons = banner.get("buttons", [])
        priority_patterns = {
            "reject": ["reject", "decline", "necessary", "essential", "refuse", "deny", "close", "dismiss"],
            "accept": ["accept", "allow", "agree", "ok", "got it", "continue"],
            "dismiss": ["close", "dismiss", "reject", "accept", "ok"],
        }.get(policy, ["reject", "close", "accept"])

        chosen = None
        for kw in priority_patterns:
            for btn in buttons:
                if kw in btn.get("text", "").lower():
                    chosen = btn
                    break
            if chosen:
                break
        if not chosen and buttons:
            chosen = buttons[0]

        if not chosen:
            return ActionExecutionResult(
                success=False,
                verification_result="Cookie banner detected but no actionable button found",
                verified=False,
                duration_ms=int((time.perf_counter() - t0) * 1000),
                error="No cookie banner button matched",
            )

        res = await self.click(obs, selector=chosen["selector"])
        if res.success and res.observation_after:
            still_present = res.observation_after.cookie_banner is not None
            res.verification_result = (
                f"Clicked cookie banner button '{chosen['text']}'"
                + (" (banner dismissed)" if not still_present else " (banner updated)")
            )
            res.verified = not still_present or (res.observation_after.dom_hash != obs.dom_hash)
        return res
