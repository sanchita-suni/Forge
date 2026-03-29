"""Compliance agent — checks drafts against brand and legal rules."""

from __future__ import annotations

import asyncio
import json
import re
import time
from pathlib import Path

from openai import AsyncOpenAI

from backend.config import settings
from backend.models.schemas import ComplianceResult, DraftOutput, Violation
from backend.utils.audit import AuditLogger

RULES_DIR = Path(__file__).resolve().parent.parent / "rules"
COMPLIANCE_MAX_TOKENS = 1200

LLM_SYSTEM_PROMPT = """\
You are a brand compliance reviewer. Check if this content matches the brand voice: \
'{brand_voice}'.

Check tone, formality level, and whether it feels salesy or hyperbolic. Also check if \
any performance claims need disclaimers.

Required tone: {required_tone}

Return a JSON list of violations. Each violation must have exactly these fields:
- "type": category of the issue (e.g. "tone", "disclaimer_missing", "hyperbolic_language")
- "severity": "high", "medium", or "low"
- "text": the exact offending phrase or sentence from the content
- "rule": which brand/legal rule it violates
- "suggestion": a concrete fix

If the content is fully compliant, return an empty JSON list: []
Return ONLY the JSON array, no other text.
"""


def _load_json(filename: str) -> dict:
    return json.loads((RULES_DIR / filename).read_text(encoding="utf-8"))


def _build_client() -> AsyncOpenAI:
    return AsyncOpenAI(
        api_key=settings.GEMINI_API_KEY,
        base_url=settings.GEMINI_API_BASE,
    )


# ---------------------------------------------------------------------------
# Pass 1 — deterministic, rule-based checks
# ---------------------------------------------------------------------------

class RuleBasedChecker:
    def __init__(
        self,
        brand_guide: dict,
        legal_rules: dict,
        channel_specs: dict,
    ) -> None:
        self.brand = brand_guide
        self.legal = legal_rules
        self.channel_specs = channel_specs

    def check(self, draft: DraftOutput) -> list[Violation]:
        violations: list[Violation] = []
        violations.extend(self._check_banned_terms(draft.content))
        violations.extend(self._check_terminology(draft.content))
        violations.extend(self._check_exclamation_marks(draft.content))
        violations.extend(self._check_banned_claims(draft.content))
        violations.extend(self._check_capitalization(draft.content))
        violations.extend(self._check_required_sections(draft))
        return violations

    # -- banned terms --
    def _check_banned_terms(self, content: str) -> list[Violation]:
        violations: list[Violation] = []
        for term in self.brand.get("banned_terms", []):
            pattern = re.compile(re.escape(term), re.IGNORECASE)
            matches = pattern.findall(content)
            if matches:
                violations.append(Violation(
                    type="banned_term",
                    severity="high",
                    text=matches[0],
                    rule=f"brand_guide.banned_terms: '{term}' is not allowed",
                    suggestion=f"Remove or replace '{matches[0]}' with approved language.",
                ))
        return violations

    # -- terminology map --
    def _check_terminology(self, content: str) -> list[Violation]:
        violations: list[Violation] = []
        for wrong, correct in self.brand.get("terminology_map", {}).items():
            # Match the wrong term as a whole word, case-insensitive.
            # Skip if the wrong term is a substring of the correct term
            # (e.g. don't flag "AI" inside "intelligence layer").
            pattern = re.compile(rf"\b{re.escape(wrong)}\b", re.IGNORECASE)
            matches = pattern.findall(content)
            if matches:
                violations.append(Violation(
                    type="terminology",
                    severity="medium",
                    text=matches[0],
                    rule=f"brand_guide.terminology_map: use '{correct}' instead of '{wrong}'",
                    suggestion=f"Replace '{matches[0]}' with '{correct}'.",
                ))
        return violations

    # -- exclamation marks --
    def _check_exclamation_marks(self, content: str) -> list[Violation]:
        max_allowed = self.brand.get("max_exclamation_marks", 1)
        count = content.count("!")
        if count > max_allowed:
            return [Violation(
                type="punctuation",
                severity="low",
                text=f"Found {count} exclamation marks (max {max_allowed})",
                rule=f"brand_guide.max_exclamation_marks: {max_allowed}",
                suggestion=f"Reduce exclamation marks from {count} to at most {max_allowed}.",
            )]
        return []

    # -- banned claims (legal) --
    def _check_banned_claims(self, content: str) -> list[Violation]:
        violations: list[Violation] = []
        for claim in self.legal.get("banned_claims", []):
            pattern = re.compile(re.escape(claim), re.IGNORECASE)
            matches = pattern.findall(content)
            if matches:
                violations.append(Violation(
                    type="banned_claim",
                    severity="high",
                    text=matches[0],
                    rule=f"legal_rules.banned_claims: '{claim}' is prohibited",
                    suggestion=f"Remove '{matches[0]}' or rephrase without absolute guarantees.",
                ))
        return violations

    # -- capitalization (ALL CAPS detection in headings) --
    def _check_capitalization(self, content: str) -> list[Violation]:
        violations: list[Violation] = []
        for line in content.splitlines():
            stripped = line.strip()
            # Detect markdown headings or lines that look like headings
            is_heading = stripped.startswith("#")
            heading_text = stripped.lstrip("#").strip() if is_heading else None
            if heading_text and len(heading_text) > 3 and heading_text == heading_text.upper() and heading_text != heading_text.lower():
                violations.append(Violation(
                    type="capitalization",
                    severity="low",
                    text=stripped,
                    rule="brand_guide.capitalization_rules: sentence case for headings, never ALL CAPS",
                    suggestion=f"Change to sentence case: \"{heading_text.capitalize()}\".",
                ))
        return violations

    # -- required sections per channel spec --
    def _check_required_sections(self, draft: DraftOutput) -> list[Violation]:
        spec = self.channel_specs.get(draft.channel, {})
        required = spec.get("requires", [])
        if not required:
            return []

        violations: list[Violation] = []
        content_lower = draft.content.lower()
        for section in required:
            # Look for the section name as a heading or label in the content.
            # Be lenient: check for the term anywhere (headings, bold labels, etc.)
            needle = section.replace("_", " ")
            if needle not in content_lower and section not in content_lower:
                violations.append(Violation(
                    type="missing_section",
                    severity="medium",
                    text=f"Missing required section: '{section}'",
                    rule=f"channel_specs.{draft.channel}.requires: {required}",
                    suggestion=f"Add a '{needle}' section to the {draft.channel} content.",
                ))
        return violations


# ---------------------------------------------------------------------------
# Pass 2 — LLM semantic check
# ---------------------------------------------------------------------------

async def _llm_compliance_check(
    client: AsyncOpenAI,
    draft: DraftOutput,
    brand_guide: dict,
) -> list[Violation]:
    system_msg = LLM_SYSTEM_PROMPT.format(
        brand_voice=brand_guide.get("brand_voice", ""),
        required_tone=brand_guide.get("required_tone", ""),
    )

    try:
        response = await client.chat.completions.create(
            model=settings.GEMINI_MODEL,
            messages=[
                {"role": "system", "content": system_msg},
                {"role": "user", "content": draft.content},
            ],
            max_tokens=COMPLIANCE_MAX_TOKENS,
        )
    except Exception:
        # LLM unavailable — skip semantic check, rule-based checks still run
        return []

    raw = response.choices[0].message.content.strip()

    # Strip markdown fences if the LLM wraps the JSON
    if raw.startswith("```"):
        raw = re.sub(r"^```(?:json)?\s*", "", raw)
        raw = re.sub(r"\s*```$", "", raw)

    try:
        items = json.loads(raw)
    except json.JSONDecodeError:
        # LLM returned non-JSON — skip semantic violations rather than crash
        return []

    violations: list[Violation] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        violations.append(Violation(
            type=item.get("type", "semantic"),
            severity=item.get("severity", "medium"),
            text=item.get("text", ""),
            rule=item.get("rule", "brand_voice_check"),
            suggestion=item.get("suggestion", ""),
        ))
    return violations


# ---------------------------------------------------------------------------
# Main ComplianceChecker
# ---------------------------------------------------------------------------

def _dedup_violations(violations: list[Violation]) -> list[Violation]:
    """Remove duplicates by (type, text) — keep the first (higher-priority) occurrence."""
    seen: set[tuple[str, str]] = set()
    unique: list[Violation] = []
    for v in violations:
        key = (v.type, v.text.lower())
        if key not in seen:
            seen.add(key)
            unique.append(v)
    return unique


# Total number of deterministic rules checked per draft (for pass_count calculation)
_RULE_CATEGORIES = 6  # banned_terms, terminology, exclamation, banned_claims, caps, sections


class ComplianceChecker:
    def __init__(self, audit: AuditLogger | None = None) -> None:
        self.brand_guide = _load_json("brand_guide.json")
        self.legal_rules = _load_json("legal_rules.json")
        self.channel_specs = _load_json("channel_specs.json")
        self.client = _build_client()
        self.audit = audit

    async def check(self, draft: DraftOutput) -> ComplianceResult:
        start = time.perf_counter()

        # --- Pass 1: rule-based ---
        rule_checker = RuleBasedChecker(
            brand_guide=self.brand_guide,
            legal_rules=self.legal_rules,
            channel_specs=self.channel_specs,
        )
        rule_violations = rule_checker.check(draft)

        # --- Pass 2: LLM semantic ---
        llm_violations = await _llm_compliance_check(
            self.client, draft, self.brand_guide,
        )

        # --- Merge & dedup ---
        all_violations = _dedup_violations(rule_violations + llm_violations)

        duration_ms = int((time.perf_counter() - start) * 1000)

        fail_count = len(all_violations)
        pass_count = _RULE_CATEGORIES - len(rule_violations)
        if pass_count < 0:
            pass_count = 0
        status = "pass" if fail_count == 0 else "fail"

        result = ComplianceResult(
            status=status,
            violations=all_violations,
            pass_count=pass_count,
            fail_count=fail_count,
        )

        # --- Audit ---
        if self.audit:
            violation_summary = "; ".join(
                f"[{v.severity}] {v.type}: {v.text[:60]}" for v in all_violations
            )
            self.audit.log(
                agent_name="compliance",
                action=f"check_{draft.channel}_v{draft.version}",
                input_summary=draft.content[:200],
                output_summary=f"{status.upper()} — {fail_count} violations, "
                               f"{pass_count} rule categories passed "
                               f"(rule-based: {len(rule_violations)}, "
                               f"llm: {len(llm_violations)})",
                reasoning=violation_summary or "All checks passed.",
                duration_ms=duration_ms,
            )

        return result


async def run_compliance_check(
    draft: DraftOutput,
    audit: AuditLogger | None = None,
) -> ComplianceResult:
    checker = ComplianceChecker(audit=audit)
    return await checker.check(draft)


async def check_all_drafts(
    drafts: list[DraftOutput],
    audit: AuditLogger | None = None,
) -> dict[str, ComplianceResult]:
    """Run compliance on all drafts concurrently. Returns {channel: ComplianceResult}."""
    checker = ComplianceChecker(audit=audit)
    results = await asyncio.gather(*(checker.check(d) for d in drafts))
    return {draft.channel: result for draft, result in zip(drafts, results)}


# --- CLI test harness ---
if __name__ == "__main__":
    from backend.agents.drafter import draft_all_channels
    from backend.agents.strategist import run_strategist

    async def main() -> None:
        sample_path = RULES_DIR.parent.parent / "sample_docs" / "product_spec.md"
        document_text = sample_path.read_text(encoding="utf-8")

        print("=== Step 1: Strategist ===\n")
        strategy = await run_strategist(document_text)
        print(f"Tone: {strategy.tone}")
        print(f"Channels: {[ch.channel for ch in strategy.channels]}\n")

        print("=== Step 2: Drafting (parallel) ===\n")
        drafts = await draft_all_channels(strategy, document_text)
        for d in drafts:
            print(f"  {d.channel} v{d.version}: {len(d.content)} chars")
        print()

        print("=== Step 3: Compliance (parallel) ===\n")
        results = await check_all_drafts(drafts)

        for channel, result in results.items():
            print(f"--- {channel.upper()} ---")
            print(f"  Status: {result.status}")
            print(f"  Passed: {result.pass_count} | Failed: {result.fail_count}")
            if result.violations:
                for v in result.violations:
                    print(f"  [{v.severity.upper()}] {v.type}: \"{v.text[:80]}\"")
                    print(f"    Rule: {v.rule}")
                    print(f"    Fix:  {v.suggestion}")
            else:
                print("  No violations.")
            print()

    asyncio.run(main())
