from __future__ import annotations

from typing import Any, Literal
from urllib.parse import urlsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class ProjectCreate(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    goal: str = ""
    mode: Literal["demo", "live"]
    language: Literal["zh", "en"] = "zh"
    budget_usd: float = Field(default=0, ge=0, allow_inf_nan=False)
    domain: Literal["general", "cs_ml", "biomedicine", "social_science", "natural_science"] = "general"


class ProjectPatch(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=300)
    goal: str | None = None
    language: Literal["zh", "en"] | None = None
    budget_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    domain: Literal["general", "cs_ml", "biomedicine", "social_science", "natural_science"] | None = None
    plan_version: int = Field(ge=1)


class TextSourceCreate(BaseModel):
    title: str = Field(min_length=1)
    content: str
    kind: str = "text"
    read_scope: Literal["full", "abstract", "excerpt", "metadata"] = "full"


class EvidenceCreate(BaseModel):
    source_id: str
    claim: str
    quote: str
    locator: str = ""


class RunCreate(BaseModel):
    command_id: str = Field(min_length=1)
    plan_version: int = Field(ge=1)
    max_steps: int = Field(default=7, ge=1, le=7)
    start_stage: Literal["S1", "S2", "S3", "S4", "S5", "S6", "S7"] = "S1"


class RunCommand(BaseModel):
    action: Literal["pause", "resume", "cancel"]
    command_id: str = Field(min_length=1)


class InboxAnswer(BaseModel):
    value: str
    reason: str | None = None
    plan_version: int = Field(ge=1)
    command_id: str = Field(min_length=1)


class ManuscriptCreate(BaseModel):
    content: str
    title: str = "Manuscript"
    parent_id: str | None = None


class ArtifactDecision(BaseModel):
    value: Literal["accepted", "rejected"]
    reason: str | None = None


class SettingsPatch(BaseModel):
    api_base: str | None = None
    provider_id: str = Field(default="custom", min_length=1, max_length=100)
    api_protocol: Literal["auto", "responses", "chat_completions", "anthropic", "gemini"] = "auto"
    model: str | None = None
    api_key: str | None = None
    clear_api_key: bool = False
    input_price_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    output_price_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cached_input_price_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    cache_creation_price_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    reasoning_effort: Literal["default", "none", "low", "medium", "high", "max"] = "default"
    timeout_seconds: int = Field(default=180, ge=10, le=600)
    max_tokens_parameter: Literal["auto", "max_tokens", "max_completion_tokens"] = "auto"
    max_output_tokens: int | None = Field(default=None, ge=1, le=1_000_000)
    budget_limit_usd: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    budget_mode: Literal["monitor", "enforced"] = "monitor"
    paid_calls_enabled: bool | None = None
    execution_timeout_seconds: int | None = Field(default=None, ge=30, le=3600)
    max_code_attempts: int | None = Field(default=None, ge=1, le=6)
    reviewer_enabled: bool | None = None
    reviewer_required: bool | None = None
    reviewer_provider_id: str | None = Field(default=None, min_length=1, max_length=100)
    reviewer_api_base: str | None = None
    reviewer_api_protocol: Literal["auto", "responses", "chat_completions", "anthropic", "gemini"] | None = None
    reviewer_model: str | None = None
    reviewer_reasoning_effort: Literal["default", "none", "low", "medium", "high", "max"] | None = None
    reviewer_input_price_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    reviewer_output_price_per_million: float | None = Field(default=None, ge=0, allow_inf_nan=False)
    reviewer_api_key: str | None = None
    clear_reviewer_api_key: bool = False
    experiment_audit_enabled: bool | None = None
    result_claim_gate_enabled: bool | None = None
    novelty_check_enabled: bool | None = None
    manuscript_audit_enabled: bool | None = None
    kill_argument_enabled: bool | None = None
    max_review_rounds: int | None = Field(default=None, ge=1, le=3)
    oa_fulltext_enabled: bool | None = None

    @field_validator("api_base", "reviewer_api_base")
    @classmethod
    def validate_api_base(cls, value: str | None) -> str | None:
        if value is None:
            return value
        value = value.strip()
        parts = urlsplit(value)
        if parts.scheme not in {"http", "https"} or not parts.netloc:
            raise ValueError("api_base must be an http(s) URL")
        if parts.username is not None or parts.password is not None:
            raise ValueError("api_base must not embed credentials")
        if parts.query or parts.fragment:
            raise ValueError("api_base must not contain query or fragment secrets")
        return value.rstrip("/")


class SearchCreate(BaseModel):
    query: str = Field(min_length=1)
    limit: int = Field(default=5, ge=1, le=20)
    providers: list[Literal["crossref", "arxiv", "openalex", "semantic_scholar", "pubmed"]] | None = None


class OAFetchBatch(BaseModel):
    limit: int = Field(default=5, ge=1, le=20)


class OperationReconcile(BaseModel):
    resolution: Literal["not_billed", "billed"]
    note: str = Field(min_length=1, max_length=2000)
    cost_usd: float = Field(default=0.0, ge=0, allow_inf_nan=False)
    input_tokens: int = Field(default=0, ge=0)
    output_tokens: int = Field(default=0, ge=0)


class APIModel(BaseModel):
    model_config = ConfigDict(extra="allow")


def jsonable(value: Any) -> Any:
    if isinstance(value, BaseModel):
        return value.model_dump()
    return value
