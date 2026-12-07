"""Получение публичных карточек OLX через обычный браузер."""

from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import re
import time
from urllib.parse import quote, urldefrag, urljoin, urlsplit

from playwright.sync_api import Error as PlaywrightError, TimeoutError as PlaywrightTimeout, sync_playwright

from .listings import Listing, filter_reason, olx_id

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
    limited: bool = False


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

class NavigationError(Exception):
    pass


class UnavailableListing(NavigationError):
    pass


SEARCH_READY = """() => document.querySelector('[data-cy="l-card"]') ||
    /ничего не найдено|не найдено объявлений|нет объявлений|похожие объявления не найдены/i
        .test(document.body?.innerText || '')"""

READ_SEARCH = """() => {
    const text = (card, selector) => card.querySelector(selector)?.innerText ?? '';
    const forward = document.querySelector('a[data-testid="pagination-forward"]');
    return {
        next: forward?.getAttribute('aria-disabled') === 'true' ? null : forward?.getAttribute('href'),
        cards: Array.from(document.querySelectorAll('[data-cy="l-card"]'), card => ({
            href: card.querySelector('a[href*="/obyavlenie/"]')?.getAttribute('href'),
            title: text(card, '[data-testid="ad-card-title"]'),
            price: text(card, '[data-testid="ad-price"]'),
            location: text(card, '[data-testid="location-date"]'),
            image: card.querySelector('img')?.getAttribute('src'),
        })),
    };
}"""

READ_DETAIL = """() => {
    const text = (selector) => document.querySelector(selector)?.innerText ?? null;
    return {
        description: text('[data-cy="ad_description"]'),
        parameters: text('[data-testid="ad-parameters-container"]'),
        published: text('[data-cy="ad-posted-at"]'),
        price: text('[data-testid="ad-price-container"]'),
        blocked: /captcha|access denied|проверка безопасности/i.test(document.title),
    };
}"""


def _public_url(url):
    parts = urlsplit(url)
    return (parts.scheme == "https" and parts.netloc in {"www.olx.kz", "olx.kz"})


def _listing_from_card(card, base_url, observed_at):
    url = urljoin(base_url, card["href"])
    if not _public_url(url) or not re.fullmatch(r"/(?:d/)?(?:kk/)?obyavlenie/[^/]+\.html", urlsplit(url).path):
        return None
    location = re.split(r"\s+-\s+", card["location"], maxsplit=1)
    return Listing(
        url=url, title=card["title"], price_kzt=parse_price(card["price"]),
        city=location[0].split(",", 1)[0].strip() or None,
        published_at=parse_date(location[1], observed_at) if len(location) > 1 else None,
        image_url=card["image"],
    )


def collect(config, limit: int | None = None, on_listing=None, known=None,
            cancelled=None) -> SearchResult:
    result = SearchResult([])
    started_at = datetime.now(timezone.utc)
    query = "-".join(config.query.split())
    search_url = "https://www.olx.kz/d/list/q-" + quote(query, safe="-") + "/"
    last_navigation = 0.0
    navigations = 0
    pages = 0

    def navigate(page, url, *, detail=False):
        nonlocal last_navigation, navigations
        if navigations >= config.max_navigations:
            raise NavigationError("Достигнут предел переходов по OLX.")
        navigations += 1
        response = None
        for attempt in range(3):
            pause = max(config.request_delay_seconds, 0.5) + (0 if attempt == 0 else 3 * attempt)
            delay = pause - (time.monotonic() - last_navigation)
            if delay > 0:
                time.sleep(delay)
            last_navigation = time.monotonic()
            try:
                response = page.goto(url, wait_until="domcontentloaded", timeout=30000)
                if response and response.status >= 500 and attempt < 2:
                    continue
                break
            except PlaywrightTimeout:
                if attempt == 2:
                    raise
        if response is None or not _public_url(page.url):
            raise NavigationError("OLX не вернул страницу по ожидаемому адресу.")
        if response.status in (401, 403, 429):
            raise NavigationError(f"OLX ограничил доступ (HTTP {response.status}).")
        if detail and response.status in (404, 410):
            raise UnavailableListing()
        if response.status >= 400:
            raise NavigationError(f"OLX вернул HTTP {response.status}.")

    visited = set()
    seen = set()
    known = known or set()
    selected = 0

    def stopped():
        return cancelled is not None and cancelled.is_set()

    def store(listing, reason=None):
        if on_listing is None:
            result.listings.append(listing)
        else:
            on_listing(listing, reason)

    try:
        with sync_playwright() as playwright:
            browser = playwright.chromium.launch(headless=True)
            try:
                page = browser.new_page(locale="ru-RU")
                page.route(
                    "**/*",
                    lambda route: route.abort()
                    if route.request.resource_type in {"image", "media", "font"}
                    else route.continue_(),
                )
                while search_url and not stopped():
                    if search_url in visited:
                        raise NavigationError("OLX повторил ссылку на страницу выдачи.")
                    visited.add(search_url)
                    pages += 1
                    navigate(page, search_url)
                    try:
                        page.wait_for_function(SEARCH_READY, timeout=5000)
                    except PlaywrightTimeout as exc:
                        raise NavigationError("OLX не показал карточки или известный пустой результат.") from exc
                    observed_at = datetime.now(timezone.utc)
                    search = page.evaluate(READ_SEARCH)
                    base_url = page.url
                    next_url = urldefrag(urljoin(base_url, search["next"])).url if search["next"] else None
                    for card in search["cards"]:
                        if stopped():
                            break
                        if not card["href"] or not card["title"]:
                            result.errors += 1
                            continue
                        if not matches_query(card["title"], config.query):
                            continue
                        try:
                            listing = _listing_from_card(card, base_url, observed_at)
                        except (ValueError, TypeError):
                            result.errors += 1
                            continue
                        if listing is None:
                            result.errors += 1
                            continue
                        identity = olx_id(listing.url) or listing.url
                        if identity in seen or filter_reason(
                            listing, config, observed_at, since=started_at, allow_unknown=True
                        ):
                            continue
                        seen.add(identity)
                        if identity in known:
                            continue
                        try:
                            navigate(page, listing.url, detail=True)
                        except UnavailableListing:
                            continue

                        details = page.evaluate(READ_DETAIL)
                        if details["blocked"]:
                            raise NavigationError("OLX показал страницу ограничения доступа.")
                        if all(details[field] is None for field in ("description", "published", "price", "parameters")):
                            result.errors += 1
                            store(listing, "detail_unavailable")
                        else:
                            updates = {"description": (details["description"] or "")[:20000]}
                            if details["parameters"]:
                                updates["attributes"] = {"parameters": details["parameters"][:3000]}
                            if details["published"] is not None:
                                updated_date = parse_date(details["published"], datetime.now(timezone.utc))
                                if updated_date is not None:
                                    updates["published_at"] = updated_date
                            if details["price"] is not None:
                                updates["price_kzt"] = parse_price(details["price"])
                            listing = listing.model_copy(update=updates)
                            if filter_reason(listing, config, datetime.now(timezone.utc), since=started_at):
                                continue
                            store(listing)
                        selected += 1
                        if limit is not None and selected >= limit:
                            result.limited = True
                            return result
                    if stopped():
                        break
                    if next_url and (not _public_url(next_url) or urlsplit(next_url).path != urlsplit(base_url).path):
                        raise NavigationError("OLX указал неожиданный адрес следующей страницы.")
                    search_url = next_url
                    if search_url and pages >= config.max_pages:
                        result.limited = True
                        break
            finally:
                browser.close()
    except NavigationError as exc:
        result.error = str(exc)
    except PlaywrightError:
        result.error = "Браузер не смог загрузить страницу OLX."
    return result
