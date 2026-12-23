"""Multimodal browser perception: DOM Tree, Accessibility Tree, and Visual Screenshot Grounding."""

from __future__ import annotations

import base64
import hashlib
import io
import re
from dataclasses import dataclass, field
from typing import Any, Optional
from urllib.parse import urlparse

from PIL import Image, ImageDraw
from playwright.async_api import Page


DOM_INSPECTION_JS = r"""
() => {
  const vw = window.innerWidth || 1280;
  const vh = window.innerHeight || 800;

  const isVisible = (el) => {
    if (!el || !el.getBoundingClientRect) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || parseFloat(style.opacity) === 0) {
      return false;
    }
    const r = el.getBoundingClientRect();
    return r.width > 2 && r.height > 2;
  };

  const inViewport = (r) => {
    return r.bottom >= 0 && r.right >= 0 && r.top <= vh && r.left <= vw;
  };

  const buildSelector = (el) => {
    if (el.id) return '#' + CSS.escape(el.id);
    const dataTestId = el.getAttribute('data-testid') || el.getAttribute('data-test');
    if (dataTestId) return `[data-testid="${dataTestId.replace(/"/g, '\\"')}"]`;
    const parts = [];
    let cur = el;
    while (cur && cur.nodeType === 1 && parts.length < 4) {
      let part = cur.tagName.toLowerCase();
      if (cur.id) {
        parts.unshift('#' + CSS.escape(cur.id));
        break;
      }
      const siblings = cur.parentElement ? Array.from(cur.parentElement.children).filter(c => c.tagName === cur.tagName) : [];
      if (siblings.length > 1) {
        const idx = siblings.indexOf(cur) + 1;
        part += `:nth-of-type(${idx})`;
      }
      parts.unshift(part);
      cur = cur.parentElement;
    }
    return parts.join(' > ');
  };

  const cleanText = (txt, maxLen = 160) => {
    return (txt || '').replace(/\s+/g, ' ').trim().slice(0, maxLen);
  };

  const findLabelForInput = (el) => {
    if (el.getAttribute('aria-label')) return cleanText(el.getAttribute('aria-label'), 80);
    if (el.id) {
      const lbl = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (lbl) return cleanText(lbl.innerText, 80);
    }
    const parentLabel = el.closest('label');
    if (parentLabel) return cleanText(parentLabel.innerText, 80);
    return cleanText(el.placeholder || el.name || '', 80);
  };

  const interactiveSelector = [
    'a[href]', 'button', 'input', 'select', 'textarea',
    '[role="button"]', '[role="link"]', '[role="textbox"]',
    '[role="combobox"]', '[role="checkbox"]', '[role="tab"]'
  ].join(',');

  const interactive = [];
  const seen = new Set();
  for (const el of document.querySelectorAll(interactiveSelector)) {
    if (interactive.length >= 90) break;
    if (!isVisible(el)) continue;
    const r = el.getBoundingClientRect();
    const tag = el.tagName.toLowerCase();
    const role = el.getAttribute('role') || (tag === 'a' ? 'link' : tag === 'button' ? 'button' : tag);
    const label = tag === 'input' || tag === 'textarea' || tag === 'select'
      ? findLabelForInput(el)
      : cleanText(el.getAttribute('aria-label') || el.innerText || el.title || el.getAttribute('alt') || '', 100);
    const href = tag === 'a' ? (el.href || el.getAttribute('href') || '') : '';
    const sig = `${tag}|${role}|${label}|${Math.round(r.left)}|${Math.round(r.top)}`;
    if (seen.has(sig)) continue;
    seen.add(sig);

    const parentSection = el.closest('nav, header, footer, main, form, dialog, [role="dialog"], section, article');
    const contextHint = parentSection ? (parentSection.getAttribute('aria-label') || parentSection.tagName.toLowerCase()) : 'body';

    interactive.push({
      som_id: interactive.length + 1,
      tag,
      role,
      type: el.getAttribute('type') || '',
      name: el.getAttribute('name') || '',
      label,
      value: (tag === 'input' || tag === 'textarea' || tag === 'select') ? cleanText(el.value || '', 80) : '',
      placeholder: el.getAttribute('placeholder') || '',
      href,
      disabled: !!el.disabled || el.getAttribute('aria-disabled') === 'true',
      in_viewport: inViewport(r),
      context: contextHint,
      selector: buildSelector(el),
      box: {
        x: Math.round(r.left),
        y: Math.round(r.top),
        width: Math.round(r.width),
        height: Math.round(r.height)
      }
    });
  }

  // Cookie banner detection (ignore footers/policy links; require real consent action buttons)
  let cookieBanner = null;
  const bannerCandidates = Array.from(document.querySelectorAll('[role="dialog"], [aria-modal="true"], [id*="cookie" i], [class*="cookie" i], [id*="consent" i], [class*="consent" i]'));
  for (const el of bannerCandidates) {
    if (!isVisible(el)) continue;
    if (el.tagName === 'FOOTER' || el.closest('footer')) continue;
    const r = el.getBoundingClientRect();
    if (r.height > vh * 0.85 && !el.matches('[role="dialog"], [aria-modal="true"]')) continue;
    const txt = cleanText(el.innerText, 500).toLowerCase();
    if (/(cookie|consent|gdpr|privacy preference|we use cookies|accept all|reject all)/i.test(txt)) {
      const btns = Array.from(el.querySelectorAll('button, a[role="button"], input[type="button"], input[type="submit"]'))
        .filter(isVisible)
        .map(b => ({
          text: cleanText(b.innerText || b.value || b.getAttribute('aria-label') || '', 60),
          selector: buildSelector(b)
        }))
        .filter(b => b.text.length > 0 && /(accept|reject|decline|allow|agree|necessary|essential|dismiss|close|got it|ok|deny|refuse|continue)/i.test(b.text));
      if (btns.length > 0) {
        cookieBanner = {
          text: cleanText(el.innerText, 240),
          selector: buildSelector(el),
          buttons: btns.slice(0, 8)
        };
        break;
      }
    }
  }

  // Pagination detection
  const paginationLinks = [];
  for (const el of document.querySelectorAll('a, button')) {
    if (!isVisible(el)) continue;
    const text = cleanText(el.innerText || el.getAttribute('aria-label') || el.title || '', 50);
    const rel = (el.getAttribute('rel') || '').toLowerCase();
    const cls = (el.className || '').toString().toLowerCase();
    if (
      rel === 'next' ||
      /^(next|next page|load more|show more|more results|›|»|>)$/i.test(text) ||
      (/\b(next|pagination)\b/i.test(cls) && /(next|more|›|»|\d+)/i.test(text))
    ) {
      paginationLinks.push({
        text: text || 'Next',
        href: el.href || '',
        selector: buildSelector(el),
        is_next: rel === 'next' || /next|more|›|»/i.test(text)
      });
    }
  }

  // Forms detection
  const forms = [];
  for (const form of document.querySelectorAll('form')) {
    if (!isVisible(form)) continue;
    const fields = Array.from(form.querySelectorAll('input, select, textarea'))
      .filter(f => isVisible(f) && (f.getAttribute('type') || '').toLowerCase() !== 'hidden')
      .map(f => ({
        tag: f.tagName.toLowerCase(),
        type: f.getAttribute('type') || 'text',
        name: f.getAttribute('name') || '',
        label: findLabelForInput(f),
        required: !!f.required || f.getAttribute('aria-required') === 'true',
        value: cleanText(f.value || '', 80),
        selector: buildSelector(f)
      }));
    const submitBtn = form.querySelector('button[type="submit"], input[type="submit"], button:not([type])');
    forms.push({
      selector: buildSelector(form),
      action: form.getAttribute('action') || '',
      fields: fields.slice(0, 20),
      submit_selector: submitBtn ? buildSelector(submitBtn) : '',
      submit_text: submitBtn ? cleanText(submitBtn.innerText || submitBtn.value || 'Submit', 50) : ''
    });
  }

  // Tables extraction
  const tables = [];
  for (const tbl of document.querySelectorAll('table')) {
    if (!isVisible(tbl) || tables.length >= 6) continue;
    const headers = Array.from(tbl.querySelectorAll('thead th, tr:first-child th'))
      .map(th => cleanText(th.innerText, 80))
      .filter(Boolean);
    const rows = [];
    const trList = tbl.querySelectorAll('tbody tr, tr');
    for (const tr of trList) {
      const cells = Array.from(tr.querySelectorAll('td')).map(td => {
        const link = td.querySelector('a[href]');
        return {
          text: cleanText(td.innerText, 240),
          href: link ? link.href : ''
        };
      });
      if (cells.length > 0 && cells.some(c => c.text)) {
        rows.push(cells);
      }
      if (rows.length >= 50) break;
    }
    if (rows.length > 0) {
      tables.push({ headers, rows });
    }
  }

  // Repeating card / list / article structures for dynamic content extraction
  const cardGroups = [];
  const containerSelectors = ['main', 'section', '[role="main"]', '.results', '.grid', '.list', 'ul', 'ol', 'body'];
  const seenCardText = new Set();
  const candidateItems = document.querySelectorAll('article, [class*="card" i], [class*="item" i], [class*="company" i], [class*="product" i], [class*="job" i], [class*="result" i], [data-record], li');
  const extractedItems = [];
  for (const item of candidateItems) {
    if (!isVisible(item) || extractedItems.length >= 50) continue;
    if (item.closest('nav, header, footer, aside, [role="navigation"], .sidebar, .toc, .mw-portlet, #mw-panel')) continue;
    const text = cleanText(item.innerText, 500);
    if (text.length < 18 || seenCardText.has(text)) continue;
    // Skip giant wrapper containers that hold many sub-cards
    if (item.querySelectorAll('article, [class*="card" i], [data-record]').length > 1) continue;
    seenCardText.add(text);

    const heading = item.querySelector('h1, h2, h3, h4, strong, [class*="title" i], [class*="name" i]');
    const links = Array.from(item.querySelectorAll('a[href]')).slice(0, 4).map(a => ({
      text: cleanText(a.innerText, 80),
      href: a.href
    }));
    const metaFields = {};
    for (const el of item.querySelectorAll('[data-field], dd, span, p, div, li')) {
      const df = el.getAttribute('data-field');
      if (df) {
        metaFields[df] = cleanText(el.innerText, 200);
      }
    }
    const lines = (item.innerText || '').split('\n').map(s => s.trim()).filter(Boolean).slice(0, 10);
    extractedItems.push({
      title: heading ? cleanText(heading.innerText, 120) : (lines[0] || ''),
      lines,
      text,
      links,
      data_fields: metaFields
    });
  }

  // Headings & main readable sections (for informational/article pages)
  const headings = Array.from(document.querySelectorAll('h1, h2, h3'))
    .filter(isVisible)
    .slice(0, 20)
    .map(h => ({ level: h.tagName.toLowerCase(), text: cleanText(h.innerText, 120) }));

  const sections = [];
  const mainRoot = document.querySelector('#mw-content-text, main, article, [role="main"]') || document.body;
  if (mainRoot) {
    let curHeading = cleanText(document.querySelector('h1')?.innerText || document.title || 'Overview', 120);
    let curParas = [];
    for (const node of mainRoot.querySelectorAll('h1, h2, h3, p')) {
      if (!isVisible(node) || node.closest('nav, header, footer, aside, .toc, .mw-editsection')) continue;
      const tag = node.tagName.toLowerCase();
      if (tag === 'h1' || tag === 'h2' || tag === 'h3') {
        if (curParas.length > 0) {
          sections.push({ heading: curHeading, summary: curParas[0], details: curParas.slice(1, 3).join(' ') });
          curParas = [];
        }
        const hTxt = cleanText(node.innerText.replace(/\[edit\]/gi, ''), 120);
        if (hTxt) curHeading = hTxt;
      } else if (tag === 'p') {
        const pTxt = cleanText(node.innerText, 420);
        if (pTxt.length >= 45) curParas.push(pTxt);
      }
      if (sections.length >= 15) break;
    }
    if (curParas.length > 0 && sections.length < 15) {
      sections.push({ heading: curHeading, summary: curParas[0], details: curParas.slice(1, 3).join(' ') });
    }
  }

  const bodyText = cleanText(document.body ? document.body.innerText : '', 6000);

  // CAPTCHA / human verification detection (only visible widgets or explicit challenge pages)
  const captchaEls = Array.from(document.querySelectorAll(
    'iframe[src*="recaptcha" i], iframe[src*="hcaptcha" i], iframe[src*="turnstile" i], iframe[title*="challenge" i], .g-recaptcha, .h-captcha, .cf-turnstile'
  ));
  const hasVisibleCaptcha = captchaEls.some(el => {
    if (!isVisible(el)) return false;
    const r = el.getBoundingClientRect();
    return r.width >= 40 && r.height >= 40;
  });
  const isSorryPage = /\/sorry\//i.test(window.location.pathname) || /unusual traffic/i.test(bodyText);
  const bodyLower = bodyText.toLowerCase();
  const hasVerificationPrompt = hasVisibleCaptcha || isSorryPage || /(verify you are human|complete the captcha|security check required|human verification|are you a robot)/i.test(bodyLower);

  return {
    url: window.location.href,
    title: document.title || '',
    ready_state: document.readyState,
    scroll_y: Math.round(window.scrollY),
    scroll_height: document.documentElement ? document.documentElement.scrollHeight : 0,
    viewport_width: vw,
    viewport_height: vh,
    total_dom_elements: document.querySelectorAll('*').length,
    interactive_elements: interactive,
    cookie_banner: cookieBanner,
    pagination_links: paginationLinks.slice(0, 8),
    forms: forms.slice(0, 6),
    tables,
    cards: extractedItems,
    sections,
    headings,
    body_text_excerpt: bodyText,
    requires_human_verification: hasVerificationPrompt,
    verification_reason: (hasVisibleCaptcha || isSorryPage)
      ? 'CAPTCHA or anti-bot verification widget detected on page.'
      : (hasVerificationPrompt ? 'Human verification prompt detected on page.' : null)
  };
}
"""


@dataclass
class PageObservation:
    """Combined multimodal snapshot of the live browser page."""

    url: str
    website: str
    title: str
    dom_data: dict[str, Any]
    a11y_snapshot: str
    a11y_nodes_count: int
    screenshot_bytes: bytes
    screenshot_b64: str
    annotated_screenshot_b64: str
    dom_hash: str
    interactive_elements: list[dict[str, Any]] = field(default_factory=list)
    cookie_banner: Optional[dict[str, Any]] = None
    pagination_links: list[dict[str, Any]] = field(default_factory=list)
    forms: list[dict[str, Any]] = field(default_factory=list)
    tables: list[dict[str, Any]] = field(default_factory=list)
    cards: list[dict[str, Any]] = field(default_factory=list)
    requires_human_verification: bool = False
    verification_reason: Optional[str] = None

    def to_llm_context(self) -> dict[str, Any]:
        """Compact multimodal context dictionary for LLM reasoning."""
        compact_elements = [
            {
                "som_id": el["som_id"],
                "role": el["role"],
                "tag": el["tag"],
                "label": el["label"],
                "type": el["type"],
                "value": el["value"],
                "href": el["href"][:120] if el["href"] else "",
                "in_viewport": el["in_viewport"],
                "context": el["context"],
            }
            for el in self.interactive_elements[:45]
        ]
        return {
            "url": self.url,
            "title": self.title,
            "scroll_y": self.dom_data.get("scroll_y", 0),
            "scroll_height": self.dom_data.get("scroll_height", 0),
            "viewport_height": self.dom_data.get("viewport_height", 800),
            "total_dom_elements": self.dom_data.get("total_dom_elements", 0),
            "a11y_nodes_count": self.a11y_nodes_count,
            "cookie_banner": self.cookie_banner,
            "pagination_links": self.pagination_links,
            "forms": self.forms,
            "headings": self.dom_data.get("headings", [])[:12],
            "interactive_elements": compact_elements,
            "a11y_snapshot_excerpt": self.a11y_snapshot[:3200],
            "tables_count": len(self.tables),
            "cards_count": len(self.cards),
            "body_text_excerpt": self.dom_data.get("body_text_excerpt", "")[:3200],
            "requires_human_verification": self.requires_human_verification,
        }


def annotate_screenshot_with_som(
    screenshot_bytes: bytes,
    interactive_elements: list[dict[str, Any]],
) -> str:
    """Draw Set-of-Mark numbered bounding boxes on interactive viewport elements."""
    img = Image.open(io.BytesIO(screenshot_bytes)).convert("RGBA")
    overlay = Image.new("RGBA", img.size, (0, 0, 0, 0))
    draw = ImageDraw.Draw(overlay)

    for el in interactive_elements[:45]:
        if not el.get("in_viewport"):
            continue
        box = el.get("box") or {}
        x = max(0, int(box.get("x", 0)))
        y = max(0, int(box.get("y", 0)))
        w = int(box.get("width", 0))
        h = int(box.get("height", 0))
        if w < 4 or h < 4:
            continue

        x2 = min(img.width - 1, x + w)
        y2 = min(img.height - 1, y + h)
        som_id = str(el["som_id"])

        role = el.get("role", "")
        if role in {"textbox", "combobox"} or el.get("tag") in {"input", "textarea", "select"}:
            color = (14, 116, 144, 230)  # teal for inputs
        elif role == "button" or el.get("tag") == "button":
            color = (180, 83, 9, 230)    # amber for buttons
        else:
            color = (29, 78, 216, 230)   # blue for links/other

        draw.rectangle([x, y, x2, y2], outline=color, width=2)
        tag_w = max(18, len(som_id) * 8 + 8)
        tag_h = 16
        tag_y = max(0, y - tag_h)
        draw.rectangle([x, tag_y, min(img.width - 1, x + tag_w), tag_y + tag_h], fill=color)
        draw.text((x + 4, tag_y + 2), som_id, fill=(255, 255, 255, 255))

    combined = Image.alpha_composite(img, overlay).convert("RGB")
    buf = io.BytesIO()
    combined.save(buf, format="JPEG", quality=82)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def extract_aria_refs(a11y_snapshot: str) -> dict[str, dict[str, str]]:
    """Parse Playwright AI-mode aria_snapshot lines into ref -> {role, name} mappings."""
    refs: dict[str, dict[str, str]] = {}
    pattern = re.compile(r'-\s+([a-zA-Z0-9_-]+)(?:\s+"([^"]*)")?.*\[ref=(e\d+)\]')
    for line in a11y_snapshot.splitlines():
        m = pattern.search(line)
        if m:
            refs[m.group(3)] = {
                "role": m.group(1),
                "name": m.group(2) or "",
            }
    return refs


async def capture_multimodal_observation(page: Page) -> PageObservation:
    """Inspect DOM tree, Accessibility Tree, and capture visual + SoM grounded screenshots."""
    dom_data = await page.evaluate(DOM_INSPECTION_JS)

    a11y_snapshot = ""
    try:
        a11y_snapshot = await page.aria_snapshot(boxes=True, mode="ai", timeout=6000)
    except Exception:
        try:
            a11y_snapshot = await page.aria_snapshot(timeout=6000)
        except Exception as exc:
            a11y_snapshot = f"# Accessibility snapshot unavailable: {exc}"

    a11y_nodes_count = sum(1 for line in a11y_snapshot.splitlines() if line.strip().startswith("-"))

    screenshot_bytes = await page.screenshot(type="png", full_page=False)
    screenshot_b64 = base64.b64encode(screenshot_bytes).decode("ascii")

    interactive = dom_data.get("interactive_elements", [])
    annotated_b64 = annotate_screenshot_with_som(screenshot_bytes, interactive)

    url = dom_data.get("url") or page.url
    parsed = urlparse(url)
    website = parsed.netloc or parsed.path or url
    title = dom_data.get("title") or ""

    hash_src = f"{url}|{title}|{len(interactive)}|{dom_data.get('body_text_excerpt', '')[:1200]}"
    dom_hash = hashlib.sha256(hash_src.encode("utf-8", errors="ignore")).hexdigest()[:16]

    return PageObservation(
        url=url,
        website=website,
        title=title,
        dom_data=dom_data,
        a11y_snapshot=a11y_snapshot,
        a11y_nodes_count=a11y_nodes_count,
        screenshot_bytes=screenshot_bytes,
        screenshot_b64=screenshot_b64,
        annotated_screenshot_b64=annotated_b64,
        dom_hash=dom_hash,
        interactive_elements=interactive,
        cookie_banner=dom_data.get("cookie_banner"),
        pagination_links=dom_data.get("pagination_links", []),
        forms=dom_data.get("forms", []),
        tables=dom_data.get("tables", []),
        cards=dom_data.get("cards", []),
        requires_human_verification=bool(dom_data.get("requires_human_verification")),
        verification_reason=dom_data.get("verification_reason"),
    )
