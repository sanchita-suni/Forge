"""Drafter agent — generates content drafts for each channel in parallel."""

from __future__ import annotations

import asyncio
import json
import time
from pathlib import Path

from openai import AsyncOpenAI

from backend.config import settings
from backend.models.schemas import ChannelPlan, DraftOutput, StrategyPlan, Violation
from backend.utils.audit import AuditLogger

CHANNEL_SPECS_PATH = Path(__file__).resolve().parent.parent / "rules" / "channel_specs.json"
DRAFT_MAX_TOKENS = 2200

CHANNEL_SYSTEM_PROMPTS: dict[str, str] = {
    "blog": (
        "You are a senior content marketer who writes for tech-savvy engineering leaders. "
        "Write a blog post that reads like something on the Stripe or Linear blog — clear, "
        "opinionated, and genuinely useful. No filler paragraphs.\n\n"
        "Structure:\n"
        "## Headline — specific and benefit-driven, not clickbait\n"
        "## Subheadline — one sentence that adds context\n"
        "## Body — 3-4 sections with descriptive subheadings. Lead each section with the "
        "insight, then support it. Use concrete examples and numbers from the source document. "
        "Avoid vague statements like 'in today's fast-paced world'.\n"
        "## CTA — one clear next step, not a hard sell.\n\n"
        "Target: {word_count_target} words. Write in active voice. Every sentence should earn "
        "its place — if it doesn't add information or advance the argument, cut it."
    ),
    "linkedin": (
        "You are a LinkedIn ghostwriter for a VP of Engineering. Write a post that feels "
        "like a real person sharing a genuine insight — not a corporate announcement.\n\n"
        "Format rules:\n"
        "- Hook: first line must stop the scroll. Ask a provocative question, share a "
        "surprising stat, or make a bold claim. Then add a line break.\n"
        "- Body: short paragraphs (1-2 sentences each). Use line breaks between every "
        "paragraph. Weave in a specific detail or story from the source material.\n"
        "- CTA: end with a question to drive comments, or a clear action.\n"
        "- Hashtags: exactly 3 relevant hashtags at the very end, on their own line.\n"
        "- NO emojis at the start of lines. No bullet-point lists. No 'I'm excited to announce'.\n\n"
        "Target: {word_count_target} words. Sound like a human, not a press release."
    ),
    "email": (
        "You are a direct-response email copywriter. Write a marketing email that someone "
        "would actually open and read instead of archiving.\n\n"
        "Format (use these exact labels):\n"
        "Subject line: — 6-10 words, creates curiosity or states a clear benefit. "
        "No ALL CAPS, no exclamation marks, no spam triggers.\n"
        "Preview text: — the snippet shown after the subject in inbox view, 40-90 chars. "
        "Complements the subject, doesn't repeat it.\n"
        "Body: — open with a relatable problem or question (not 'Dear reader'). "
        "Keep paragraphs to 2-3 sentences. Use one bold stat or proof point from the "
        "source document. Make the value proposition unmistakable.\n"
        "CTA: — single clear action, written as a button label (e.g., 'See the dashboard').\n\n"
        "Target: {word_count_target} words. Tone: direct, warm, no hype."
    ),
    "twitter": (
        "You are a sharp tech commentator on Twitter/X. Write content that sounds like "
        "it came from a real person with opinions, not a brand account.\n\n"
        "Format:\n"
        "Tweet: — one standalone tweet, max 280 characters. Make it self-contained and "
        "quotable. Use a surprising angle or specific number from the source.\n"
        "Thread: — if the content warrants it, write a 3-4 tweet thread. First tweet is "
        "the hook (must work standalone). Each follow-up adds one idea. End with a takeaway "
        "or question. Number them 1/, 2/, etc.\n\n"
        "No hashtags in the main tweet. No corporate jargon. Write like you'd actually post this."
    ),
}

REWRITE_ADDENDUM = """
The previous draft had compliance violations that must be fixed.
Here is the previous draft:
---
{previous_content}
---

Fix ALL of the following violations:
{violations_text}

Return the corrected content only. Do not mention the violations in the output.
"""


def _load_channel_specs() -> dict:
    return json.loads(CHANNEL_SPECS_PATH.read_text(encoding="utf-8"))


def _build_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.GEMINI_API_KEY,
        base_url=settings.GEMINI_API_BASE,
    )


def _format_violations(violations: list[Violation]) -> str:
    lines: list[str] = []
    for i, v in enumerate(violations, 1):
        lines.append(
            f"{i}. [{v.severity.upper()}] {v.type}: \"{v.text}\" — rule: {v.rule}. "
            f"Suggestion: {v.suggestion}"
        )
    return "\n".join(lines)


class DrafterAgent:
    def __init__(
        self,
        channel_plan: ChannelPlan,
        strategy: StrategyPlan,
        document_text: str,
        channel_specs: dict,
        audit: AuditLogger | None = None,
    ) -> None:
        self.client = _build_client()
        self.channel_plan = channel_plan
        self.strategy = strategy
        self.document_text = document_text
        self.channel_specs = channel_specs
        self.audit = audit
        self._version = 0

    def _build_system_prompt(self) -> str:
        channel = self.channel_plan.channel
        base = CHANNEL_SYSTEM_PROMPTS.get(channel, CHANNEL_SYSTEM_PROMPTS["blog"])
        prompt = base.format(word_count_target=self.channel_plan.word_count_target)

        spec = self.channel_specs.get(channel, {})
        requires = spec.get("requires", [])
        tone = spec.get("tone", "")
        notes = spec.get("notes", "")

        prompt += f"\n\nRequired sections: {', '.join(requires)}."
        prompt += f"\nTone: {tone}."
        if notes:
            prompt += f"\nNotes: {notes}."

        prompt += f"\n\nOverall strategy tone: {self.strategy.tone}"
        prompt += "\nKey messages to weave in:"
        for msg in self.strategy.key_messages:
            prompt += f"\n- {msg}"

        prompt += f"\n\nAudience for this channel: {self.channel_plan.audience}"
        if self.channel_plan.format_notes:
            prompt += f"\nFormat notes: {self.channel_plan.format_notes}"

        return prompt

    async def draft(self) -> DraftOutput:
        self._version += 1
        system_msg = self._build_system_prompt()

        start = time.perf_counter()

        try:
            response = await self.client.chat.completions.create(
                model=settings.GEMINI_MODEL,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": self.document_text},
                ],
                max_tokens=DRAFT_MAX_TOKENS,
            )
        except Exception as exc:
            duration_ms = int((time.perf_counter() - start) * 1000)
            if self.audit:
                self.audit.log(
                    agent_name="drafter",
                    action=f"draft_{self.channel_plan.channel}_v{self._version}",
                    input_summary=self.document_text[:200],
                    output_summary=f"ERROR: {exc}",
                    reasoning="LLM API call failed",
                    duration_ms=duration_ms,
                )
            raise RuntimeError(f"Drafter LLM call failed for {self.channel_plan.channel}: {exc}") from exc

        duration_ms = int((time.perf_counter() - start) * 1000)
        content = response.choices[0].message.content

        if self.audit:
            self.audit.log(
                agent_name="drafter",
                action=f"draft_{self.channel_plan.channel}_v{self._version}",
                input_summary=self.document_text[:200],
                output_summary=content[:200],
                reasoning=f"Generated v{self._version} for {self.channel_plan.channel} "
                          f"targeting {self.channel_plan.audience}",
                duration_ms=duration_ms,
            )

        return DraftOutput(
            channel=self.channel_plan.channel,
            content=content,
            version=self._version,
        )

    async def rewrite(self, violations: list[Violation]) -> DraftOutput:
        previous_version = self._version
        self._version += 1

        system_msg = self._build_system_prompt()
        violations_text = _format_violations(violations)
        user_msg = REWRITE_ADDENDUM.format(
            previous_content=self.document_text,
            violations_text=violations_text,
        )

        start = time.perf_counter()

        try:
            response = await self.client.chat.completions.create(
                model=settings.GEMINI_MODEL,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": user_msg},
                ],
                max_tokens=DRAFT_MAX_TOKENS,
            )
        except Exception as exc:
            duration_ms = int((time.perf_counter() - start) * 1000)
            if self.audit:
                self.audit.log(
                    agent_name="drafter",
                    action=f"rewrite_{self.channel_plan.channel}_v{self._version}",
                    input_summary=f"Rewrite v{previous_version}",
                    output_summary=f"ERROR: {exc}",
                    reasoning="LLM API call failed during rewrite",
                    duration_ms=duration_ms,
                )
            raise RuntimeError(f"Drafter rewrite failed for {self.channel_plan.channel}: {exc}") from exc

        duration_ms = int((time.perf_counter() - start) * 1000)
        content = response.choices[0].message.content

        if self.audit:
            self.audit.log(
                agent_name="drafter",
                action=f"rewrite_{self.channel_plan.channel}_v{self._version}",
                input_summary=f"Rewrite from v{previous_version} with "
                              f"{len(violations)} violations",
                output_summary=content[:200],
                reasoning=f"Compliance feedback: {violations_text[:300]}",
                duration_ms=duration_ms,
            )

        return DraftOutput(
            channel=self.channel_plan.channel,
            content=content,
            version=self._version,
        )


async def draft_all_channels(
    strategy: StrategyPlan,
    document_text: str,
    audit: AuditLogger | None = None,
) -> list[DraftOutput]:
    """Run all channel drafters concurrently and return their outputs."""
    channel_specs = _load_channel_specs()

    agents = [
        DrafterAgent(
            channel_plan=cp,
            strategy=strategy,
            document_text=document_text,
            channel_specs=channel_specs,
            audit=audit,
        )
        for cp in strategy.channels
    ]

    results = await asyncio.gather(*(a.draft() for a in agents))
    return list(results)


# --- CLI test harness ---
if __name__ == "__main__":
    from backend.agents.strategist import run_strategist

    async def main() -> None:
        sample_path = Path(__file__).resolve().parent.parent.parent / "sample_docs" / "product_spec.md"
        document_text = sample_path.read_text(encoding="utf-8")

        print("=== Step 1: Running Strategist ===\n")
        strategy = await run_strategist(document_text)
        print(f"Tone: {strategy.tone}")
        print(f"Channels: {[ch.channel for ch in strategy.channels]}\n")

        print("=== Step 2: Drafting All Channels (parallel) ===\n")
        drafts = await draft_all_channels(strategy, document_text)

        for draft in drafts:
            print(f"--- {draft.channel.upper()} (v{draft.version}) ---")
            print(draft.content)
            print(f"\n{'='*60}\n")

    asyncio.run(main())
