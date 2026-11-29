import argparse
import asyncio
import os
from datetime import datetime, timezone
from pathlib import Path
from tempfile import mkdtemp

import httpx
from dotenv import load_dotenv

from app.packet import MISSING_BOOK_OFFER, MISSING_ITEM_OFFER, build_packet, pricing_reviews, render_report
from app.pricing import EbayPrices, serpapi_enabled
from app.schemas import Packet
from app.vision_trace import write_json


async def check_account(key: str) -> None:
    async with httpx.AsyncClient(timeout=7) as client:
        response = await client.get("https://serpapi.com/account.json", params={"api_key": key})
        response.raise_for_status()
    account = response.json()
    for field, label in (("plan_name", "Plan"), ("searches_per_month", "Monthly searches"),
                         ("total_searches_left", "Remaining searches"), ("account_rate_limit_per_hour", "Hourly limit")):
        if field in account:
            print(f"{label}: {account[field]}")


async def price_run(root: Path, key: str, local_only: bool) -> None:
    original = Packet.model_validate_json((root / "claim_packet.json").read_text(encoding="utf-8"))
    trace = await EbayPrices(key).enrich(original.sweep, original.books, original.items, compare_markets=not local_only)
    trace.update(country=original.sweep.country, currency=original.sweep.currency,
                 repriced_at=datetime.now(timezone.utc).isoformat())
    reviews = [review for review in original.review_queue if review.reason not in {MISSING_BOOK_OFFER, MISSING_ITEM_OFFER}]
    reviews.extend(pricing_reviews(original.books, original.items, reviews))
    priced = build_packet(original.sweep, original.books, reviews, original.room, original.items)
    output = Path(mkdtemp(prefix="pricing-replay-", dir=root))
    write_json(output / "pricing.json", trace)
    write_json(output / "claim_packet.json", priced.model_dump(mode="json"))
    (output / "claim_report.html").write_text(
        render_report(priced, trace, frame_prefix="../", pricing_replay=True), encoding="utf-8",
    )
    paired = sum(bool(book.replacement_cost.url and book.used_value.url) for book in priced.books)
    compared = len(trace["market_comparison"]["books"])
    print(f"{trace['status']} | {paired} books with both offers | {compared} works compared | {trace['search_requests']} search requests")
    print(output.resolve())


def main() -> None:
    parser = argparse.ArgumentParser(description="Check SerpApi or reprice saved capture evidence.")
    parser.add_argument("run", type=Path, nargs="?", help="Saved sweep directory containing claim_packet.json")
    parser.add_argument("--check-account", action="store_true", help="Check the account without spending a search")
    parser.add_argument("--local-only", action="store_true", help="Search only the sweep market for this replay")
    args = parser.parse_args()
    if args.check_account == (args.run is not None):
        parser.error("Choose either --check-account or a saved sweep directory.")
    load_dotenv(Path(__file__).resolve().parents[1] / ".env")
    if not args.check_account and not serpapi_enabled():
        raise SystemExit("SerpApi searches are paused by SERPAPI_ENABLED in the local .env file.")
    key = os.environ.get("SERPAPI_API_KEY")
    if not key:
        raise SystemExit("SERPAPI_API_KEY is missing from the local .env file.")
    try:
        asyncio.run(check_account(key) if args.check_account else price_run(args.run, key, args.local_only))
    except httpx.HTTPStatusError as error:
        raise SystemExit(f"SerpApi account check failed (HTTP {error.response.status_code}).") from None
    except httpx.HTTPError as error:
        raise SystemExit(f"SerpApi connection failed ({type(error).__name__}).") from None


if __name__ == "__main__":
    main()
