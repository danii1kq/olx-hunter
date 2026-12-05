"""Получение публичных карточек OLX через обычный браузер."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
import time
from urllib.parse import quote, urljoin

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, sync_playwright
from pydantic import ValidationError

from .listings import Listing, filter_reason

OLX_TIMEZONE = timezone(timedelta(hours=5))
MONTHS = {
    "января": 1, "февраля": 2, "марта": 3, "апреля": 4,
    "мая": 5, "июня": 6, "июля": 7, "августа": 8,
    "сентября": 9, "октября": 10, "ноября": 11, "декабря": 12,
}


@dataclass
class SearchResult:
    listings: list[Listing]
    errors: int = 0
    error: str | None = None


def parse_date(text: str, now: datetime) -> datetime | None:
    local = now.astimezone(OLX_TIMEZONE)
    text = text.casefold()
    match = re.search(r"(сегодня|вчера)\s+в\s+(\d{1,2}):(\d{2})", text)
    if match:
        day = local.date() - timedelta(days=match.group(1) == "вчера")
        try:
            return datetime(day.year, day.month, day.day, int(match.group(2)), int(match.group(3)), tzinfo=OLX_TIMEZONE)
        except ValueError:
            return None
    match = re.search(r"(\d{1,2})\s+([а-яё]+)\s+(\d{4})", text)
    if match and match.group(2) in MONTHS:
        try:
            return datetime(int(match.group(3)), MONTHS[match.group(2)], int(match.group(1)), tzinfo=OLX_TIMEZONE)
        except ValueError:
            return None
    return None


def parse_price(text: str) -> int | None:
    match = re.search(r"([\d\s\u00a0\u202f]+)\s*(?:тг\.?|₸)", text.casefold())
    if not match:
        return None
    digits = re.sub(r"\D", "", match.group(1))
    return int(digits) if digits and int(digits) > 0 else None


def matches_query(title: str, query: str) -> bool:
    words = re.findall(r"[^\W_]+", query.casefold())
    title_words = set(re.findall(r"[^\W_]+", title.casefold()))
    return bool(words) and all(word in title_words for word in words)


def collect(config, limit: int = 20, on_listing=None) -> SearchResult:
    result = SearchResult([])
    now = datetime.now(timezone.utc)
    search_url = "https://www.olx.kz/d/list/q-" + quote(config.query.strip().replace(" ", "-"), safe="-") + "/"
    last_navigation = 0.0

    def navigate(page, url):
        nonlocal last_navigation
        for attempt in range(3):
            delay = (3 if attempt < 2 else 6) - (time.monotonic() - last_navigation)
            if delay > 0:
                time.sleep(delay)
            last_navigation = time.monotonic()
            try:
                response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
            except PlaywrightTimeout:
                if attempt == 2:
                    raise
                continue
            if response is None:
                raise ValueError("OLX не вернул ответ")
            if response.status in (401, 403, 429):
                raise ValueError(f"OLX ограничил доступ (HTTP {response.status})")
            if response.status >= 500 and attempt < 2:
                continue
            if response.status >= 400:
                raise ValueError(f"OLX вернул HTTP {response.status}")
            return

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(locale="ru-RU")
                navigate(page, search_url)
                page.wait_for_timeout(1500)
                cards = page.locator('[data-cy="l-card"]')
                if cards.count() == 0:
                    body = page.locator("body").inner_text().casefold()
                    if "ничего не найдено" not in body and "не найдено объявлений" not in body:
                        raise ValueError("OLX не показал карточки. Возможно, страница изменилась или доступ ограничен")
                candidates = []
                seen = set()
                for index in range(min(cards.count(), 100)):
                    card = cards.nth(index)
                    try:
                        link = card.locator('a[href*="/obyavlenie/"]').first
                        title = card.locator('[data-testid="ad-card-title"]').first
                        price = card.locator('[data-testid="ad-price"]').first
                        location = card.locator('[data-testid="location-date"]').first
                        if not (link.count() and title.count() and price.count() and location.count()):
                            result.errors += 1
                            continue
                        location_text = location.inner_text()
                        location_parts = re.split(r"\s+-\s+", location_text, maxsplit=1)
                        city = location_parts[0].split(",", 1)[0].strip()
                        published = parse_date(location_parts[1], now) if len(location_parts) > 1 else None
                        image = card.locator("img").first
                        image_url = image.get_attribute("src") if image.count() else None
                        listing = Listing(url=urljoin("https://www.olx.kz", link.get_attribute("href")),
                                          title=title.inner_text(), price_kzt=parse_price(price.inner_text()),
                                          city=city, published_at=published, image_url=image_url)
                        if (listing.url not in seen and matches_query(listing.title, config.query)
                                and filter_reason(listing, config, now) is None):
                            seen.add(listing.url)
                            candidates.append(listing)
                            if len(candidates) >= limit:
                                break
                    except (PlaywrightError, ValidationError, ValueError, TypeError):
                        result.errors += 1
                for listing in candidates:
                    navigate(page, listing.url)
                    description = page.locator('[data-cy="ad_description"]').first
                    if not description.count():
                        result.errors += 1
                        continue
                    details = page.locator('[data-testid="ad-parameters-container"]').first
                    published = page.locator('[data-cy="ad-posted-at"]').first
                    price = page.locator('[data-testid="ad-price-container"]').first
                    listing.description = description.inner_text()[:20000]
                    if details.count():
                        listing.attributes = {"parameters": details.inner_text()[:3000]}
                    if published.count():
                        listing.published_at = parse_date(published.inner_text(), now)
                    if price.count():
                        listing.price_kzt = parse_price(price.inner_text())
                    result.listings.append(listing)
                    if on_listing:
                        on_listing(listing)
            finally:
                browser.close()
    except (PlaywrightError, ValueError) as exc:
        result.error = str(exc).splitlines()[0]
    return result
