"""SQLite persistence for validated WebPilot AI TaskDocument JSON."""

from __future__ import annotations

import sqlite3
import threading
from pathlib import Path
from typing import Optional

from webpilot.models import TaskDocument


class TaskStore:
    """Thread-safe SQLite store validating TaskDocument JSON on read/write."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = db_path
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.Lock()
        self._init_db()

    def _connect(self) -> sqlite3.Connection:
        return sqlite3.connect(str(self.db_path), check_same_thread=False)

    def _init_db(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    task_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    status TEXT NOT NULL,
                    user_instruction TEXT NOT NULL,
                    document_json TEXT NOT NULL
                )
                """
            )
            conn.commit()

    def save_task(self, doc: TaskDocument) -> None:
        # Validate via Pydantic before persistence
        validated = TaskDocument.model_validate(doc.model_dump())
        payload = validated.model_dump_json()
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                INSERT INTO tasks (task_id, created_at, updated_at, status, user_instruction, document_json)
                VALUES (?, ?, ?, ?, ?, ?)
                ON CONFLICT(task_id) DO UPDATE SET
                    updated_at = excluded.updated_at,
                    status = excluded.status,
                    document_json = excluded.document_json
                """,
                (
                    validated.task_id,
                    validated.created_at,
                    validated.updated_at,
                    validated.status.value,
                    validated.user_instruction,
                    payload,
                ),
            )
            conn.commit()

    def get_task(self, task_id: str) -> Optional[TaskDocument]:
        with self._lock, self._connect() as conn:
            row = conn.execute(
                "SELECT document_json FROM tasks WHERE task_id = ?",
                (task_id,),
            ).fetchone()
        if not row:
            return None
        return TaskDocument.model_validate_json(row[0])

    def list_tasks(self, limit: int = 30) -> list[TaskDocument]:
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT document_json FROM tasks ORDER BY created_at DESC LIMIT ?",
                (limit,),
            ).fetchall()
        docs: list[TaskDocument] = []
        for (raw_json,) in rows:
            try:
                docs.append(TaskDocument.model_validate_json(raw_json))
            except Exception:
                continue
        return docs
