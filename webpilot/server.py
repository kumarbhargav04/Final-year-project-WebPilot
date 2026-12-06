"""FastAPI application and WebSocket live stream server for WebPilot AI."""

from __future__ import annotations

import asyncio
from pathlib import Path
from typing import Any, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel

from webpilot.agent.runner import TaskRunnerManager
from webpilot.config import settings
from webpilot.demo_targets import router as sandbox_router
from webpilot.export.exporter import export_task_csv, export_task_json, export_task_xlsx
from webpilot.models import TaskCreateRequest, ValidationStatus
from webpilot.storage.db import TaskStore

STATIC_DIR = Path(__file__).resolve().parent / "static"
STATIC_DIR.mkdir(parents=True, exist_ok=True)

app = FastAPI(title="WebPilot AI", version="1.0.0")
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_methods=["*"],
    allow_headers=["*"],
)
app.include_router(sandbox_router)
app.mount("/static", StaticFiles(directory=str(STATIC_DIR)), name="static")

store = TaskStore(settings.db_path)
runner = TaskRunnerManager(store)


class ApprovalRequest(BaseModel):
    approved: bool = True


class SettingsUpdateRequest(BaseModel):
    llm_provider: Optional[str] = None
    gemini_api_key: Optional[str] = None
    gemini_model: Optional[str] = None
    openai_api_key: Optional[str] = None
    openai_model: Optional[str] = None
    anthropic_api_key: Optional[str] = None
    anthropic_model: Optional[str] = None
    openai_compatible_base_url: Optional[str] = None
    openai_compatible_api_key: Optional[str] = None
    openai_compatible_model: Optional[str] = None
    google_cse_api_key: Optional[str] = None
    google_cse_cx: Optional[str] = None


@app.middleware("http")
async def no_cache_static(request, call_next):
    response = await call_next(request)
    if request.url.path == "/" or request.url.path.startswith("/static/"):
        response.headers["Cache-Control"] = "no-store"
    return response


@app.get("/")
async def index() -> FileResponse:
    return FileResponse(STATIC_DIR / "index.html")


@app.get("/favicon.ico")
async def favicon() -> Response:
    svg = (
        '<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 32 32">'
        '<rect width="32" height="32" rx="6" fill="#0f172a"/>'
        '<text x="16" y="21" text-anchor="middle" font-family="sans-serif" '
        'font-size="13" font-weight="700" fill="#ffffff">WP</text></svg>'
    )
    return Response(content=svg, media_type="image/svg+xml")


@app.get("/api/health")
async def health() -> dict[str, Any]:
    effective = settings.get_effective_provider()
    return {
        "status": "ok",
        "app": settings.app_name,
        "effective_provider": effective,
        "effective_model": settings.get_model(effective),
        "configured_providers": {
            "gemini": bool(settings.get_api_key("gemini")),
            "openai": bool(settings.get_api_key("openai")),
            "anthropic": bool(settings.get_api_key("anthropic")),
            "openai_compatible": bool(settings.openai_compatible_base_url),
            "local": True,
        },
    }


@app.get("/api/settings")
async def get_settings() -> dict[str, Any]:
    effective = settings.get_effective_provider()
    return {
        "llm_provider": settings.runtime_overrides.get("llm_provider", settings.llm_provider),
        "effective_provider": effective,
        "effective_model": settings.get_model(effective),
        "gemini_model": settings.get_model("gemini"),
        "openai_model": settings.get_model("openai"),
        "anthropic_model": settings.get_model("anthropic"),
        "openai_compatible_base_url": settings.runtime_overrides.get(
            "openai_compatible_base_url", settings.openai_compatible_base_url
        ),
        "openai_compatible_model": settings.get_model("openai_compatible"),
        "has_keys": {
            "gemini": bool(settings.get_api_key("gemini")),
            "openai": bool(settings.get_api_key("openai")),
            "anthropic": bool(settings.get_api_key("anthropic")),
            "openai_compatible": bool(settings.get_api_key("openai_compatible")),
            "google_cse": bool(settings.runtime_overrides.get("google_cse_api_key") or settings.google_cse_api_key),
        },
        "google_cse_cx": settings.runtime_overrides.get("google_cse_cx", settings.google_cse_cx),
    }


@app.post("/api/settings")
async def update_settings(payload: SettingsUpdateRequest) -> dict[str, Any]:
    for field_name, val in payload.model_dump(exclude_none=True).items():
        if val != "":
            settings.runtime_overrides[field_name] = val
    return await get_settings()


@app.post("/api/tasks")
async def create_task(req: TaskCreateRequest) -> dict[str, Any]:
    doc = await runner.start_task(req)
    return doc.model_dump()


@app.get("/api/tasks")
async def list_tasks(limit: int = 25) -> dict[str, Any]:
    tasks = runner.list_tasks(limit=limit)
    summaries = [
        {
            "task_id": t.task_id,
            "created_at": t.created_at,
            "status": t.status.value,
            "user_instruction": t.user_instruction,
            "task_type": t.task_type,
            "unique_records": t.metrics.unique_records,
            "websites_visited": t.metrics.websites_visited,
        }
        for t in tasks
    ]
    return {"tasks": summaries}


@app.get("/api/tasks/{task_id}")
async def get_task(task_id: str) -> dict[str, Any]:
    doc = runner.get_task(task_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Task not found")
    return doc.model_dump()


@app.post("/api/tasks/{task_id}/pause")
async def pause_task(task_id: str) -> dict[str, Any]:
    doc = await runner.pause_task(task_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Active task not found")
    return doc.model_dump()


@app.post("/api/tasks/{task_id}/resume")
async def resume_task(task_id: str) -> dict[str, Any]:
    doc = await runner.resume_task(task_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Active task not found")
    return doc.model_dump()


@app.post("/api/tasks/{task_id}/approve")
async def approve_task_action(task_id: str, body: ApprovalRequest) -> dict[str, Any]:
    doc = await runner.approve_pending_action(task_id, body.approved)
    if not doc:
        raise HTTPException(status_code=404, detail="Active task not found")
    return doc.model_dump()


@app.post("/api/tasks/{task_id}/cancel")
async def cancel_task(task_id: str) -> dict[str, Any]:
    doc = await runner.cancel_task(task_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Active task not found")
    return doc.model_dump()


@app.post("/api/tasks/{task_id}/retry")
async def retry_task(task_id: str) -> dict[str, Any]:
    doc = await runner.retry_task(task_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Task not found")
    return doc.model_dump()


@app.post("/api/tasks/{task_id}/retry-visible")
async def retry_task_visible(task_id: str) -> dict[str, Any]:
    doc = await runner.retry_task(task_id, force_visible=True)
    if not doc:
        raise HTTPException(status_code=404, detail="Task not found")
    return doc.model_dump()


@app.post("/api/tasks/{task_id}/records/{record_id}/verify")
async def mark_record_verified(task_id: str, record_id: str) -> dict[str, Any]:
    doc = runner.get_task(task_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Task not found")
    found = False
    for rec in doc.records:
        if rec.record_id == record_id:
            rec.validation_status = ValidationStatus.VERIFIED
            found = True
            break
    if not found:
        raise HTTPException(status_code=404, detail="Record not found")
    doc = doc.recompute_metrics()
    store.save_task(doc)
    return doc.model_dump()


@app.get("/api/tasks/{task_id}/export/{fmt}")
async def export_task(task_id: str, fmt: str) -> Response:
    doc = runner.get_task(task_id)
    if not doc:
        raise HTTPException(status_code=404, detail="Task not found")

    fmt_low = fmt.lower()
    if fmt_low == "json":
        content = export_task_json(doc)
        return Response(
            content=content,
            media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="webpilot-{task_id}.json"'},
        )
    if fmt_low == "csv":
        content = export_task_csv(doc)
        return Response(
            content=content,
            media_type="text/csv; charset=utf-8",
            headers={"Content-Disposition": f'attachment; filename="webpilot-{task_id}.csv"'},
        )
    if fmt_low == "xlsx":
        content = export_task_xlsx(doc)
        return Response(
            content=content,
            media_type="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
            headers={"Content-Disposition": f'attachment; filename="webpilot-{task_id}.xlsx"'},
        )
    raise HTTPException(status_code=400, detail="Unsupported export format. Use json, csv, or xlsx.")


@app.websocket("/ws/tasks/{task_id}")
async def ws_task_stream(websocket: WebSocket, task_id: str) -> None:
    await websocket.accept()
    queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue()

    async def on_event(msg: dict[str, Any]) -> None:
        await queue.put(msg)

    runner.subscribe(task_id, on_event)
    try:
        current = runner.get_task(task_id)
        if current:
            await websocket.send_json({"type": "snapshot", "task": current.model_dump()})

        while True:
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=20.0)
                await websocket.send_json(msg)
            except asyncio.TimeoutError:
                await websocket.send_json({"type": "heartbeat"})
    except WebSocketDisconnect:
        pass
    finally:
        runner.unsubscribe(task_id, on_event)
