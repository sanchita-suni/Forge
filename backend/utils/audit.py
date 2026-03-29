from __future__ import annotations

from datetime import datetime, timezone

from backend.db import AuditLog, SessionLocal
from backend.models.schemas import AuditEntry


class AuditLogger:
    def __init__(self, run_id: str) -> None:
        self.run_id = run_id

    def log(
        self,
        agent_name: str,
        action: str,
        input_summary: str,
        output_summary: str,
        reasoning: str,
        duration_ms: int,
    ) -> None:
        db = SessionLocal()
        try:
            entry = AuditLog(
                run_id=self.run_id,
                agent_name=agent_name,
                action=action,
                input_summary=input_summary,
                output_summary=output_summary,
                reasoning=reasoning,
                timestamp=datetime.now(timezone.utc),
                duration_ms=duration_ms,
            )
            db.add(entry)
            db.commit()
        finally:
            db.close()

    @staticmethod
    def get_timeline(run_id: str) -> list[AuditEntry]:
        db = SessionLocal()
        try:
            rows = (
                db.query(AuditLog)
                .filter(AuditLog.run_id == run_id)
                .order_by(AuditLog.timestamp.asc())
                .all()
            )
            return [
                AuditEntry(
                    agent_name=r.agent_name,
                    action=r.action,
                    input_summary=r.input_summary or "",
                    output_summary=r.output_summary or "",
                    reasoning=r.reasoning or "",
                    duration_ms=r.duration_ms or 0,
                )
                for r in rows
            ]
        finally:
            db.close()
