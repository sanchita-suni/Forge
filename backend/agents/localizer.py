"""Localizer agent — adapts approved content for Indian markets."""

from __future__ import annotations

import asyncio
import json
import re
import time

from openai import AsyncOpenAI

from backend.config import settings
from backend.models.schemas import DraftOutput, LocalizedContent
from backend.utils.audit import AuditLogger

SYSTEM_PROMPT = """\
You are a content localizer specializing in adapting business content for \
Indian markets. Translate and culturally adapt the following content to {language}.
Rules:
- Don't do literal translation — adapt idioms, examples, and references
- Keep brand names and product names in English
- Adapt currency references to INR
- Use culturally relevant examples where possible
- Maintain the same tone and structure as the original
- For Hindi: use Devanagari script, conversational business Hindi (not formal/literary)\
- Return valid JSON only. Do not wrap it in markdown fences.
"""

TARGET_LANGUAGES = {
    "hi": "Hindi",
    "ta": "Tamil",
    "bn": "Bengali",
    "te": "Telugu",
}

DEFAULT_LANGUAGES = ["hi"]
LOCALIZATION_MAX_TOKENS = 2200

def _build_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.GEMINI_API_KEY,
        base_url=settings.GEMINI_API_BASE,
    )


class LocalizerAgent:
    def __init__(self, audit: AuditLogger | None = None) -> None:
        self.client = _build_client()
        self.audit = audit

    async def localize(
        self,
        content: str,
        target_locale: str,
        channel: str = "",
    ) -> LocalizedContent:
        language = TARGET_LANGUAGES.get(target_locale, target_locale)
        system_msg = SYSTEM_PROMPT.format(language=language)

        start = time.perf_counter()

        try:
            response = await self.client.chat.completions.create(
                model=settings.GEMINI_MODEL,
                messages=[
                    {"role": "system", "content": system_msg},
                    {"role": "user", "content": content},
                ],
                max_tokens=LOCALIZATION_MAX_TOKENS,
                response_format={"type": "json_object"},
            )
        except Exception as exc:
            duration_ms = int((time.perf_counter() - start) * 1000)
            if self.audit:
                self.audit.log(
                    agent_name="localizer",
                    action=f"localize_{channel}_{target_locale}",
                    input_summary=content[:200],
                    output_summary=f"ERROR: {exc}",
                    reasoning="LLM API call failed — returning original content",
                    duration_ms=duration_ms,
                )
            return LocalizedContent(
                language=language,
                content=content,
                adaptation_notes=f"Localization failed ({exc}), returning original English.",
            )

        duration_ms = int((time.perf_counter() - start) * 1000)

        raw = self._extract_json_text(response.choices[0].message.content)
        try:
            result = LocalizedContent.model_validate_json(raw)
        except Exception as exc:
            if self.audit:
                self.audit.log(
                    agent_name="localizer",
                    action=f"localize_{channel}_{target_locale}",
                    input_summary=content[:200],
                    output_summary=f"ERROR: invalid JSON output: {raw[:200]}",
                    reasoning=f"Gemini returned unparsable localization JSON: {exc}",
                    duration_ms=duration_ms,
                )
            return LocalizedContent(
                language=language,
                content=content,
                adaptation_notes=f"Localization failed ({exc}), returning original English.",
            )

        if self.audit:
            self.audit.log(
                agent_name="localizer",
                action=f"localize_{channel}_{target_locale}",
                input_summary=content[:200],
                output_summary=result.content[:200],
                reasoning=result.adaptation_notes,
                duration_ms=duration_ms,
            )

        return result

    @staticmethod
    def _extract_json_text(content: str | None) -> str:
        if not content:
            raise RuntimeError("Localizer returned an empty response.")
        text = content.strip()
        if text.startswith("```"):
            lines = text.splitlines()
            if lines:
                lines = lines[1:]
            if lines and lines[-1].strip() == "```":
                lines = lines[:-1]
            text = "\n".join(lines).strip()
        return text

    async def localize_all(
        self,
        drafts: dict[str, DraftOutput],
        languages: list[str] | None = None,
    ) -> dict[str, dict[str, str]]:
        """Localize all channel drafts into target languages concurrently.

        Returns {channel: {locale: translated_content}}.
        """
        if languages is None:
            languages = DEFAULT_LANGUAGES

        tasks = []
        keys: list[tuple[str, str]] = []
        for channel, draft in drafts.items():
            for lang in languages:
                tasks.append(self.localize(draft.content, lang, channel))
                keys.append((channel, lang))

        results = await asyncio.gather(*tasks)

        output: dict[str, dict[str, str]] = {}
        for (channel, lang), loc_content in zip(keys, results):
            output.setdefault(channel, {})[lang] = loc_content.content

        return output


async def run_localizer(
    content: str,
    target_locale: str,
    audit: AuditLogger | None = None,
) -> LocalizedContent:
    agent = LocalizerAgent(audit=audit)
    return await agent.localize(content, target_locale)
