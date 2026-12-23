"""Real HTML test-bed routes for verifying cookie banners, dynamic DOM, pagination, deduplication, and forms."""

from __future__ import annotations

from html import escape as html_escape
from urllib.parse import parse_qs

from fastapi import APIRouter, Query, Request
from fastapi.responses import HTMLResponse

router = APIRouter(prefix="/sandbox", tags=["sandbox"])

COMPANIES_PAGES = {
    1: [
        {
            "company_name": "AetherCompute Labs",
            "website": "https://aethercompute.example.com",
            "location": "San Francisco, CA",
            "services": "Multimodal AI Inference, Custom LLM Fine-tuning",
        },
        {
            "company_name": "NordicVector Systems",
            "website": "https://nordicvector.example.com",
            "location": "Stockholm, Sweden",
            "services": "Enterprise RAG Pipelines, Vector Search Infrastructure",
        },
        {
            "company_name": "Kinetix Robotics AI",
            "website": "https://kinetixrobotics.example.com",
            "location": "Boston, MA",
            "services": "Warehouse Vision Agents, Autonomous Navigation",
        },
    ],
    2: [
        {
            "company_name": "NordicVector Systems",  # intentional cross-page duplicate to exercise deduplication
            "website": "https://nordicvector.example.com",
            "location": "Stockholm, Sweden",
            "services": "Enterprise RAG Pipelines, Vector Search Infrastructure",
        },
        {
            "company_name": "Veridian BioAI",
            "website": "https://veridianbio.example.com",
            "location": "London, UK",
            "services": "Protein Folding Models, Clinical Trial Analytics",
        },
        {
            "company_name": "Sahara Cloud Intelligence",
            "website": "https://saharacloud.example.com",
            "location": "Bengaluru, India",
            "services": "Automated QA Agents, Enterprise Document Extraction",
        },
    ],
    3: [
        {
            "company_name": "Helios Grid Analytics",
            "website": "https://heliosgrid.example.com",
            "location": "Austin, TX",
            "services": "Energy Forecasting Models, Smart Grid Optimization",
        },
        {
            "company_name": "StrataSynth AI",
            "website": "https://stratasynth.example.com",
            "location": "",  # intentional missing field to exercise validation flagging
            "services": "Synthetic Training Data, Compliance Auditing",
        },
    ],
}

PRODUCTS_PAGES = {
    1: [
        {
            "product_name": "ThinkStation Vision Pro 16",
            "brand": "AetherTech",
            "price": "$1,899",
            "features": "16-inch OLED, 32GB RAM, Local NPU Accelerator",
            "product_url": "https://store.example.com/thinkstation-pro-16",
        },
        {
            "product_name": "AeroBook Edge M4",
            "brand": "Lumina",
            "price": "$1,249",
            "features": "14-inch IPS, 24GB RAM, 18h Battery",
            "product_url": "https://store.example.com/aerobook-edge-m4",
        },
    ],
    2: [
        {
            "product_name": "AeroBook Edge M4",
            "brand": "Lumina",
            "price": "$1,249",
            "features": "14-inch IPS, 24GB RAM, 18h Battery",
            "product_url": "https://store.example.com/aerobook-edge-m4",
        },
        {
            "product_name": "CoreNode Mini Workstation",
            "brand": "Voxel",
            "price": "$949",
            "features": "Compact Desktop, 64GB Unified Memory, Dual 10GbE",
            "product_url": "https://store.example.com/corenode-mini",
        },
    ],
}

COOKIE_BANNER_HTML = """
<div id="cookie-consent-banner" role="dialog" aria-modal="true" aria-label="Cookie Consent"
     style="position:fixed;bottom:16px;right:16px;max-width:420px;background:#111827;color:#f9fafb;padding:16px;border-radius:8px;box-shadow:0 10px 25px rgba(0,0,0,0.3);z-index:9999;">
  <p style="margin:0 0 12px 0;font-size:13px;line-height:1.4;">
    We use essential cookies to operate this research directory and optional analytics cookies.
  </p>
  <div style="display:flex;gap:8px;justify-content:flex-end;">
    <button type="button" onclick="document.getElementById('cookie-consent-banner').remove()"
            style="padding:6px 12px;background:#374151;color:#fff;border:none;border-radius:4px;cursor:pointer;">
      Reject Non-Essential
    </button>
    <button type="button" onclick="document.getElementById('cookie-consent-banner').remove()"
            style="padding:6px 12px;background:#2563eb;color:#fff;border:none;border-radius:4px;cursor:pointer;">
      Accept All
    </button>
  </div>
</div>
"""


@router.get("/companies", response_class=HTMLResponse)
async def sandbox_companies(page: int = Query(1, ge=1, le=3)) -> str:
    items = COMPANIES_PAGES.get(page, [])
    cards_html = "\n".join(
        f"""
        <article class="company-card" style="border:1px solid #e5e7eb;border-radius:8px;padding:16px;background:#fff;">
          <h2 style="margin:0 0 8px 0;font-size:18px;">{c['company_name']}</h2>
          <p data-field="location" style="margin:4px 0;color:#4b5563;"><strong>Location:</strong> {c['location'] or 'Not listed'}</p>
          <p data-field="services" style="margin:4px 0;color:#374151;"><strong>Services:</strong> {c['services']}</p>
          <p style="margin:8px 0 0 0;"><a href="{c['website']}" data-field="website">{c['website']}</a></p>
        </article>
        """
        for c in items
    )
    next_link = (
        f'<a rel="next" href="/sandbox/companies?page={page + 1}" style="padding:8px 14px;border:1px solid #d1d5db;border-radius:6px;text-decoration:none;color:#111827;">Next Page</a>'
        if page < 3
        else '<span style="color:#9ca3af;">End of directory</span>'
    )
    prev_link = (
        f'<a rel="prev" href="/sandbox/companies?page={page - 1}" style="padding:8px 14px;border:1px solid #d1d5db;border-radius:6px;text-decoration:none;color:#111827;">Previous</a>'
        if page > 1
        else ""
    )
    banner = COOKIE_BANNER_HTML if page == 1 else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Global AI Companies Directory - Page {page}</title></head>
<body style="font-family:system-ui,sans-serif;background:#f8fafc;color:#0f172a;margin:0;padding:24px;">
  <main style="max-width:900px;margin:0 auto;">
    <h1>Global AI Companies Directory (Page {page} of 3)</h1>
    <p style="color:#475569;">Verified enterprise AI vendors, locations, and core technical capabilities.</p>
    <section style="display:grid;gap:14px;margin-top:18px;">
      {cards_html}
    </section>
    <nav aria-label="Pagination" style="display:flex;gap:12px;align-items:center;margin-top:22px;">
      {prev_link}
      <span>Page {page} of 3</span>
      {next_link}
    </nav>
  </main>
  {banner}
</body>
</html>"""


@router.get("/products", response_class=HTMLResponse)
async def sandbox_products(page: int = Query(1, ge=1, le=2)) -> str:
    items = PRODUCTS_PAGES.get(page, [])
    rows_html = "\n".join(
        f"""
        <tr>
          <td>{p['product_name']}</td>
          <td>{p['brand']}</td>
          <td>{p['price']}</td>
          <td>{p['features']}</td>
          <td><a href="{p['product_url']}">View Spec</a></td>
        </tr>
        """
        for p in items
    )
    next_link = (
        f'<a rel="next" href="/sandbox/products?page={page + 1}">Next</a>'
        if page < 2
        else ""
    )
    banner = COOKIE_BANNER_HTML if page == 1 else ""
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Workstation Product Catalog - Page {page}</title></head>
<body style="font-family:system-ui,sans-serif;background:#f8fafc;color:#0f172a;padding:24px;">
  <main style="max-width:960px;margin:0 auto;">
    <h1>Workstation Hardware Catalog (Page {page} of 2)</h1>
    <table style="width:100%;border-collapse:collapse;background:#fff;margin-top:16px;">
      <thead>
        <tr style="background:#f1f5f9;text-align:left;">
          <th style="padding:10px;border:1px solid #e2e8f0;">Product Name</th>
          <th style="padding:10px;border:1px solid #e2e8f0;">Brand</th>
          <th style="padding:10px;border:1px solid #e2e8f0;">Price</th>
          <th style="padding:10px;border:1px solid #e2e8f0;">Features</th>
          <th style="padding:10px;border:1px solid #e2e8f0;">Product URL</th>
        </tr>
      </thead>
      <tbody>{rows_html}</tbody>
    </table>
    <div style="margin-top:16px;">{next_link}</div>
  </main>
  {banner}
</body>
</html>"""


@router.get("/form", response_class=HTMLResponse)
async def sandbox_form() -> str:
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Authorized Research Intake Form</title></head>
<body style="font-family:system-ui,sans-serif;background:#f8fafc;color:#0f172a;padding:24px;">
  <main style="max-width:560px;margin:0 auto;background:#fff;padding:24px;border:1px solid #e2e8f0;border-radius:8px;">
    <h1>Authorized Research Intake Form</h1>
    <p style="color:#475569;">Submit authorized contact and research topic details.</p>
    <form method="post" action="/sandbox/form" style="display:grid;gap:12px;">
      <label>Full Name <input name="full_name" type="text" required style="width:100%;padding:8px;margin-top:4px;"></label>
      <label>Email <input name="email" type="email" required style="width:100%;padding:8px;margin-top:4px;"></label>
      <label>Organization <input name="organization" type="text" style="width:100%;padding:8px;margin-top:4px;"></label>
      <label>Research Topic <textarea name="research_topic" rows="3" style="width:100%;padding:8px;margin-top:4px;"></textarea></label>
      <button type="submit" style="padding:10px 16px;background:#0f172a;color:#fff;border:none;border-radius:6px;cursor:pointer;">
        Submit Research Request
      </button>
    </form>
  </main>
  {COOKIE_BANNER_HTML}
</body>
</html>"""


@router.post("/form", response_class=HTMLResponse)
async def sandbox_form_submit(request: Request) -> str:
    raw_body = (await request.body()).decode("utf-8", errors="ignore")
    parsed = parse_qs(raw_body)
    full_name = html_escape((parsed.get("full_name") or [""])[0])
    email = html_escape((parsed.get("email") or [""])[0])
    organization = html_escape((parsed.get("organization") or [""])[0])
    research_topic = html_escape((parsed.get("research_topic") or [""])[0])
    return f"""<!DOCTYPE html>
<html lang="en">
<head><meta charset="utf-8"><title>Submission Confirmed</title></head>
<body style="font-family:system-ui,sans-serif;background:#f8fafc;color:#0f172a;padding:24px;">
  <main style="max-width:560px;margin:0 auto;background:#fff;padding:24px;border:1px solid #cbd5e1;border-radius:8px;">
    <h1>Form Submission Confirmed</h1>
    <p>Recorded submission for <strong>{full_name}</strong> ({email}) from <strong>{organization}</strong>.</p>
    <p>Topic: {research_topic}</p>
  </main>
</body>
</html>"""
