# Forge — Multi-Agent Content Operations Pipeline

## Project Context
Multi-agent AI system that automates enterprise content creation, compliance review,
localization, and multi-channel publishing. ET AI Hackathon 2026 — PS1.

## Architecture
LangGraph-based pipeline with 6 agents: Orchestrator, Strategist, Drafter (parallel),
Compliance Checker (with feedback loop), Localizer, Publisher. Key feature: the
Compliance → Drafter feedback loop that self-corrects up to 3 times before escalating.

## Tech Stack
- Backend: FastAPI + LangGraph + SQLite
- Frontend: React + TypeScript + Tailwind CSS
- LLM: GPT-4o (or Gemini 2.5 Flash) via OpenAI-compatible API
- Document parsing: PyMuPDF + python-docx

## Key Design Decisions
- Agents communicate via LangGraph shared state (TypedDict)
- Compliance feedback loop: max 3 iterations, then escalate to human
- Parallel drafting: all channel drafters run concurrently via asyncio
- Every agent decision logged to SQLite audit_logs table with timestamp, agent_id,
  action, input_hash, output_hash, reasoning
- Brand rules stored as JSON (rules/brand_guide.json) — easy to swap for demo
- Legal rules stored as JSON (rules/legal_rules.json) — includes required disclaimers

## Evaluation Criteria (PS1)
1. Full workflow automation (not single-step generation)
2. Multi-agent coordination
3. Measurable reduction in content cycle time
4. Working compliance guardrails

## Coding Conventions
- Python: type hints, Pydantic models for all data, async everywhere
- TypeScript: strict mode, interfaces for all props
- All agent responses: must include reasoning, confidence, and data_sources
- All compliance checks: must return structured violations with rule references
- Error handling: never crash — fallback gracefully, log to audit trail