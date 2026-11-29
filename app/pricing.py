import asyncio
import os
import re
import time
from collections import Counter
from datetime import date, datetime, timezone
from decimal import Decimal, ROUND_HALF_UP
from math import isfinite
from typing import NamedTuple
from urllib.parse import urlsplit

import httpx

from .identification import normalized, normalized_title
from .schemas import Book, BookPrice, Item, ItemPrice, PriceConversion, PriceSource, SweepInfo

BOOK_APPRAISAL_THRESHOLD = 100
MARKETS = {"US": ("ebay.com", "$"), "GB": ("ebay.co.uk", "£")}
CURRENCIES = {"US": "USD", "GB": "GBP"}
BOOK_PRICE_FIELDS = ("replacement_cost", "used_value")
UNKNOWN_MODELS = {"", "unknown", "n a", "none", "not visible", "unreadable", "not legible", "not discernible", "unbranded"}
EXCLUDE = re.compile(r"\b(?:lot|bundle|box set|signed|rare|antiquarian|first edition"
                     r"|dollhouse|miniature|for parts|replacement part)\b")
NONPRINT = re.compile(r"\b(?:ebook|e book|pdf|digital|kindle|audiobook)\b")
ITEM_ACCESSORY = re.compile(r"\b(?:replacement|knobs?|insoles?|inserts?|remote control for|"
                            r"power adapter for|power supply for|charger for|spare parts?|sets?|pack of|"
                            r"cleaning|cloth|grease|oil|polish|strings?|picks?|straps?|cases?|stands?|"
                            r"tuners?|capos?)\b")


class Offer(NamedTuple):
    amount: float
    url: str
    title: str
    condition: str
    new: bool
    binding: str


def serpapi_enabled() -> bool:
    return os.environ.get("SERPAPI_ENABLED", "true").strip().lower() in {"true", "1", "yes", "on"}


def price_source(url: str, currency: str, method: str) -> PriceSource:
    return PriceSource(source=urlsplit(url).hostname or "", url=url, currency=currency, method=method,
                       retrieved_at=datetime.now(timezone.utc).isoformat())


def listing_offers(results: list[dict], domain: str, symbol: str, *, decisions: list[dict] | None = None) -> list[Offer]:
    offers = []
    for result in results:
        if not isinstance(result, dict):
            continue
        title = normalized_title(result.get("title") or "")
        condition = normalized(result.get("condition") or "")
        price = result.get("price") or {}
        url = urlsplit(result.get("link") or "")
        new = condition in {"brand new", "new"}
        used = condition in {"like new", "very good", "good", "acceptable", "pre owned", "used"}
        amount = price.get("extracted")
        raw = price.get("raw") or ""
        direct_listing = (url.scheme == "https" and url.hostname in {domain, f"www.{domain}"}
                          and not url.username and not url.password
                          and re.fullmatch(r"/itm/(?:[^/]+/)?\d+/?", url.path))
        variant = re.search(r"(?:^|&)(var=\d+)(?:&|$)", url.query)
        listing = url._replace(query=variant[1] if variant else "", fragment="").geturl() if direct_listing else None
        if not direct_listing:
            reason = "not_a_listing_in_market"
        elif not (new or used):
            reason = "unknown_condition"
        elif not isinstance(amount, (int, float)) or isinstance(amount, bool) or not isfinite(amount) or amount <= 0:
            reason = "missing_fixed_price"
        elif not re.fullmatch(re.escape(symbol) + r"[\d,]+\.\d{2}", raw.strip()):
            reason = "wrong_or_unclear_currency"
        elif result.get("bids"):
            reason = "auction"
        elif EXCLUDE.search(title):
            reason = "excluded_title_terms"
        else:
            reason = "eligible"
        if decisions is not None:
            decisions.append({"title": result.get("title"), "condition": result.get("condition"), "url": listing,
                              "amount_text": raw, "location": result.get("location"), "reason": reason})
        if reason != "eligible":
            continue
        subtitle = normalized_title(result.get("subtitle") or "")
        text = f" {title} {subtitle} "
        paperback = " paperback " in text or " softcover " in text
        hardcover = " hardcover " in text or " hardback " in text
        binding = "paperback" if paperback and not hardcover else "hardcover" if hardcover and not paperback else ""
        offers.append(Offer(amount, listing, text, condition, new, binding))
    return offers


def book_comparables(book: Book, rows: list[Offer], audit: list[dict]) -> list[Offer]:
    title = normalized_title(book.title)
    author = normalized(book.author)
    author_words = set(author.split())
    matches = []
    for offer in rows:
        if f" {title} " not in offer.title:
            reason = "title_mismatch"
        elif not author_words <= set(offer.title.replace(f" {title} ", " ", 1).split()):
            reason = "author_mismatch"
        elif not offer.binding or NONPRINT.search(offer.title):
            reason = "missing_print_format"
        elif book.isbn and f" {normalized(book.isbn)} " not in offer.title:
            reason = "isbn_not_shown"
        else:
            reason = "comparable"
            matches.append(offer)
        audit.append({"url": offer.url, "reason": reason, "binding": offer.binding})
    return matches


def item_query(item: Item) -> tuple[str, set[str], bool]:
    brand = item.brand_model.strip()
    has_brand = normalized(brand) not in UNKNOWN_MODELS
    material = item.material.strip() if normalized(item.material) not in UNKNOWN_MODELS else ""
    category = item.category
    description = normalized(item.description)
    for pattern, specificity in ((r"\balarm clock\b", "alarm clock"),
                                 (r"\b(?:slide|slides|sandal|sandals)\b", "slide"),
                                 (r"\bacoustic guitar\b", "acoustic guitar"),
                                 (r"\belectric guitar\b", "electric guitar"),
                                 (r"\bguitar\b", "guitar")):
        if re.search(pattern, description):
            category = specificity
            break
    if any(phrase in f" {description} " for phrase in (" wifi router ", " wi fi router ", " wireless router ")):
        # The general router search also returns woodworking tools and accessories.
        category = "wireless router"
        material = ""
    if "plush" in description.split():
        descriptors = [word for word in description.split()
                       if word not in {"large", "small", "medium", "plush", "toy", "stuffed", "animal",
                                       "pokemon", "the", "a", "an"}]
        category = " ".join([*descriptors, "plush"])
    query = f"{brand if has_brand else material} {category}".strip()
    return query, set(normalized(query).split()), has_brand


def item_match_reason(offer: Offer, keywords: set[str]) -> str:
    if not offer.new:
        return "used_offer"
    if ITEM_ACCESSORY.search(offer.title):
        return "accessory_or_set"
    words = set(offer.title.replace(" wi fi ", " wireless ").replace(" wifi ", " wireless ").split())
    if not all(word in words or (word.endswith("s") and word[:-1] in words) or f"{word}s" in words
               for word in keywords):
        return "category_or_model_mismatch"
    return "comparable"


def select_book_offers(matches: list[Offer], binding: str = "") -> dict[str, Offer]:
    def select_format(format_name: str) -> dict[str, Offer]:
        result = {}
        for field, new in zip(BOOK_PRICE_FIELDS, (True, False), strict=True):
            unique = {}
            for offer in matches:
                if offer.binding == format_name and offer.new == new:
                    unique.setdefault(offer.url, offer)
            sorted_offers = sorted(list(unique.values())[:5], key=lambda offer: offer.amount)
            if sorted_offers:
                result[field] = sorted_offers[(len(sorted_offers) - 1) // 2]
        return result

    if binding:
        return select_format(binding)
    return max((select_format(format_name) for format_name in ("paperback", "hardcover")), key=len)


def sourced_book_price(offer: Offer, currency: str, conversion: PriceConversion | None = None) -> BookPrice:
    source = price_source(offer.url, currency, f"eBay asking price for comparable {offer.binding}")
    amount = offer.amount
    if conversion:
        amount = float((Decimal(str(amount)) * Decimal(str(conversion.rate))).quantize(
            Decimal("0.01"), rounding=ROUND_HALF_UP,
        ))
    return BookPrice(**source.model_dump(), amount=amount, condition_assumed=offer.condition,
                     converted=conversion is not None, conversion=conversion)


async def exchange_rate(client: httpx.AsyncClient, base: str, currency: str) -> dict | None:
    url = f"https://api.frankfurter.dev/v2/providers/ecb/rate/{base.lower()}/{currency.lower()}"
    try:
        response = await client.get(url)
        response.raise_for_status()
        payload = response.json()
        rate = float(payload["rate"])
        rate_date = date.fromisoformat(payload["date"])
        if (not isfinite(rate) or rate <= 0 or payload["base"] != base or payload["quote"] != currency
                or rate_date > datetime.now(timezone.utc).date()):
            return None
        return {"rate": rate, "date": rate_date.isoformat(), "url": url}
    except (httpx.HTTPError, KeyError, TypeError, ValueError):
        return None


class EbayPrices:
    def __init__(self, key: str):
        self.key = key

    async def enrich(self, market: SweepInfo, books: list[Book], items: list[Item], *, compare_markets: bool = True) -> dict:
        other_market = "GB" if market.country == "US" else "US"
        other_currency = CURRENCIES[other_market]
        concurrency = asyncio.Semaphore(4)
        market_searches: dict[str, dict] = {country: {} for country in MARKETS}
        search_debug = market_searches[market.country]
        decisions: dict[str, dict] = {}
        local_offers: dict[str, dict[str, Offer]] = {}
        comparisons = []
        rate_limited = False
        outcome = "complete"
        async with httpx.AsyncClient(timeout=7) as client:
            searches: dict[tuple[str, str], asyncio.Task] = {}

            async def search(country: str, query: str) -> list[Offer]:
                nonlocal rate_limited
                async with concurrency:
                    started = time.monotonic()
                    domain, symbol = MARKETS[country]
                    # The live SerpApi engine accepts eBay's numeric code for domestic listings.
                    params = {"engine": "ebay", "ebay_domain": domain, "_nkw": query,
                              "buying_format": "BIN", "LH_PrefLoc": "1"}
                    entry = {"request": params, "status": "started", "candidates": []}
                    market_searches[country][query] = entry
                    if rate_limited:
                        entry["status"] = "skipped_after_rate_limit"
                        return []
                    try:
                        response = await client.get("https://serpapi.com/search.json", params={**params, "api_key": self.key})
                        entry["http_status"] = response.status_code
                        if response.status_code == 429:
                            rate_limited = True
                            entry["status"] = "rate_limited"
                            return []
                        if response.status_code in {400, 422}:
                            message = response.json().get("error")
                            if isinstance(message, str):
                                entry["provider_error"] = message.replace(self.key, "[redacted]")[:250]
                        response.raise_for_status()
                        payload = response.json()
                        entry["provider_search_id"] = payload.get("search_metadata", {}).get("id")
                        if payload.get("error"):
                            entry["status"] = "provider_error"
                            return []
                        offers = listing_offers(payload.get("organic_results", []), domain, symbol,
                                                decisions=entry["candidates"])
                        entry["status"] = "complete" if offers else "no_eligible_offers"
                        return offers
                    except asyncio.CancelledError:
                        entry["status"] = "cancelled"
                        raise
                    except (AttributeError, TypeError, ValueError, httpx.HTTPError) as error:
                        entry.update(status="request_or_parse_failed", error_type=type(error).__name__)
                        return []
                    finally:
                        entry["seconds"] = round(time.monotonic() - started, 3)

            async def listings(query: str, country: str = market.country) -> list[Offer]:
                key = country, query
                if key not in searches:
                    searches[key] = asyncio.create_task(search(country, query))
                return await searches[key]

            async def value_book(book: Book) -> None:
                if book.status != "identified":
                    decisions[book.id] = {"reason": book.status}
                    return
                if book.replacement_cost.url or book.used_value.url:
                    # The selected print format of a hand-checked offer may be unknown.
                    decisions[book.id] = {"reason": "hand_checked_offers"}
                    return
                if not book.author:
                    decisions[book.id] = {"reason": "missing_author_evidence"}
                    return
                query = f"{book.title} {book.author} book"
                entry = {"reason": "search_pending", "query": query, "candidates": [], "selected": {}}
                decisions[book.id] = entry
                offers = select_book_offers(book_comparables(book, await listings(query), entry["candidates"]))
                if any(offer.amount >= BOOK_APPRAISAL_THRESHOLD for offer in offers.values()):
                    book.status = "needs_appraisal"
                    entry.update(reason="appraisal_threshold", threshold=BOOK_APPRAISAL_THRESHOLD,
                                 qualifying_prices=[offer.amount for offer in offers.values()])
                    return
                local_offers[book.id] = offers
                for field, offer in offers.items():
                    setattr(book, field, sourced_book_price(offer, market.currency))
                    entry["selected"][field] = offer.url
                found = len(entry["selected"])
                entry["reason"] = ("both_offers" if found == 2 else "one_offer" if found else
                                   "no_book_comparable" if search_debug[query]["status"] == "complete"
                                   else search_debug[query]["status"])

            async def value_item(item: Item) -> None:
                if item.status != "unpriced":
                    decisions[item.id] = {"reason": "needs_appraisal" if item.status == "needs_appraisal" else "hand_checked_offers"}
                    return
                query, keywords, _ = item_query(item)
                entry = {"reason": "search_pending", "query": query, "candidates": [], "selected": {}}
                decisions[item.id] = entry
                offers = []
                for offer in await listings(query):
                    reason = item_match_reason(offer, keywords)
                    entry["candidates"].append({"url": offer.url, "reason": reason})
                    if reason == "comparable":
                        offers.append(offer)
                unique = list({offer.url: offer for offer in offers}.values())
                if len(unique) < 2:
                    entry["reason"] = ("insufficient_comparables" if search_debug[query]["status"] == "complete"
                                       else search_debug[query]["status"])
                    return
                ranked = sorted(unique[:5], key=lambda offer: offer.amount)
                # Use the middle three actual listings when enough comparables exist.
                range_offers = ranked[1:-1] if len(ranked) == 5 else ranked
                low, high = range_offers[0], range_offers[-1]
                source = price_source(low.url, market.currency, "eBay new asking price")
                item.replacement_cost = ItemPrice(**source.model_dump(), low=low.amount, high=high.amount,
                    high_offer=price_source(high.url, market.currency, source.method) if high.url != low.url else None)
                item.status = "range"
                entry.update(reason=item.status, selected={"low": low.url, "high": high.url})

            async def compare_book(book: Book, sample: bool) -> None:
                nonlocal rate_task
                entry = decisions[book.id]
                alternate = {"country": other_market, "candidates": [], "offers": {}}
                entry["alternate"] = alternate
                previous = local_offers[book.id]
                binding = next(iter(previous.values())).binding if previous else ""
                matches = book_comparables(book, await listings(entry["query"], other_market), alternate["candidates"])
                offers = select_book_offers(matches, binding)
                search_status = market_searches[other_market][entry["query"]]["status"]
                alternate["reason"] = ("comparable_offers" if offers else
                                       "no_book_comparable" if search_status == "complete" else search_status)
                if any(offer.amount >= BOOK_APPRAISAL_THRESHOLD for offer in offers.values()):
                    alternate["reason"] = "appraisal_threshold"
                    offers = {}
                alternate["offers"] = {field: sourced_book_price(offer, other_currency).model_dump()
                                       for field, offer in offers.items()}
                if sample:
                    comparisons.append({"book_id": book.id, "title": book.title, "author": book.author,
                                        "binding": binding or (next(iter(offers.values())).binding if offers else ""),
                                        "local": {field: getattr(book, field).model_dump() for field in previous},
                                        "second_market": alternate["offers"], "reason": alternate["reason"]})
                missing = {field: offer for field, offer in offers.items() if field not in previous}
                if not missing or search_debug[entry["query"]]["status"] not in {"complete", "no_eligible_offers"}:
                    return
                if rate_task is None:
                    rate_task = asyncio.create_task(exchange_rate(client, other_currency, market.currency))
                rate = await rate_task
                if not rate:
                    alternate["conversion_status"] = "rate_unavailable"
                    return
                converted = {field: sourced_book_price(offer, market.currency, PriceConversion(
                    original_currency=other_currency, original_amount=offer.amount, **rate,
                )) for field, offer in missing.items()}
                if any(price.amount >= BOOK_APPRAISAL_THRESHOLD for price in converted.values()):
                    book.status = "needs_appraisal"
                    for field in BOOK_PRICE_FIELDS:
                        setattr(book, field, BookPrice())
                    entry.update(reason="appraisal_threshold", selected={})
                    alternate["conversion_status"] = "appraisal_threshold"
                    return
                for field, price in converted.items():
                    setattr(book, field, price)
                    entry["selected"][field] = price.url
                alternate["conversion_status"] = "converted"
                entry["reason"] = "converted_offer"

            rate_task = None
            all_lines = books + items
            jobs = [value_book(book) for book in books] + [value_item(item) for item in items]
            try:
                async with asyncio.timeout(75 if compare_markets else 45):
                    results = await asyncio.gather(*jobs, return_exceptions=True)
                    for line, result in zip(all_lines, results, strict=True):
                        if isinstance(result, BaseException):
                            decisions.setdefault(line.id, {}).update(reason="pricing_error", error_type=type(result).__name__)
                    if compare_markets and not rate_limited:
                        eligible = [book for book in books if book.id in local_offers and book.status == "identified"]
                        sample = {}
                        for book in sorted(eligible, key=lambda book: len(local_offers[book.id]), reverse=True):
                            sample.setdefault(decisions[book.id]["query"], book.id)
                        sample_ids = set(list(sample.values())[:10])
                        followups = [book for book in eligible
                                     if book.id in sample_ids or len(local_offers[book.id]) < len(BOOK_PRICE_FIELDS)]
                        results = await asyncio.gather(*(compare_book(book, book.id in sample_ids) for book in followups),
                                                       return_exceptions=True)
                        for book, result in zip(followups, results, strict=True):
                            if isinstance(result, BaseException):
                                decisions[book.id]["alternate"] = {"reason": "pricing_error", "error_type": type(result).__name__}
            except TimeoutError:
                outcome = "time_budget_reached"
                for line in all_lines:
                    entry = decisions.setdefault(line.id, {"reason": "search_pending"})
                    if entry["reason"] == "search_pending":
                        entry["reason"] = "time_budget_reached"
        all_searches = [search for country in market_searches.values() for search in country.values()]
        return {"status": "rate_limited" if rate_limited else outcome, "provider": "SerpApi eBay",
                "searches": search_debug, "alternate_searches": market_searches[other_market],
                "search_requests": sum("seconds" in search for search in all_searches),
                "market_comparison": {"country": other_market, "currency": other_currency,
                                      "books": sorted(comparisons, key=lambda record: record["book_id"])},
                "decisions": decisions,
                "search_status_counts": dict(Counter(search["status"] for search in all_searches))}
