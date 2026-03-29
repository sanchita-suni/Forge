"""Strategist agent — analyzes input and creates a multi-channel content strategy."""

from __future__ import annotations

import json
import time
from pathlib import Path

from openai import AsyncOpenAI

from backend.config import settings
from backend.models.schemas import StrategyPlan
from backend.utils.audit import AuditLogger

CHANNEL_SPECS_PATH = Path(__file__).resolve().parent.parent / "rules" / "channel_specs.json"
STRATEGY_MAX_TOKENS = 1200

SYSTEM_PROMPT = """\
You are a content strategist. Analyze the input document and decide what \
content to create. Consider the document type (product spec, report, feedback), \
the key messages, target audiences, and which channels would be most effective. \
Return a structured strategy plan.

Here are the available channels and their specifications:
{channel_specs}

Rules:
- Choose 2–4 channels from: blog, linkedin, email, twitter.
- For each channel, respect the max/min word counts and required sections from the specs above.
- Identify 3–5 key messages that should be consistent across all channels.
- Provide a clear reasoning for why you chose these channels and this angle.
- Set word_count_target within the channel's min/max range.
- Return valid JSON only. Do not wrap it in markdown fences.
"""


def _load_channel_specs() -> dict:
    return json.loads(CHANNEL_SPECS_PATH.read_text(encoding="utf-8"))


def _build_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.GEMINI_API_KEY,
        base_url=settings.GEMINI_API_BASE,
    )


class StrategistAgent:
    def __init__(self, audit: AuditLogger | None = None) -> None:
        self.client = _build_client()
        self.channel_specs = _load_channel_specs()
        self.audit = audit

    async def run(self, input_text: str) -> StrategyPlan:
        system_msg = SYSTEM_PROMPT.format(
            channel_specs=json.dumps(self.channel_specs, indent=2),
        )

        start = time.perf_counter()

        try:
            response = await self.client.chat.completions.create(
                model=settings.GEMINI_MODEL,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": input_text},
                ],
                max_tokens=STRATEGY_MAX_TOKENS,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            duration_ms = int((time.perf_counter() - start) * 1000)
            if self.audit:
                self.audit.log(
                    agent_name="strategist",
                    action="analyze_and_plan",
                    input_summary=input_text[:200],
                    output_summary=f"ERROR: {exc}",
                    reasoning="LLM API call failed",
                    duration_ms=duration_ms,
                )
            raise RuntimeError(f"Strategist LLM call failed: {exc}") from exc

        duration_ms = int((time.perf_counter() - start) * 1000)

        raw = self._extract_json_text(response.choices[0].message.content)
        try:
            plan = StrategyPlan.model_validate_json(raw)
        except Exception as exc:
            if self.audit:
                self.audit.log(
                    agent_name="strategist",
                    action="analyze_and_plan",
                    input_summary=input_text[:200],
                    output_summary=f"ERROR: invalid JSON output: {raw[:200]}",
                    reasoning=f"Gemini returned unparsable strategy JSON: {exc}",
                    duration_ms=duration_ms,
                )
            raise RuntimeError(f"Strategist returned invalid JSON: {exc}") from exc

        # --- Audit logging ---
        if self.audit:
            selected = ", ".join(ch.channel for ch in plan.channels)
            self.audit.log(
                agent_name="strategist",
                action="analyze_and_plan",
                input_summary=input_text[:200],
                output_summary=f"Selected channels: {selected}. Tone: {plan.tone}.",
                reasoning=plan.reasoning,
                duration_ms=duration_ms,
            )

        return plan

    @staticmethod
    def _extract_json_text(content: str | None) -> str:
        if not content:
            raise RuntimeError("Strategist returned an empty response.")
        text = content.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines:
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        return text


async def run_strategist(input_text: str, audit: AuditLogger | None = None) -> StrategyPlan:
    agent = StrategistAgent(audit=audit)
    return await agent.run(input_text)


# --- CLI test harness ---
if __name__ == "__main__":
    import asyncio

    async def main() -> None:
        sample_path = Path(__file__).resolve().parent.parent.parent / "sample_docs" / "product_spec.md"
        input_text = sample_path.read_text(encoding="utf-8")

        print("Running strategist against sample_docs/product_spec.md ...\n")
        plan = await run_strategist(input_text)

        print(f"Tone: {plan.tone}\n")
        print("Key Messages:")
        for i, msg in enumerate(plan.key_messages, 1):
            print(f"  {i}. {msg}")
        print(f"\nChannels ({len(plan.channels)}):")
        for ch in plan.channels:
            print(f"  - {ch.channel}: {ch.word_count_target} words | Audience: {ch.audience}")
            print(f"    Format: {ch.format_notes}")
        print(f"\nReasoning: {plan.reasoning}")

    asyncio.run(main())
