from __future__ import annotations

from typing import Literal

from pydantic import BaseModel


# --- Request / Input ---

class ContentRunRequest(BaseModel):
    input_text: str
    input_filename: str | None = None


# --- Strategy ---

class ChannelPlan(BaseModel):
    channel: str
    audience: str
    format_notes: str
    word_count_target: int


class StrategyPlan(BaseModel):
    channels: list[ChannelPlan]
    tone: str
    key_messages: list[str]
    reasoning: str


# --- Drafting ---

class DraftOutput(BaseModel):
    channel: str
    content: str
    version: int


# --- Compliance ---

class Violation(BaseModel):
    type: str
    severity: str
    text: str
    rule: str
    suggestion: str


class ComplianceResult(BaseModel):
    status: Literal["pass", "fail"]
    violations: list[Violation]
    pass_count: int
    fail_count: int


# --- Localization ---

class LocalizedContent(BaseModel):
    language: str
    content: str
    adaptation_notes: str


# --- Audit ---

class AuditEntry(BaseModel):
    agent_name: str
    action: str
    input_summary: str
    output_summary: str
    reasoning: str
    duration_ms: int
