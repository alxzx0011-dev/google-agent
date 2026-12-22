"""Pydantic request and response models for the API."""

from typing import Any, Optional

from pydantic import BaseModel, Field, field_validator


class ResearchRequest(BaseModel):
    business: str = Field(min_length=2, max_length=500, description="Business name and city")

    @field_validator("business")
    @classmethod
    def clean_business(cls, value: str) -> str:
        cleaned = " ".join((value or "").split())
        if len(cleaned) < 2:
            raise ValueError("Business name must contain at least 2 characters")
        return cleaned


class ResearchResponse(BaseModel):
    report_id: int
    business_name: str
    report: str
    results: dict[str, Any] = Field(default_factory=dict)
    intelligence: dict[str, Any] = Field(default_factory=dict)
    status: str = "completed"
    duration_seconds: Optional[float] = None
    created_at: Optional[str] = None
    updated_at: Optional[str] = None
    search_count: Optional[int] = None


class ResearchStartResponse(BaseModel):
    job_id: str
    status: str
    message: str = "Research job started"


class ResearchJobResponse(BaseModel):
    job_id: str
    business: str
    status: str
    created_at: str
    updated_at: Optional[str] = None
    duration_seconds: Optional[float] = None
    error: Optional[str] = None
    progress: dict[str, Any] = Field(default_factory=dict)
    result: Optional[dict[str, Any]] = None


class ReportSummary(BaseModel):
    id: int
    business_name: str
    user_prompt: str
    status: str = "completed"
    duration_seconds: Optional[float] = None
    created_at: str
    updated_at: Optional[str] = None
    search_count: Optional[int] = 1


class RegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    email: str = Field(min_length=5, max_length=200)
    password: str = Field(min_length=6, max_length=200)


class LoginRequest(BaseModel):
    email: str = Field(min_length=5, max_length=200)
    password: str = Field(min_length=1, max_length=200)
