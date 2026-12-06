"""Autonomous browser automation task runner with real-time WebSocket event streaming."""

from __future__ import annotations

import asyncio
from typing import Any, Callable, Coroutine, Optional

from webpilot.agent.dedup import deduplicate_and_validate
from webpilot.agent.extractor import extract_records_from_observation
from webpilot.agent.planner import decide_next_action, generate_task_plan
from webpilot.browser.actions import BrowserSession
from webpilot.browser.perception import PageObservation
from webpilot.config import settings
from webpilot.llm.provider import MultimodalLLMClient
from webpilot.models import (
    ActionStatus,
    AgentAction,
    BrowserStateSnapshot,
    ExtractedRecord,
    ProvenanceType,
    StepStatus,
    TaskCreateRequest,
    TaskDocument,
    TaskError,
    TaskStatus,
    ValidationStatus,
    VisitedPage,
    utc_now_iso,
)
from webpilot.storage.db import TaskStore


EventSubscriber = Callable[[dict[str, Any]], Coroutine[Any, Any, None]]


class TaskRunHandle:
    """Runtime control handle for an active TaskDocument."""

    def __init__(self, doc: TaskDocument) -> None:
        self.doc = doc
        self.pause_event = asyncio.Event()
        self.pause_event.set()  # set == not paused
        self.human_gate_event = asyncio.Event()
        self.human_gate_event.set()
        self.approval_result: Optional[bool] = None
        self.cancel_requested = False
        self.asyncio_task: Optional[asyncio.Task[None]] = None


class TaskRunnerManager:
    """Manages active and historical WebPilot AI tasks and streams real execution events."""

    def __init__(self, store: TaskStore) -> None:
        self.store = store
        self._handles: dict[str, TaskRunHandle] = {}
        self._subscribers: dict[str, set[EventSubscriber]] = {}

    def subscribe(self, task_id: str, callback: EventSubscriber) -> None:
        self._subscribers.setdefault(task_id, set()).add(callback)

    def unsubscribe(self, task_id: str, callback: EventSubscriber) -> None:
        if task_id in self._subscribers:
            self._subscribers[task_id].discard(callback)

    async def _emit(self, task_id: str, event_type: str, payload: dict[str, Any]) -> None:
        subs = list(self._subscribers.get(task_id, set()))
        msg = {"type": event_type, "task_id": task_id, "timestamp": utc_now_iso(), **payload}
        for cb in subs:
            try:
                await cb(msg)
            except Exception:
                pass

    def get_task(self, task_id: str) -> Optional[TaskDocument]:
        if task_id in self._handles:
            return self._handles[task_id].doc
        return self.store.get_task(task_id)

    def list_tasks(self, limit: int = 30) -> list[TaskDocument]:
        persisted = self.store.list_tasks(limit=limit)
        by_id = {t.task_id: t for t in persisted}
        for tid, handle in self._handles.items():
            by_id[tid] = handle.doc
        docs = sorted(by_id.values(), key=lambda d: d.created_at, reverse=True)
        return docs[:limit]

    async def start_task(self, req: TaskCreateRequest) -> TaskDocument:
        llm = MultimodalLLMClient(req.llm_provider)
        doc = TaskDocument(
            user_instruction=req.instruction,
            target_url=req.target_url,
            status=TaskStatus.READY,
            llm_provider_used=llm.provider,
            llm_model_used=llm.model,
            browser=BrowserStateSnapshot(
                headless=req.headless,
                browser_activity_status="Initializing",
            ),
            config={
                "max_pages": req.max_pages,
                "max_steps": req.max_steps,
                "headless": req.headless,
                "cookie_policy": req.cookie_policy,
                "form_data": req.form_data,
                "require_form_approval": req.require_form_approval,
                "llm_provider": llm.provider,
                "search_source": req.search_source,
            },
        )
        self.store.save_task(doc)
        handle = TaskRunHandle(doc)
        self._handles[doc.task_id] = handle
        handle.asyncio_task = asyncio.create_task(self._execute_task(handle, req, llm))
        return doc

    async def pause_task(self, task_id: str) -> Optional[TaskDocument]:
        handle = self._handles.get(task_id)
        if not handle:
            return None
        handle.pause_event.clear()
        handle.doc.status = TaskStatus.PAUSED
        handle.doc.browser.browser_activity_status = "Paused by user"
        await self._persist_and_emit(handle, "status_changed")
        return handle.doc

    async def resume_task(self, task_id: str) -> Optional[TaskDocument]:
        handle = self._handles.get(task_id)
        if not handle:
            return None
        handle.pause_event.set()
        handle.human_gate_event.set()
        if handle.doc.status in {TaskStatus.PAUSED, TaskStatus.REQUIRES_HUMAN_VERIFICATION}:
            handle.doc.status = TaskStatus.RUNNING
            handle.doc.browser.human_verification_reason = None
            handle.doc.browser.pending_approval_action = None
            handle.doc.browser.browser_activity_status = "Resuming execution"
            await self._persist_and_emit(handle, "status_changed")
        return handle.doc

    async def approve_pending_action(self, task_id: str, approved: bool) -> Optional[TaskDocument]:
        handle = self._handles.get(task_id)
        if not handle:
            return None
        handle.approval_result = approved
        handle.doc.browser.pending_approval_action = None
        handle.doc.browser.human_verification_reason = None
        handle.human_gate_event.set()
        await self._persist_and_emit(handle, "approval_resolved", {"approved": approved})
        return handle.doc

    async def cancel_task(self, task_id: str) -> Optional[TaskDocument]:
        handle = self._handles.get(task_id)
        if not handle:
            return None
        handle.cancel_requested = True
        handle.pause_event.set()
        handle.approval_result = False
        handle.human_gate_event.set()
        handle.doc.status = TaskStatus.CANCELLED
        handle.doc.browser.browser_activity_status = "Cancelled"
        await self._persist_and_emit(handle, "status_changed")
        return handle.doc

    async def retry_task(self, task_id: str, force_visible: bool = False) -> Optional[TaskDocument]:
        prev = self.get_task(task_id)
        if not prev:
            return None
        if task_id in self._handles:
            await self.cancel_task(task_id)
        cfg = prev.config or {}
        req = TaskCreateRequest(
            instruction=prev.user_instruction,
            target_url=prev.target_url,
            max_pages=int(cfg.get("max_pages", settings.default_max_pages)),
            max_steps=int(cfg.get("max_steps", settings.default_max_steps)),
            headless=False if force_visible else bool(cfg.get("headless", True)),
            cookie_policy=cfg.get("cookie_policy", "reject"),
            form_data=dict(cfg.get("form_data", {})),
            require_form_approval=bool(cfg.get("require_form_approval", True)),
            llm_provider=cfg.get("llm_provider"),
            search_source=cfg.get("search_source", "google"),
        )
        return await self.start_task(req)

    async def _persist_and_emit(self, handle: TaskRunHandle, event_type: str, extra: Optional[dict[str, Any]] = None) -> None:
        handle.doc.updated_at = utc_now_iso()
        handle.doc = handle.doc.recompute_metrics()
        self.store.save_task(handle.doc)
        payload = {"task": handle.doc.model_dump()}
        if extra:
            payload.update(extra)
        await self._emit(handle.doc.task_id, event_type, payload)

    def _set_plan_step(self, doc: TaskDocument, idx: int, status: StepStatus) -> None:
        if 0 <= idx < len(doc.execution_plan):
            step = doc.execution_plan[idx]
            step.status = status
            if status == StepStatus.IN_PROGRESS and not step.started_at:
                step.started_at = utc_now_iso()
            elif status in {StepStatus.COMPLETED, StepStatus.FAILED, StepStatus.SKIPPED}:
                step.completed_at = utc_now_iso()
            if status == StepStatus.IN_PROGRESS:
                doc.current_step_number = step.step_number

    def _update_browser_from_obs(self, doc: TaskDocument, obs: PageObservation, activity: str) -> None:
        doc.browser.current_url = obs.url
        doc.browser.current_website = obs.website
        doc.browser.page_title = obs.title
        doc.browser.browser_activity_status = activity
        doc.browser.last_screenshot_b64 = obs.screenshot_b64
        doc.browser.last_annotated_screenshot_b64 = obs.annotated_screenshot_b64
        doc.browser.dom_summary = {
            "total_dom_elements": obs.dom_data.get("total_dom_elements", 0),
            "interactive_elements": len(obs.interactive_elements),
            "tables": len(obs.tables),
            "cards": len(obs.cards),
            "forms": len(obs.forms),
            "cookie_banner": bool(obs.cookie_banner),
            "pagination_controls": len(obs.pagination_links),
            "a11y_nodes": obs.a11y_nodes_count,
        }
        doc.browser.a11y_snapshot_excerpt = obs.a11y_snapshot[:2500]

    async def _record_action(
        self,
        handle: TaskRunHandle,
        action_type: str,
        description: str,
        target: Optional[str] = None,
        url: Optional[str] = None,
        reasoning: str = "",
        requires_approval: bool = False,
    ) -> AgentAction:
        act = AgentAction(
            step_number=handle.doc.current_step_number,
            action_type=action_type,
            description=description,
            target=target,
            url=url or handle.doc.browser.current_url,
            status=ActionStatus.REQUIRES_APPROVAL if requires_approval else ActionStatus.IN_PROGRESS,
            reasoning=reasoning,
            requires_approval=requires_approval,
        )
        handle.doc.actions.append(act)
        await self._persist_and_emit(handle, "action_started", {"action": act.model_dump()})
        return act

    async def _finish_action(
        self,
        handle: TaskRunHandle,
        act: AgentAction,
        success: bool,
        verification_result: str,
        verified: bool = True,
        duration_ms: Optional[int] = None,
        error: Optional[str] = None,
        details: Optional[dict[str, Any]] = None,
    ) -> None:
        act.status = ActionStatus.COMPLETED if success else ActionStatus.FAILED
        act.verification_result = verification_result
        act.verified = verified
        act.duration_ms = duration_ms
        act.error = error
        if details:
            act.details.update(details)
        await self._persist_and_emit(handle, "action_completed", {"action": act.model_dump()})

    async def _execute_task(
        self,
        handle: TaskRunHandle,
        req: TaskCreateRequest,
        llm: MultimodalLLMClient,
    ) -> None:
        doc = handle.doc
        doc.started_at = utc_now_iso()
        current_stage = "Planning"
        session: Optional[BrowserSession] = None

        try:
            # Stage 1: Dynamic Planning
            doc.status = TaskStatus.PLANNING
            doc.browser.browser_activity_status = "Interpreting objective and generating execution plan"
            await self._persist_and_emit(handle, "status_changed")

            plan_res = await generate_task_plan(
                instruction=req.instruction,
                target_url=req.target_url,
                form_data=req.form_data,
                max_pages=req.max_pages,
                llm=llm,
                search_source=req.search_source,
            )
            remaining_candidates = list(plan_res.candidate_urls)
            doc.task_type = plan_res.task_type
            doc.task_interpretation = plan_res.task_interpretation
            doc.execution_plan = plan_res.execution_plan
            doc.output_schema = plan_res.output_schema
            self._set_plan_step(doc, 0, StepStatus.COMPLETED)
            if len(doc.execution_plan) > 1:
                self._set_plan_step(doc, 1, StepStatus.IN_PROGRESS)
            doc.status = TaskStatus.RUNNING
            await self._persist_and_emit(handle, "plan_updated")

            # Stage 2: Launch real Playwright browser
            current_stage = "Browser Initialization"
            session = BrowserSession(
                headless=req.headless,
                channel=settings.browser_channel,
                timeout_ms=settings.action_timeout_ms,
            )
            nav_act = await self._record_action(
                handle,
                action_type="navigate",
                description=f"Launching Playwright browser and navigating to {plan_res.starting_url}",
                target=plan_res.starting_url,
                url=plan_res.starting_url,
            )
            await session.start()
            nav_res = await session.navigate(plan_res.starting_url)
            if not nav_res.success or not nav_res.observation_after:
                await self._finish_action(
                    handle, nav_act, False, nav_res.verification_result,
                    verified=False, duration_ms=nav_res.duration_ms, error=nav_res.error,
                )
                raise RuntimeError(nav_res.error or f"Failed to open {plan_res.starting_url}")

            obs = nav_res.observation_after
            self._update_browser_from_obs(doc, obs, f"Loaded {obs.website}")
            self._record_visited_page(doc, obs, nav_res.details.get("status_code"))
            await self._finish_action(
                handle, nav_act, True, nav_res.verification_result,
                verified=nav_res.verified, duration_ms=nav_res.duration_ms, details=nav_res.details,
            )

            # Advance plan step to inspection
            for i in range(1, min(3, len(doc.execution_plan) - 1)):
                self._set_plan_step(doc, i, StepStatus.COMPLETED)
            if len(doc.execution_plan) > 3:
                self._set_plan_step(doc, 3, StepStatus.IN_PROGRESS)

            # Stage 3: Iterative Observe -> Decide -> Act -> Verify loop
            current_stage = "Browser Automation & Extraction"
            already_extracted_urls: set[str] = set()
            cookie_handled_urls: set[str] = set()
            history_summary: list[dict[str, Any]] = []

            for step_idx in range(req.max_steps):
                await handle.pause_event.wait()
                if handle.cancel_requested:
                    break

                # Record explicit DOM + A11y + Screenshot inspection step
                inspect_act = await self._record_action(
                    handle,
                    action_type="inspect_page",
                    description=(
                        f"Inspecting DOM ({obs.dom_data.get('total_dom_elements', 0)} nodes), "
                        f"Accessibility Tree ({obs.a11y_nodes_count} nodes), and capturing visual screenshot"
                    ),
                    url=obs.url,
                )
                self._update_browser_from_obs(doc, obs, "Analyzing DOM, A11y tree & visual layout")
                await self._finish_action(
                    handle,
                    inspect_act,
                    True,
                    f"Captured {len(obs.interactive_elements)} interactive controls, {len(obs.tables)} tables, {len(obs.cards)} cards",
                    verified=True,
                    details=doc.browser.dom_summary,
                )

                decision = await decide_next_action(
                    instruction=req.instruction,
                    obs=obs,
                    llm=llm,
                    history_summary=history_summary,
                    pages_visited_count=len({p.url for p in doc.visited_pages}),
                    records_collected_count=len(doc.raw_records),
                    max_pages=req.max_pages,
                    form_data=req.form_data,
                    already_extracted_urls=already_extracted_urls,
                    cookie_handled_urls=cookie_handled_urls,
                )
                action_name = decision.get("action", "complete")
                reasoning = decision.get("reasoning", "")

                if action_name == "request_human_verification":
                    doc.status = TaskStatus.REQUIRES_HUMAN_VERIFICATION
                    doc.browser.human_verification_reason = reasoning
                    doc.browser.browser_activity_status = "Waiting for human verification"
                    ver_act = await self._record_action(
                        handle,
                        action_type="human_verification",
                        description=f"Paused: {reasoning}",
                        url=obs.url,
                        reasoning=reasoning,
                        requires_approval=True,
                    )
                    handle.human_gate_event.clear()
                    await self._persist_and_emit(handle, "human_verification_required", {"reason": reasoning})
                    await handle.human_gate_event.wait()
                    if handle.cancel_requested:
                        await self._finish_action(handle, ver_act, False, "Cancelled during verification", verified=False)
                        break
                    doc.status = TaskStatus.RUNNING
                    obs = await session.observe()
                    self._update_browser_from_obs(doc, obs, "Verification completed by user")
                    if obs.requires_human_verification:
                        await self._finish_action(
                            handle,
                            ver_act,
                            False,
                            "Verification challenge is still active on the page; solve it in the browser or switch source",
                            verified=False,
                        )
                    else:
                        await self._finish_action(handle, ver_act, True, "Resumed after user verification", verified=True)
                    continue

                if action_name == "handle_cookie_banner":
                    ck_act = await self._record_action(
                        handle,
                        action_type="handle_cookie_banner",
                        description=f"Handling cookie consent banner (policy: {req.cookie_policy})",
                        url=obs.url,
                        reasoning=reasoning,
                    )
                    ck_res = await session.handle_cookie_banner(obs, policy=req.cookie_policy)
                    cookie_handled_urls.add(obs.url)
                    if ck_res.observation_after:
                        obs = ck_res.observation_after
                        self._update_browser_from_obs(doc, obs, "Cookie banner handled")
                    await self._finish_action(
                        handle, ck_act, ck_res.success, ck_res.verification_result,
                        verified=ck_res.verified, duration_ms=ck_res.duration_ms, error=ck_res.error,
                    )
                    history_summary.append({"action_type": "handle_cookie_banner", "url": obs.url})
                    continue

                if action_name == "extract":
                    ext_act = await self._record_action(
                        handle,
                        action_type="extract",
                        description=f"Extracting structured records from {obs.website}",
                        url=obs.url,
                        reasoning=reasoning,
                    )
                    extracted, updated_schema = await extract_records_from_observation(
                        instruction=req.instruction,
                        obs=obs,
                        schema=doc.output_schema,
                        llm=llm,
                    )
                    doc.output_schema = updated_schema
                    already_extracted_urls.add(obs.url)
                    if extracted:
                        doc.raw_records.extend(extracted)
                        # Live deduplicated preview as records arrive
                        kept, dedup_sum, val_sum = deduplicate_and_validate(doc.raw_records, doc.output_schema)
                        doc.records = kept
                        doc.deduplication = dedup_sum
                        doc.validation = val_sum
                    await self._finish_action(
                        handle,
                        ext_act,
                        True,
                        f"Extracted {len(extracted)} grounded record(s) from {obs.url}",
                        verified=True,
                        details={"extracted_count": len(extracted)},
                    )
                    history_summary.append({"action_type": "extract", "url": obs.url, "count": len(extracted)})
                    continue

                if action_name == "fill_form":
                    form_act = await self._record_action(
                        handle,
                        action_type="fill_form",
                        description=f"Filling authorized form fields ({', '.join(req.form_data.keys())})",
                        url=obs.url,
                        reasoning=reasoning,
                    )
                    filled_results: list[dict[str, Any]] = []
                    for key, val in req.form_data.items():
                        matched_el = self._match_form_element(obs, key)
                        if matched_el:
                            if matched_el.get("tag") == "select":
                                r = await session.select_option(obs, val, som_id=matched_el["som_id"])
                            else:
                                r = await session.type_text(obs, val, som_id=matched_el["som_id"])
                            if r.observation_after:
                                obs = r.observation_after
                            filled_results.append({"field": key, "value": val, "status": "filled" if r.success else "failed"})
                        else:
                            filled_results.append({"field": key, "value": val, "status": "not_found"})

                    self._update_browser_from_obs(doc, obs, "Form fields filled")
                    for item in filled_results:
                        doc.raw_records.append(ExtractedRecord(
                            fields={
                                "field_name": item["field"],
                                "entered_value": item["value"],
                                "status": item["status"],
                                "source_url": obs.url,
                            },
                            field_provenance={
                                "field_name": ProvenanceType.DIRECTLY_EXTRACTED,
                                "entered_value": ProvenanceType.DIRECTLY_EXTRACTED,
                                "status": ProvenanceType.VERIFIED if item["status"] == "filled" else ProvenanceType.MISSING,
                                "source_url": ProvenanceType.DIRECTLY_EXTRACTED,
                            },
                            source_website=obs.website,
                            source_url=obs.url,
                            page_title=obs.title,
                            validation_status=ValidationStatus.VERIFIED if item["status"] == "filled" else ValidationStatus.MISSING_INFO,
                        ))
                    await self._finish_action(
                        handle,
                        form_act,
                        any(f["status"] == "filled" for f in filled_results),
                        f"Filled {sum(1 for f in filled_results if f['status'] == 'filled')}/{len(filled_results)} form field(s)",
                        verified=True,
                        details={"fields": filled_results},
                    )

                    # Pause for approval before clicking Submit if configured
                    submit_selector = obs.forms[0].get("submit_selector") if obs.forms else None
                    submit_text = obs.forms[0].get("submit_text") if obs.forms else "Submit"
                    if decision.get("submit_form") and submit_selector:
                        approved = True
                        if req.require_form_approval:
                            doc.status = TaskStatus.REQUIRES_HUMAN_VERIFICATION
                            doc.browser.pending_approval_action = {
                                "action": "submit_form",
                                "label": submit_text,
                                "url": obs.url,
                                "fields": filled_results,
                            }
                            doc.browser.human_verification_reason = f"Approval required before submitting form ('{submit_text}') on {obs.website}."
                            doc.browser.browser_activity_status = "Awaiting user approval for form submission"
                            app_act = await self._record_action(
                                handle,
                                action_type="form_submit_approval",
                                description=f"Requesting user approval before clicking '{submit_text}'",
                                target=submit_selector,
                                url=obs.url,
                                requires_approval=True,
                            )
                            handle.approval_result = None
                            handle.human_gate_event.clear()
                            await self._persist_and_emit(handle, "approval_required", {"pending": doc.browser.pending_approval_action})
                            await handle.human_gate_event.wait()
                            approved = bool(handle.approval_result)
                            doc.status = TaskStatus.RUNNING
                            await self._finish_action(
                                handle,
                                app_act,
                                approved,
                                "User approved form submission" if approved else "User declined form submission",
                                verified=True,
                            )

                        if approved and not handle.cancel_requested:
                            sub_act = await self._record_action(
                                handle,
                                action_type="submit_form",
                                description=f"Submitting authorized form ('{submit_text}')",
                                target=submit_selector,
                                url=obs.url,
                            )
                            sub_res = await session.click(obs, selector=submit_selector)
                            if sub_res.observation_after:
                                obs = sub_res.observation_after
                                self._update_browser_from_obs(doc, obs, "Form submitted")
                                self._record_visited_page(doc, obs)
                            await self._finish_action(
                                handle, sub_act, sub_res.success, sub_res.verification_result,
                                verified=sub_res.verified, duration_ms=sub_res.duration_ms, error=sub_res.error,
                            )
                    break

                if action_name == "paginate_next":
                    pg_act = await self._record_action(
                        handle,
                        action_type="paginate_next",
                        description=f"Navigating to next page ({decision.get('text', 'Next')})",
                        target=decision.get("selector"),
                        url=obs.url,
                        reasoning=reasoning,
                    )
                    pg_res = await session.click(
                        obs,
                        som_id=decision.get("som_id"),
                        selector=decision.get("selector"),
                    )
                    if pg_res.success and pg_res.observation_after:
                        obs = pg_res.observation_after
                        self._update_browser_from_obs(doc, obs, f"Loaded paginated page: {obs.url}")
                        self._record_visited_page(doc, obs)
                        await self._finish_action(
                            handle, pg_act, True, pg_res.verification_result,
                            verified=pg_res.verified, duration_ms=pg_res.duration_ms,
                        )
                        history_summary.append({"action_type": "paginate_next", "url": obs.url})
                        continue
                    await self._finish_action(
                        handle, pg_act, False, pg_res.verification_result,
                        verified=False, duration_ms=pg_res.duration_ms, error=pg_res.error,
                    )
                    break

                if action_name in {"click", "type", "select", "scroll", "navigate"}:
                    act = await self._record_action(
                        handle,
                        action_type=action_name,
                        description=reasoning or f"Executing {action_name}",
                        target=str(decision.get("som_id") or decision.get("selector") or decision.get("url") or ""),
                        url=obs.url,
                        reasoning=reasoning,
                    )
                    if action_name == "click":
                        res = await session.click(obs, som_id=decision.get("som_id"), selector=decision.get("selector"))
                    elif action_name == "type":
                        res = await session.type_text(
                            obs,
                            text=str(decision.get("text", "")),
                            som_id=decision.get("som_id"),
                            selector=decision.get("selector"),
                            press_enter=bool(decision.get("press_enter", False)),
                        )
                    elif action_name == "select":
                        res = await session.select_option(
                            obs,
                            value=str(decision.get("text", "")),
                            som_id=decision.get("som_id"),
                            selector=decision.get("selector"),
                        )
                    elif action_name == "scroll":
                        res = await session.scroll(obs, direction=str(decision.get("direction", "down")))
                    else:
                        res = await session.navigate(str(decision.get("url", obs.url)))

                    if res.observation_after:
                        obs = res.observation_after
                        self._update_browser_from_obs(doc, obs, f"Completed {action_name}")
                        self._record_visited_page(doc, obs, res.details.get("status_code"))
                    await self._finish_action(
                        handle, act, res.success, res.verification_result,
                        verified=res.verified, duration_ms=res.duration_ms, error=res.error,
                    )
                    history_summary.append({"action_type": action_name, "url": obs.url})
                    continue

                # If more pre-discovered candidate URLs remain (from Google CSE or Google News RSS), visit next
                if remaining_candidates and len({p.url for p in doc.visited_pages}) < req.max_pages:
                    next_url = remaining_candidates.pop(0)
                    cand_act = await self._record_action(
                        handle,
                        action_type="navigate",
                        description=f"Navigating to next discovered source: {next_url}",
                        target=next_url,
                        url=next_url,
                    )
                    cand_res = await session.navigate(next_url)
                    if cand_res.success and cand_res.observation_after:
                        obs = cand_res.observation_after
                        self._update_browser_from_obs(doc, obs, f"Loaded {obs.website}")
                        self._record_visited_page(doc, obs, cand_res.details.get("status_code"))
                        await self._finish_action(
                            handle, cand_act, True, cand_res.verification_result,
                            verified=cand_res.verified, duration_ms=cand_res.duration_ms,
                        )
                        continue
                    await self._finish_action(
                        handle, cand_act, False, cand_res.verification_result,
                        verified=False, duration_ms=cand_res.duration_ms, error=cand_res.error,
                    )

                # Complete
                break

            # Stage 4: Validation & Deduplication
            current_stage = "Validation & Deduplication"
            if not handle.cancel_requested:
                for idx in range(len(doc.execution_plan) - 2):
                    if doc.execution_plan[idx].status != StepStatus.COMPLETED:
                        self._set_plan_step(doc, idx, StepStatus.COMPLETED)

                val_act = await self._record_action(
                    handle,
                    action_type="validate_and_deduplicate",
                    description=f"Validating and deduplicating {len(doc.raw_records)} extracted record(s)",
                    url=doc.browser.current_url,
                )
                kept, dedup_sum, val_sum = deduplicate_and_validate(doc.raw_records, doc.output_schema)
                doc.records = kept
                doc.deduplication = dedup_sum
                doc.validation = val_sum

                for idx in range(max(0, len(doc.execution_plan) - 2), len(doc.execution_plan)):
                    self._set_plan_step(doc, idx, StepStatus.COMPLETED)

                await self._finish_action(
                    handle,
                    val_act,
                    True,
                    f"Retained {dedup_sum.unique_records} unique record(s); removed {dedup_sum.duplicates_removed} duplicate(s)",
                    verified=True,
                )

                doc.status = TaskStatus.COMPLETED
                doc.completed_at = utc_now_iso()
                doc.browser.browser_activity_status = "Completed"
                if doc.records:
                    doc.completion_summary = (
                        f"Visited {len({p.url for p in doc.visited_pages})} page(s), extracted {len(doc.raw_records)} "
                        f"record(s), retained {doc.deduplication.unique_records} unique record(s) "
                        f"({doc.deduplication.duplicates_removed} duplicate(s) removed)."
                    )
                else:
                    doc.completion_summary = "No verified data found for this task."
                await self._persist_and_emit(handle, "task_finished")

        except Exception as exc:
            doc.errors.append(TaskError(stage=current_stage, message=str(exc), recoverable=True))
            # Preserve any partial valid records collected before the error
            if doc.raw_records:
                kept, dedup_sum, val_sum = deduplicate_and_validate(doc.raw_records, doc.output_schema)
                doc.records = kept
                doc.deduplication = dedup_sum
                doc.validation = val_sum

            for step in doc.execution_plan:
                if step.status == StepStatus.IN_PROGRESS:
                    step.status = StepStatus.FAILED
                    step.completed_at = utc_now_iso()

            doc.status = TaskStatus.CANCELLED if handle.cancel_requested else TaskStatus.FAILED
            doc.completed_at = utc_now_iso()
            doc.browser.browser_activity_status = f"Failed at {current_stage}"
            doc.completion_summary = (
                f"Execution stopped at '{current_stage}': {exc}. "
                + (f"Preserved {len(doc.records)} partial record(s)." if doc.records else "No verified records collected.")
            )
            await self._persist_and_emit(handle, "error", {"stage": current_stage, "message": str(exc)})
        finally:
            if session is not None:
                await session.close()

    def _record_visited_page(self, doc: TaskDocument, obs: PageObservation, status_code: Optional[int] = None) -> None:
        if any(p.url == obs.url for p in doc.visited_pages):
            return
        doc.visited_pages.append(
            VisitedPage(
                url=obs.url,
                title=obs.title,
                status_code=status_code,
                dom_elements_count=obs.dom_data.get("total_dom_elements", 0),
                a11y_nodes_count=obs.a11y_nodes_count,
                interactive_elements_count=len(obs.interactive_elements),
                cookie_banner_detected=bool(obs.cookie_banner),
                pagination_detected=bool(obs.pagination_links),
            )
        )

    def _match_form_element(self, obs: PageObservation, field_key: str) -> Optional[dict[str, Any]]:
        norm_key = field_key.lower().replace("_", " ").strip()
        for el in obs.interactive_elements:
            if el.get("tag") not in {"input", "textarea", "select"}:
                continue
            haystack = " ".join([
                el.get("name", ""),
                el.get("label", ""),
                el.get("placeholder", ""),
            ]).lower()
            if norm_key in haystack or field_key.lower() in haystack:
                return el
        return None
