"""Core Pydantic models representing WebPilot AI's single validated source of truth."""

from __future__ import annotations

from datetime import datetime, timezone
from enum import Enum
from typing import Any, Literal, Optional
from uuid import uuid4

from pydantic import BaseModel, Field, model_validator


def utc_now_iso() -> str:
    """Return an ISO-8601 UTC timestamp string."""
    return datetime.now(timezone.utc).isoformat()


class TaskStatus(str, Enum):
    READY = "Ready"
    PLANNING = "Planning"
    RUNNING = "Running"
    PAUSED = "Paused"
    REQUIRES_HUMAN_VERIFICATION = "Requires Human Verification"
    COMPLETED = "Completed"
    FAILED = "Failed"
    CANCELLED = "Cancelled"


class StepStatus(str, Enum):
    PENDING = "pending"
    IN_PROGRESS = "in_progress"
    COMPLETED = "completed"
    FAILED = "failed"
    SKIPPED = "skipped"


class ActionStatus(str, Enum):
    COMPLETED = "completed"
    IN_PROGRESS = "in_progress"
    PENDING = "pending"
    FAILED = "failed"
    REQUIRES_APPROVAL = "requires_approval"


class ProvenanceType(str, Enum):
    DIRECTLY_EXTRACTED = "directly_extracted"
    INFERRED = "inferred"
    MISSING = "missing"
    VERIFIED = "verified"


class ValidationStatus(str, Enum):
    VALID = "valid"
    NEEDS_VALIDATION = "needs_validation"
    MISSING_INFO = "missing_info"
    VERIFIED = "verified"


class SchemaColumn(BaseModel):
    key: str
    label: str
    description: str = ""
    data_type: Literal["text", "url", "number", "list", "badge"] = "text"
    required: bool = False


class PlanStep(BaseModel):
    step_number: int
    title: str
    description: str = ""
    status: StepStatus = StepStatus.PENDING
    started_at: Optional[str] = None
    completed_at: Optional[str] = None


class VisitedPage(BaseModel):
    page_id: str = Field(default_factory=lambda: f"pg_{uuid4().hex[:8]}")
    url: str
    title: str = ""
    visited_at: str = Field(default_factory=utc_now_iso)
    status_code: Optional[int] = None
    dom_elements_count: int = 0
    a11y_nodes_count: int = 0
    interactive_elements_count: int = 0
    cookie_banner_detected: bool = False
    pagination_detected: bool = False
    screenshot_b64: Optional[str] = None


class AgentAction(BaseModel):
    action_id: str = Field(default_factory=lambda: f"act_{uuid4().hex[:8]}")
    step_number: int = 0
    timestamp: str = Field(default_factory=utc_now_iso)
    action_type: str
    description: str
    target: Optional[str] = None
    url: Optional[str] = None
    status: ActionStatus = ActionStatus.IN_PROGRESS
    reasoning: str = ""
    verification_result: Optional[str] = None
    verified: bool = False
    duration_ms: Optional[int] = None
    error: Optional[str] = None
    requires_approval: bool = False
    details: dict[str, Any] = Field(default_factory=dict)


class EvidenceItem(BaseModel):
    source_website: str
    source_url: str
    page_title: str = ""
    extracted_evidence: str
    extraction_timestamp: str = Field(default_factory=utc_now_iso)
    provenance: ProvenanceType = ProvenanceType.DIRECTLY_EXTRACTED
    validation_status: ValidationStatus = ValidationStatus.VALID


class ExtractedRecord(BaseModel):
    record_id: str = Field(default_factory=lambda: f"rec_{uuid4().hex[:8]}")
    fields: dict[str, Any] = Field(default_factory=dict)
    field_provenance: dict[str, ProvenanceType] = Field(default_factory=dict)
    source_website: str = ""
    source_url: str = ""
    page_title: str = ""
    evidence: list[EvidenceItem] = Field(default_factory=list)
    extraction_timestamp: str = Field(default_factory=utc_now_iso)
    validation_status: ValidationStatus = ValidationStatus.VALID
    missing_fields: list[str] = Field(default_factory=list)
    validation_notes: list[str] = Field(default_factory=list)
    is_duplicate: bool = False
    duplicate_of: Optional[str] = None


class DeduplicationGroup(BaseModel):
    kept_record_id: str
    removed_record_ids: list[str]
    match_reason: str


class DeduplicationSummary(BaseModel):
    total_raw_records: int = 0
    unique_records: int = 0
    duplicates_removed: int = 0
    strategy: str = "normalized_key_and_similarity"
    groups: list[DeduplicationGroup] = Field(default_factory=list)


class ValidationSummary(BaseModel):
    total_checked: int = 0
    valid_count: int = 0
    verified_count: int = 0
    needs_validation_count: int = 0
    missing_info_count: int = 0
    issues: list[str] = Field(default_factory=list)


class TaskError(BaseModel):
    timestamp: str = Field(default_factory=utc_now_iso)
    stage: str
    message: str
    recoverable: bool = True


class TaskSummaryMetrics(BaseModel):
    task_status: TaskStatus = TaskStatus.READY
    websites_visited: int = 0
    records_extracted: int = 0
    unique_records: int = 0
    duplicates_removed: int = 0
    records_requiring_validation: int = 0
    records_with_missing_info: int = 0
    execution_duration_seconds: Optional[float] = None
    actions_performed: int = 0
    partial_completion: bool = False


class BrowserStateSnapshot(BaseModel):
    current_url: str = ""
    current_website: str = ""
    page_title: str = ""
    browser_activity_status: str = "Idle"
    headless: bool = True
    viewport_width: int = 1280
    viewport_height: int = 800
    last_screenshot_b64: Optional[str] = None
    last_annotated_screenshot_b64: Optional[str] = None
    dom_summary: dict[str, Any] = Field(default_factory=dict)
    a11y_snapshot_excerpt: str = ""
    human_verification_reason: Optional[str] = None
    pending_approval_action: Optional[dict[str, Any]] = None


class TaskCreateRequest(BaseModel):
    instruction: str = Field(..., min_length=3, max_length=4000)
    target_url: Optional[str] = None
    search_source: Literal["google", "google_cse", "google_news", "wikipedia"] = "google"
    max_pages: int = Field(default=5, ge=1, le=20)
    max_steps: int = Field(default=18, ge=1, le=50)
    headless: bool = True
    cookie_policy: Literal["reject", "accept", "dismiss"] = "reject"
    form_data: dict[str, str] = Field(default_factory=dict)
    require_form_approval: bool = True
    llm_provider: Optional[str] = None


class TaskDocument(BaseModel):
    """Single validated JSON schema backing UI, API, DB persistence, and exports."""

    task_id: str = Field(default_factory=lambda: f"tsk_{uuid4().hex[:10]}")
    created_at: str = Field(default_factory=utc_now_iso)
    updated_at: str = Field(default_factory=utc_now_iso)
    started_at: Optional[str] = None
    completed_at: Optional[str] = None

    # User objective & interpretation
    user_instruction: str
    target_url: Optional[str] = None
    task_type: str = "general_research"
    task_interpretation: str = ""
    completion_summary: str = ""
    llm_provider_used: str = "local"
    llm_model_used: str = ""

    # Execution status & plan
    status: TaskStatus = TaskStatus.READY
    current_step_number: int = 0
    execution_plan: list[PlanStep] = Field(default_factory=list)
    output_schema: list[SchemaColumn] = Field(default_factory=list)

    # Live browser & activity trace
    browser: BrowserStateSnapshot = Field(default_factory=BrowserStateSnapshot)
    visited_pages: list[VisitedPage] = Field(default_factory=list)
    actions: list[AgentAction] = Field(default_factory=list)

    # Extracted & validated data
    raw_records: list[ExtractedRecord] = Field(default_factory=list)
    records: list[ExtractedRecord] = Field(default_factory=list)
    deduplication: DeduplicationSummary = Field(default_factory=DeduplicationSummary)
    validation: ValidationSummary = Field(default_factory=ValidationSummary)

    # Errors, warnings, and computed metrics
    errors: list[TaskError] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)
    metrics: TaskSummaryMetrics = Field(default_factory=TaskSummaryMetrics)

    # Task config
    config: dict[str, Any] = Field(default_factory=dict)

    @model_validator(mode="after")
    def recompute_metrics(self) -> "TaskDocument":
        unique_urls = {p.url for p in self.visited_pages if p.url}
        completed_actions = sum(1 for a in self.actions if a.status in {ActionStatus.COMPLETED, ActionStatus.FAILED})
        raw_count = len(self.raw_records) if self.raw_records else len(self.records)
        unique_count = len(self.records)
        dup_removed = self.deduplication.duplicates_removed if self.raw_records else 0

        req_val = sum(1 for r in self.records if r.validation_status == ValidationStatus.NEEDS_VALIDATION)
        missing_cnt = sum(
            1 for r in self.records
            if r.validation_status == ValidationStatus.MISSING_INFO or len(r.missing_fields) > 0
        )

        duration: Optional[float] = None
        if self.started_at:
            try:
                start_dt = datetime.fromisoformat(self.started_at)
                end_dt = datetime.fromisoformat(self.completed_at) if self.completed_at else datetime.now(timezone.utc)
                duration = round(max(0.0, (end_dt - start_dt).total_seconds()), 2)
            except ValueError:
                duration = None

        partial = bool(
            self.status in {TaskStatus.FAILED, TaskStatus.CANCELLED, TaskStatus.PAUSED, TaskStatus.REQUIRES_HUMAN_VERIFICATION}
            and unique_count > 0
        )

        self.metrics = TaskSummaryMetrics(
            task_status=self.status,
            websites_visited=len(unique_urls),
            records_extracted=raw_count,
            unique_records=unique_count,
            duplicates_removed=dup_removed,
            records_requiring_validation=req_val,
            records_with_missing_info=missing_cnt,
            execution_duration_seconds=duration,
            actions_performed=completed_actions if completed_actions else len(self.actions),
            partial_completion=partial,
        )
        return self
