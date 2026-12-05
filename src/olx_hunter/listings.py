from datetime import datetime, timedelta, timezone
from pathlib import Path
import json
import re
from urllib.parse import urlsplit, urlunsplit

from pydantic import BaseModel, ConfigDict, Field, field_validator


class Listing(BaseModel):
    model_config = ConfigDict(extra="ignore", str_strip_whitespace=True)
    url: str
    title: str = Field(min_length=1, max_length=500)
    price_kzt: int | None = Field(default=None, gt=0, strict=True)
    city: str | None = None
    published_at: datetime | None = None
    description: str = Field(default="", max_length=20000)
    attributes: dict[str, str | int | float | bool | None] = Field(default_factory=dict)
    image_url: str | None = None

    @field_validator("image_url")
    @classmethod
    def valid_image_url(cls, value: str | None) -> str | None:
        if not value:
            return None
        parts = urlsplit(value)
        host = parts.hostname or ""
        if parts.scheme != "https" or not (host == "olxcdn.com" or host.endswith(".olxcdn.com")):
            return None
        if parts.username or parts.password or parts.port not in (None, 443):
            return None
        return value

    @field_validator("url")
    @classmethod
    def valid_url(cls, value: str) -> str:
        parts = urlsplit(value)
        if parts.scheme != "https" or parts.hostname not in {"olx.kz", "www.olx.kz"}:
            raise ValueError("Требуется ссылка HTTPS на OLX.kz")
        if parts.username or parts.password or parts.port not in (None, 443) or parts.path in ("", "/"):
            raise ValueError("Некорректная ссылка на объявление")
        return urlunsplit(("https", "www.olx.kz", parts.path, "", ""))

    @field_validator("published_at")
    @classmethod
    def timezone_required(cls, value: datetime | None) -> datetime | None:
        if value is not None and (value.tzinfo is None or value.utcoffset() is None):
            raise ValueError("Дата должна содержать часовой пояс")
        return value.astimezone(timezone.utc) if value else None


def read_listings(path: Path) -> tuple[list[Listing], int]:
    if path.stat().st_size > 2 * 1024 * 1024:
        raise ValueError("Файл больше 2 МиБ")
    data = json.loads(path.read_text(encoding="utf-8-sig"))
    if not isinstance(data, list) or len(data) > 50:
        raise ValueError("Ожидается JSON-массив не более чем из 50 объявлений")
    result = []
    errors = 0
    seen = set()
    for item in data:
        try:
            listing = Listing.model_validate(item)
        except (ValueError, TypeError):
            errors += 1
            continue
        if listing.url not in seen:
            seen.add(listing.url)
            result.append(listing)
    return result, errors


def filter_reason(listing: Listing, config, now: datetime) -> str | None:
    if listing.price_kzt is None:
        return "unknown_price"
    if listing.price_kzt > config.max_price_kzt:
        return "price_above_limit"
    if not listing.city:
        return "unknown_city"
    if listing.city.casefold() != config.city.casefold():
        return "wrong_city"
    if listing.published_at is None:
        return "unknown_date"
    if not now - timedelta(hours=config.max_age_hours) <= listing.published_at <= now:
        return "outside_age_window"
    return None


def redact(text: str) -> str:
    text = re.sub(r"https?://\S+|www\.\S+|[\w.+-]+@[\w.-]+\.[a-zA-Z]{2,}", "[контакт]", text)
    return re.sub(r"(?<!\w)(?:\+?\d[\d ()-]{7,}\d)(?!\w)", "[контакт]", text)
