from __future__ import annotations

import asyncio
import json
import uuid
from datetime import datetime, timezone
from typing import Any

from fastapi import Depends, FastAPI, File, Form, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from sqlalchemy.orm import Session

from backend.db import (
    AuditLog,
    ComplianceResultRow,
    ContentRun,
    Draft,
    SessionLocal,
    get_db,
    init_db,
    normalize_run_status,
)
from backend.models.schemas import AuditEntry
from backend.parsers.document_parser import DocumentParser
from backend.utils.audit import AuditLogger
from backend.agents.orchestrator import run_orchestrator

app = FastAPI(title="Forge — Content Operations Pipeline", version="0.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.on_event("startup")
def on_startup() -> None:
    init_db()


# ---------- Active WebSocket connections per run ----------
_ws_connections: dict[str, list[WebSocket]] = {}


async def broadcast(run_id: str, message: dict[str, Any]) -> None:
    for ws in _ws_connections.get(run_id, []):
        try:
            await ws.send_json(message)
        except Exception:
            pass


# ---------- DB persistence helpers ----------

def _update_run_status(run_id: str, status: str) -> None:
    db = SessionLocal()
    try:
        run = db.query(ContentRun).filter(ContentRun.id == run_id).first()
        if run:
            normalized_status = normalize_run_status(status)
            run.status = normalized_status
            if normalized_status in ("completed", "failed"):
                run.completed_at = datetime.now(timezone.utc)
            db.commit()
    finally:
        db.close()


def _pipeline_failure_reason(state: dict[str, Any]) -> str | None:
    errors = state.get("errors") or []
    if state.get("status") == "failed":
        return errors[-1] if errors else "Pipeline failed."
    if state.get("strategy") is None:
        return errors[-1] if errors else "Pipeline failed before strategy generation."
    if not state.get("drafts"):
        return errors[-1] if errors else "Pipeline failed before drafting any channels."
    return None


def _save_strategy(run_id: str, strategy_json: dict) -> None:
    db = SessionLocal()
    try:
        run = db.query(ContentRun).filter(ContentRun.id == run_id).first()
        if run:
            run.strategy_json = strategy_json
            db.commit()
    finally:
        db.close()


def _save_draft(run_id: str, channel: str, content: str, version: int, status: str) -> str:
    db = SessionLocal()
    try:
        draft = Draft(
            id=str(uuid.uuid4()),
            run_id=run_id,
            channel=channel,
            version=version,
            content=content,
            status=status,
        )
        db.add(draft)
        db.commit()
        return draft.id
    finally:
        db.close()


def _save_compliance(draft_id: str, status: str, violations: list[dict]) -> None:
    db = SessionLocal()
    try:
        row = ComplianceResultRow(
            id=str(uuid.uuid4()),
            draft_id=draft_id,
            status=status,
            violations=violations,
        )
        db.add(row)
        db.commit()
    finally:
        db.close()


def _persist_final_state(run_id: str, state: dict) -> None:
    """Write the final pipeline state to the database."""
    strategy = state.get("strategy")
    if strategy:
        _save_strategy(run_id, strategy.model_dump())

    drafts = state.get("drafts", {})
    compliance_results = state.get("compliance_results", {})

    for channel, draft in drafts.items():
        cr = compliance_results.get(channel)
        draft_status = "approved" if (cr and cr.status == "pass") else "rejected"
        draft_id = _save_draft(run_id, channel, draft.content, draft.version, draft_status)

        if cr:
            violations = [v.model_dump() for v in cr.violations]
            _save_compliance(draft_id, cr.status, violations)


# ---------- Pipeline runner ----------

async def _run_pipeline(run_id: str, input_text: str, input_filename: str = "") -> None:
    """Background task: run the full agent pipeline with DB persistence + WebSocket updates."""

    async def on_status(rid: str, evt: dict) -> None:
        status = evt.get("status", "")
        _update_run_status(rid, status)
        await broadcast(rid, evt)

    await broadcast(run_id, {"event": "pipeline_started", "run_id": run_id})
    _update_run_status(run_id, "strategizing")

    try:
        state = await run_orchestrator(
            run_id=run_id,
            input_text=input_text,
            input_filename=input_filename,
            on_status=on_status,
        )

        failure_reason = _pipeline_failure_reason(state)
        if failure_reason:
            raise RuntimeError(failure_reason)

        _persist_final_state(run_id, state)
        _update_run_status(run_id, "completed")

        await broadcast(run_id, {
            "event": "pipeline_finished",
            "run_id": run_id,
            "status": "completed",
            "channels": list(state.get("drafts", {}).keys()),
        })

    except Exception as e:
        _update_run_status(run_id, "failed")
        AuditLogger(run_id).log(
            agent_name="pipeline",
            action="pipeline_error",
            input_summary=(input_filename or input_text[:200]),
            output_summary=str(e),
            reasoning="Pipeline terminated before producing final content.",
            duration_ms=0,
        )
        await broadcast(run_id, {
            "event": "pipeline_error",
            "run_id": run_id,
            "error": str(e),
        })


# ---------- Routes ----------

@app.post("/api/run")
async def create_run(
    file: UploadFile | None = File(None),
    text: str | None = Form(None),
    db: Session = Depends(get_db),
) -> dict:
    if file is None and text is None:
        return {"error": "Provide either a file upload or text input."}

    input_text = text or ""
    input_filename: str | None = None

    if file is not None:
        file_bytes = await file.read()
        input_filename = file.filename
        parser = DocumentParser()
        try:
            parsed = parser.parse(file_bytes, input_filename or "upload")
        except ValueError as exc:
            return {"error": str(exc)}
        input_text = parsed.text

    run_id = str(uuid.uuid4())
    run = ContentRun(
        id=run_id,
        input_filename=input_filename,
        input_text=input_text,
        status="pending",
    )
    db.add(run)
    db.commit()

    # Launch pipeline in background (non-blocking)
    asyncio.create_task(_run_pipeline(run_id, input_text, input_filename or ""))

    return {"run_id": run_id, "status": "pending"}


@app.get("/api/run/{run_id}")
def get_run(run_id: str, db: Session = Depends(get_db)) -> dict:
    run = db.query(ContentRun).filter(ContentRun.id == run_id).first()
    if run is None:
        return {"error": "Run not found."}

    drafts = db.query(Draft).filter(Draft.run_id == run_id).all()
    draft_data = []
    for d in drafts:
        compliance = (
            db.query(ComplianceResultRow)
            .filter(ComplianceResultRow.draft_id == d.id)
            .all()
        )
        draft_data.append({
            "id": d.id,
            "channel": d.channel,
            "version": d.version,
            "content": d.content,
            "status": d.status,
            "created_at": d.created_at.isoformat() if d.created_at else None,
            "compliance_results": [
                {
                    "id": c.id,
                    "status": c.status,
                    "violations": c.violations,
                    "checked_at": c.checked_at.isoformat() if c.checked_at else None,
                }
                for c in compliance
            ],
        })

    return {
        "id": run.id,
        "input_filename": run.input_filename,
        "status": run.status,
        "strategy": run.strategy_json,
        "created_at": run.created_at.isoformat() if run.created_at else None,
        "completed_at": run.completed_at.isoformat() if run.completed_at else None,
        "drafts": draft_data,
    }


@app.get("/api/run/{run_id}/audit")
def get_audit(run_id: str) -> dict:
    timeline = AuditLogger.get_timeline(run_id)
    return {
        "run_id": run_id,
        "timeline": [entry.model_dump() for entry in timeline],
    }


@app.websocket("/ws/run/{run_id}")
async def websocket_run(websocket: WebSocket, run_id: str) -> None:
    await websocket.accept()
    _ws_connections.setdefault(run_id, []).append(websocket)
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        _ws_connections.get(run_id, []).remove(websocket)
