"""Dynamic task interpretation, execution plan generation, and next-action reasoning."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import quote_plus
import xml.etree.ElementTree as ET

import httpx

from webpilot.browser.perception import PageObservation
from webpilot.config import settings
from webpilot.llm.provider import MultimodalLLMClient
from webpilot.models import PlanStep, SchemaColumn


@dataclass
class TaskPlanResult:
    task_type: str
    task_interpretation: str
    starting_url: str
    execution_plan: list[PlanStep]
    output_schema: list[SchemaColumn]
    search_query: Optional[str] = None
    candidate_urls: list[str] = field(default_factory=list)


URL_PATTERN = re.compile(r"https?://[^\s<>\"')]+", re.IGNORECASE)
DOMAIN_PATTERN = re.compile(r"\b(?:[a-z0-9-]+\.)+(?:com|org|net|io|ai|edu|gov|dev|co|in|uk)\b(?:/[^\s]*)?", re.IGNORECASE)


def extract_url_from_text(text: str) -> Optional[str]:
    m = URL_PATTERN.search(text)
    if m:
        return m.group(0).rstrip(".,;:")
    d = DOMAIN_PATTERN.search(text)
    if d:
        return "https://" + d.group(0).rstrip(".,;:")
    return None


def _infer_task_type_and_schema(instruction: str, form_data: dict[str, str]) -> tuple[str, list[SchemaColumn]]:
    low = instruction.lower()
    has_form_intent = bool(form_data) or any(k in low for k in ("fill form", "submit form", "register", "sign up", "contact form", "apply", "book", "fill out"))

    if any(k in low for k in ("company", "companies", "startup", "startups", "agency", "agencies", "vendor", "firm", "organizations")):
        cols = [
            SchemaColumn(key="company_name", label="Company Name", data_type="text", required=True),
            SchemaColumn(key="website", label="Website", data_type="url"),
            SchemaColumn(key="location", label="Location", data_type="text"),
            SchemaColumn(key="services", label="Services", data_type="text"),
            SchemaColumn(key="description", label="Summary", data_type="text"),
            SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
        ]
        return "company_research", cols

    if any(k in low for k in ("product", "products", "laptop", "phone", "camera", "price", "pricing", "compare", "catalog", "store", "shop", "book")):
        cols = [
            SchemaColumn(key="product_name", label="Product Name", data_type="text", required=True),
            SchemaColumn(key="brand", label="Brand", data_type="text"),
            SchemaColumn(key="price", label="Price", data_type="text"),
            SchemaColumn(key="features", label="Features", data_type="text"),
            SchemaColumn(key="product_url", label="Product URL", data_type="url"),
            SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
        ]
        return "product_research", cols

    if any(k in low for k in ("job", "jobs", "hiring", "career", "careers", "role", "roles", "vacancy", "internship", "engineer")):
        cols = [
            SchemaColumn(key="job_title", label="Job Title", data_type="text", required=True),
            SchemaColumn(key="company", label="Company", data_type="text"),
            SchemaColumn(key="location", label="Location", data_type="text"),
            SchemaColumn(key="experience", label="Experience", data_type="text"),
            SchemaColumn(key="job_type", label="Job Type", data_type="text"),
            SchemaColumn(key="application_url", label="Application URL", data_type="url"),
            SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
        ]
        return "job_research", cols

    if has_form_intent and not any(k in low for k in ("extract", "research", "collect", "list", "scrape", "find")):
        cols = [
            SchemaColumn(key="field_name", label="Form Field", data_type="text", required=True),
            SchemaColumn(key="entered_value", label="Submitted Value", data_type="text"),
            SchemaColumn(key="status", label="Status", data_type="badge"),
            SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
        ]
        return "form_execution", cols

    # General research — dynamically adapt field labels from instruction keywords
    cols = [
        SchemaColumn(key="topic", label="Topic / Title", data_type="text", required=True),
        SchemaColumn(key="extracted_information", label="Extracted Information", data_type="text", required=True),
        SchemaColumn(key="relevant_details", label="Relevant Details", data_type="text"),
        SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True),
    ]
    return "general_research", cols


async def _discover_search_candidates(query: str, search_source: str, max_pages: int) -> tuple[str, list[str]]:
    """Resolve starting URL and optional candidate URLs for open-ended queries."""
    cse_key = settings.runtime_overrides.get("google_cse_api_key") or settings.google_cse_api_key
    cse_cx = settings.runtime_overrides.get("google_cse_cx") or settings.google_cse_cx

    if search_source == "google_cse" or (search_source == "google" and cse_key and cse_cx):
        if cse_key and cse_cx:
            try:
                async with httpx.AsyncClient(timeout=12.0) as client:
                    resp = await client.get(
                        "https://www.googleapis.com/customsearch/v1",
                        params={"key": cse_key, "cx": cse_cx, "q": query[:120], "num": min(10, max(3, max_pages + 2))},
                    )
                    resp.raise_for_status()
                    items = resp.json().get("items") or []
                    urls = [it.get("link") for it in items if it.get("link")]
                    if urls:
                        return urls[0], urls[1:max_pages]
            except Exception:
                pass

    if search_source == "google_news":
        rss_url = f"https://news.google.com/rss/search?q={quote_plus(query[:120])}&hl=en-US&gl=US&ceid=US:en"
        try:
            async with httpx.AsyncClient(timeout=12.0, follow_redirects=True) as client:
                resp = await client.get(rss_url)
                resp.raise_for_status()
                root = ET.fromstring(resp.text)
                links = [el.text.strip() for el in root.findall("./channel/item/link") if el.text]
                if links:
                    return links[0], links[1:max_pages]
        except Exception:
            pass
        return f"https://news.google.com/search?q={quote_plus(query[:120])}", []

    if search_source == "wikipedia":
        return f"https://en.wikipedia.org/w/index.php?search={quote_plus(query[:120])}", []

    return f"https://www.google.com/search?q={quote_plus(query[:120])}", []


def _build_dynamic_local_plan(
    instruction: str,
    target_url: Optional[str],
    form_data: dict[str, str],
    max_pages: int,
    search_source: str = "google",
) -> TaskPlanResult:
    detected_url = target_url or extract_url_from_text(instruction)
    task_type, schema = _infer_task_type_and_schema(instruction, form_data)
    low = instruction.lower()

    is_form_task = bool(form_data) or any(k in low for k in ("fill", "submit", "form", "register", "apply"))
    wants_pagination = max_pages > 1 and not is_form_task

    clean_query = URL_PATTERN.sub("", instruction).strip()
    if not detected_url:
        starting_url = f"https://www.google.com/search?q={quote_plus(clean_query[:120])}"
        interpretation = (
            f"Conduct autonomous web research for: '{instruction}'. "
            f"Since no direct URL was supplied, begin via live web search, navigate to relevant sources, "
            f"extract structured records matching {task_type.replace('_', ' ')}, validate fields, and deduplicate."
        )
    else:
        starting_url = detected_url if detected_url.startswith(("http://", "https://")) else f"https://{detected_url}"
        interpretation = (
            f"Navigate directly to {starting_url} to execute: '{instruction}'. "
            f"Inspect DOM, Accessibility Tree, and visual layout, handle any cookie consent banners, "
            + ("complete authorized form fields with verification, " if is_form_task else f"extract structured {task_type.replace('_', ' ')} records across up to {max_pages} pages, ")
            + "and validate and deduplicate outputs."
        )

    steps_raw: list[tuple[str, str]] = [
        ("Interpret user objective", f"Analyze instruction and define dynamic {task_type.replace('_', ' ')} schema."),
    ]
    if not detected_url:
        steps_raw.append(("Identify relevant websites", f"Search live web for sources matching: {clean_query[:80]}"))
    steps_raw.append(("Navigate to target website", f"Open {starting_url} in real Playwright browser."))
    steps_raw.append(("Inspect DOM, A11y tree & screenshot", "Analyze page structure, interactive controls, overlays, and cookie banners."))

    if is_form_task:
        steps_raw.append(("Locate and fill authorized form fields", "Map provided form values to accessible inputs and verify values."))
        steps_raw.append(("Verify submission authorization", "Pause for explicit user approval before final form submission if required."))
    else:
        steps_raw.append(("Extract structured records", "Capture grounded records with source URLs and verbatim evidence."))
        if wants_pagination:
            steps_raw.append(("Navigate through additional pages", f"Follow pagination or load-more controls (up to {max_pages} pages)."))
        steps_raw.append(("Validate extracted records", "Check required fields, mark missing info, and verify provenance."))
        steps_raw.append(("Remove duplicate records", "Deduplicate across pages using normalized keys and similarity."))

    steps_raw.append(("Organize and present final output", "Finalize synchronized JSON model and human-readable workspace view."))

    plan = [
        PlanStep(step_number=i + 1, title=title, description=desc)
        for i, (title, desc) in enumerate(steps_raw)
    ]

    return TaskPlanResult(
        task_type=task_type,
        task_interpretation=interpretation,
        starting_url=starting_url,
        execution_plan=plan,
        output_schema=schema,
        search_query=clean_query if not detected_url else None,
    )


async def generate_task_plan(
    instruction: str,
    target_url: Optional[str],
    form_data: dict[str, str],
    max_pages: int,
    llm: MultimodalLLMClient,
    search_source: str = "google",
) -> TaskPlanResult:
    """Dynamically generate task interpretation, execution plan, and output schema."""
    fallback = _build_dynamic_local_plan(instruction, target_url, form_data, max_pages, search_source=search_source)
    if not target_url and not extract_url_from_text(instruction) and fallback.search_query:
        resolved_start, candidates = await _discover_search_candidates(fallback.search_query, search_source, max_pages)
        fallback.starting_url = resolved_start
        fallback.candidate_urls = candidates
        for step in fallback.execution_plan:
            if "Navigate to target website" in step.title:
                step.description = f"Open {resolved_start} in real Playwright browser."
    if not llm.is_remote_enabled:
        return fallback

    system_prompt = (
        "You are WebPilot AI's Task Planner. Given a user's natural-language browser automation objective, "
        "return a strict JSON object with:\n"
        "- task_type: concise snake_case category (e.g. company_research, product_research, job_research, form_execution, general_research)\n"
        "- task_interpretation: clear 1-2 sentence explanation of the exact objective\n"
        "- starting_url: valid https:// or http:// URL to open first (use user's URL if given, or https://www.google.com/search?q=<url_encoded_query> for open web research)\n"
        "- execution_plan: array of 5-9 objects {title, description} tailored specifically to this task (never generic fixed steps)\n"
        "- output_schema: array of 3-7 objects {key, label, data_type ('text'|'url'|'number'|'list'|'badge'), required (boolean)} tailored to this task, always including source_url"
    )
    user_prompt = json.dumps({
        "instruction": instruction,
        "target_url": target_url,
        "has_form_data": bool(form_data),
        "form_keys": list(form_data.keys()),
        "max_pages": max_pages,
    })

    try:
        res = await llm.complete_json(system_prompt, user_prompt, temperature=0.1)
        plan_items = res.get("execution_plan") or []
        schema_items = res.get("output_schema") or []

        plan = [
            PlanStep(
                step_number=idx + 1,
                title=str(item.get("title", f"Step {idx + 1}"))[:90],
                description=str(item.get("description", ""))[:220],
            )
            for idx, item in enumerate(plan_items)
            if isinstance(item, dict) and item.get("title")
        ]
        schema = [
            SchemaColumn(
                key=re.sub(r"[^a-z0-9_]+", "_", str(col.get("key", f"field_{i}")).lower()).strip("_") or f"field_{i}",
                label=str(col.get("label", col.get("key", f"Field {i}"))),
                data_type=col.get("data_type", "text") if col.get("data_type") in {"text", "url", "number", "list", "badge"} else "text",
                required=bool(col.get("required", False)),
            )
            for i, col in enumerate(schema_items)
            if isinstance(col, dict)
        ]

        if not any(c.key == "source_url" for c in schema):
            schema.append(SchemaColumn(key="source_url", label="Source URL", data_type="url", required=True))

        starting_url = str(res.get("starting_url") or fallback.starting_url).strip()
        if target_url:
            starting_url = target_url if target_url.startswith(("http://", "https://")) else f"https://{target_url}"
        elif not starting_url.startswith(("http://", "https://")):
            starting_url = fallback.starting_url

        return TaskPlanResult(
            task_type=str(res.get("task_type") or fallback.task_type),
            task_interpretation=str(res.get("task_interpretation") or fallback.task_interpretation),
            starting_url=starting_url,
            execution_plan=plan or fallback.execution_plan,
            output_schema=schema or fallback.output_schema,
            search_query=fallback.search_query,
        )
    except Exception:
        return fallback


async def decide_next_action(
    instruction: str,
    obs: PageObservation,
    llm: MultimodalLLMClient,
    history_summary: list[dict[str, Any]],
    pages_visited_count: int,
    records_collected_count: int,
    max_pages: int,
    form_data: dict[str, str],
    already_extracted_urls: set[str],
    cookie_handled_urls: set[str],
) -> dict[str, Any]:
    """Decide the next grounded browser action using DOM + A11y + Visual Screenshot."""
    # Safety check: CAPTCHA / human verification always pauses first
    if obs.requires_human_verification:
        return {
            "action": "request_human_verification",
            "reasoning": obs.verification_reason or "Human verification detected on page.",
        }

    # Cookie banner check before interacting
    if obs.cookie_banner and obs.url not in cookie_handled_urls:
        return {
            "action": "handle_cookie_banner",
            "reasoning": "Cookie consent banner is obstructing or present on the page; handle according to policy.",
        }

    if llm.is_remote_enabled:
        system_prompt = (
            "You are WebPilot AI's Multimodal Browser Action Agent. "
            "You receive a Set-of-Mark annotated screenshot (with numbered boxes [1], [2], ...), "
            "DOM interactive elements, Accessibility Tree excerpt, and page summary.\n"
            "Return strict JSON with:\n"
            "- action: one of ['extract', 'click', 'type', 'select', 'scroll', 'paginate_next', 'fill_form', 'navigate', 'complete']\n"
            "- reasoning: concise explanation referencing DOM/A11y/visual cues\n"
            "- som_id: integer ID of element when action is click/type/select\n"
            "- text: text to type when action is type or select\n"
            "- press_enter: boolean (optional for type)\n"
            "- url: URL when action is navigate\n"
            "- submit_form: boolean (only for fill_form)\n"
            "Rules:\n"
            "1. If the current page contains relevant tables, listings, cards, or article content not yet extracted from this URL, choose 'extract' first.\n"
            "2. If this is a search results page (e.g. Google Search) and records haven't been gathered from target pages, click relevant organic result links or extract search items.\n"
            "3. If form_data is provided and a matching form is visible on the page, choose 'fill_form'.\n"
            "4. After extracting the current page, if pagination ('Next', 'Load more') is available and pages_visited < max_pages, choose 'paginate_next'.\n"
            "5. Choose 'complete' once objective is satisfied or no further useful pages/actions remain."
        )
        user_prompt = json.dumps({
            "instruction": instruction,
            "pages_visited_count": pages_visited_count,
            "max_pages": max_pages,
            "records_collected_count": records_collected_count,
            "current_url_already_extracted": obs.url in already_extracted_urls,
            "form_data_keys": list(form_data.keys()),
            "recent_actions": history_summary[-6:],
            "page_context": obs.to_llm_context(),
        })
        try:
            decision = await llm.complete_json(
                system_prompt,
                user_prompt,
                image_b64=obs.annotated_screenshot_b64,
                image_mime="image/jpeg",
                temperature=0.1,
            )
            if decision.get("action"):
                return decision
        except Exception:
            pass

    # Deterministic DOM + A11y grounded fallback decision engine
    has_structured_content = bool(obs.tables or obs.cards or len(obs.dom_data.get("body_text_excerpt", "")) > 180)
    is_search_page = "google." in obs.website.lower() or "search" in obs.url.lower()

    if form_data and obs.forms:
        return {
            "action": "fill_form",
            "submit_form": True,
            "reasoning": f"Detected {len(obs.forms)} form(s) on {obs.website} matching provided form fields.",
        }

    if obs.url not in already_extracted_urls and has_structured_content:
        return {
            "action": "extract",
            "reasoning": (
                f"Observed {len(obs.tables)} table(s), {len(obs.cards)} card/list item(s), "
                f"and {obs.a11y_nodes_count} accessibility nodes on {obs.website}; extracting grounded records."
            ),
        }

    # If on search results page and we already extracted search page or want deeper result pages
    if is_search_page and pages_visited_count < max_pages:
        visited_urls = {h.get("url") for h in history_summary if h.get("url")}
        skip_hosts = ("google.com", "gstatic.com", "googleusercontent.com", "accounts.google.", "support.google.", "policies.google.")
        skip_wiki_paths = ("Special:", "Help:", "Wikipedia:", "Portal:", "Talk:", "File:", "Category:", "action=edit")
        for el in obs.interactive_elements:
            href = el.get("href") or ""
            label = (el.get("label") or "").strip()
            ctx = (el.get("context") or "").lower()
            if ctx in {"nav", "header", "footer"}:
                continue
            if (
                el.get("tag") == "a"
                and href.startswith("http")
                and "#" not in href.split("/")[-1]
                and not any(host in href.lower() for host in skip_hosts)
                and not any(wp in href for wp in skip_wiki_paths)
                and href not in visited_urls
                and href not in already_extracted_urls
                and len(label) > 6
            ):
                return {
                    "action": "click",
                    "som_id": el["som_id"],
                    "reasoning": f"Follow relevant search result link '{label[:60]}' ({href[:60]}).",
                }

    if obs.pagination_links and pages_visited_count < max_pages:
        next_link = next((p for p in obs.pagination_links if p.get("is_next")), obs.pagination_links[0])
        return {
            "action": "paginate_next",
            "selector": next_link.get("selector"),
            "text": next_link.get("text"),
            "reasoning": f"Pagination control '{next_link.get('text', 'Next')}' detected; advancing to next page.",
        }

    # Check if there's more content below fold
    scroll_y = obs.dom_data.get("scroll_y", 0)
    scroll_h = obs.dom_data.get("scroll_height", 0)
    vh = obs.dom_data.get("viewport_height", 800)
    recent_scrolls = sum(1 for h in history_summary[-2:] if h.get("action_type") == "scroll")
    if scroll_y + vh + 120 < scroll_h and recent_scrolls < 1 and records_collected_count == 0:
        return {
            "action": "scroll",
            "direction": "down",
            "reasoning": "Additional below-the-fold page content detected; scrolling down to inspect.",
        }

    return {
        "action": "complete",
        "reasoning": f"Completed page inspection and extraction across {pages_visited_count} visited page(s).",
    }
