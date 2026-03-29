"""Publisher agent — formats and delivers final content to each channel."""

from __future__ import annotations

import time
from datetime import datetime, timezone

from backend.models.schemas import ComplianceResult, DraftOutput
from backend.utils.audit import AuditLogger


class PublisherAgent:
    def __init__(self, audit: AuditLogger | None = None) -> None:
        self.audit = audit

    def publish(
        self,
        draft: DraftOutput,
        compliance: ComplianceResult,
        localized: dict[str, str] | None = None,
    ) -> dict:
        """Format the final deliverable for a channel.

        In a real system this would push to CMS / email platform / social API.
        For now it bundles everything into a structured output dict.
        """
        start = time.perf_counter()

        package = {
            "channel": draft.channel,
            "version": draft.version,
            "compliance_status": compliance.status,
            "violation_count": compliance.fail_count,
            "content_en": draft.content,
            "localized": localized or {},
            "published_at": datetime.now(timezone.utc).isoformat(),
        }

        duration_ms = int((time.perf_counter() - start) * 1000)

        if self.audit:
            locales = list((localized or {}).keys())
            self.audit.log(
                agent_name="publisher",
                action=f"publish_{draft.channel}",
                input_summary=f"{draft.channel} v{draft.version}, "
                              f"compliance={compliance.status}, "
                              f"locales={locales}",
                output_summary=f"Published {draft.channel} package "
                               f"({len(draft.content)} chars EN"
                               f" + {len(locales)} locales)",
                reasoning=f"Final deliverable assembled for {draft.channel}",
                duration_ms=duration_ms,
            )

        return package


async def run_publisher(
    channel: str,
    content: str,
    audit: AuditLogger | None = None,
) -> dict:
    """Convenience wrapper — kept for backward compatibility."""
    agent = PublisherAgent(audit=audit)
    draft = DraftOutput(channel=channel, content=content, version=1)
    compliance = ComplianceResult(
        status="pass", violations=[], pass_count=0, fail_count=0,
    )
    return agent.publish(draft, compliance)
