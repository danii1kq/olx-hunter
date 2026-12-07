from pathlib import Path
import tomllib

from pydantic import BaseModel, ConfigDict, Field


class AIConfig(BaseModel):
    model_config = ConfigDict(extra="forbid")
    model: str = Field(default="hy4-flash", min_length=1)
    max_per_run: int = Field(default=20, ge=1, le=100)
    max_per_day: int = Field(default=50, ge=1, le=1000)
    workers: int = Field(default=3, ge=1, le=8)


class Config(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)
    query: str = Field(min_length=1, max_length=120)
    city: str = Field(min_length=1, max_length=120)
    max_price_kzt: int = Field(gt=0, strict=True)
    max_age_hours: int = Field(default=72, ge=1, le=168, strict=True)
    min_score: int = Field(default=8, ge=1, le=10, strict=True)
    desired: list[str] = Field(default_factory=list, max_length=20)
    red_flags: list[str] = Field(default_factory=list, max_length=20)
    reference_price_kzt: int | None = Field(default=None, gt=0, strict=True)
    request_delay_seconds: float = Field(default=1.0, ge=0.0, le=10.0)
    max_pages: int = Field(default=10, ge=1, le=100)
    max_navigations: int = Field(default=60, ge=1, le=500)
    watch_interval_seconds: int = Field(default=120, ge=15, le=3600)
    ai: AIConfig = Field(default_factory=AIConfig)


def load_config(path: Path) -> Config:
    with path.open("rb") as file:
        return Config.model_validate(tomllib.load(file))
