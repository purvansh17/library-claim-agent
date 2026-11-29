from decimal import Decimal
from html import escape

from .schemas import Book, BookPrice, Item, Packet, PriceSource, Review, Room, SweepInfo, Totals

MISSING_BOOK_OFFER = "A sourced new or used offer is missing."
BOOK_PRICE_APPRAISAL = "Comparable asking price reached the appraisal threshold."
MISSING_ITEM_OFFER = "No sourced replacement offer."


def pricing_reviews(books: list[Book], items: list[Item], reviews: list[Review]) -> list[Review]:
    existing = {review.ref_id for review in reviews}
    missing = [Review(ref_id=book.id, reason=MISSING_BOOK_OFFER) for book in books
               if book.status == "identified" and not (book.replacement_cost.url and book.used_value.url)]
    missing.extend(Review(ref_id=book.id, reason=BOOK_PRICE_APPRAISAL) for book in books
                   if book.status == "needs_appraisal" and book.id not in existing)
    missing.extend(Review(ref_id=item.id, reason=MISSING_ITEM_OFFER) for item in items if item.status == "unpriced")
    return missing


def build_packet(
    sweep: SweepInfo, books: list[Book], reviews: list[Review], room: Room | None = None, items: list[Item] | None = None,
) -> Packet:
    def priced_amount(book: Book, field: str) -> Decimal:
        price = getattr(book, field)
        if book.status == "identified" and price.source and price.url and price.retrieved_at:
            return Decimal(str(price.amount))
        return Decimal(0)

    identified = sum(bool(book.title) for book in books)
    replacement = [priced_amount(book, "replacement_cost") for book in books]
    used = [priced_amount(book, "used_value") for book in books]
    items = items or []
    valued_items = [item.replacement_cost for item in items
                    if item.status in {"priced", "range"} and item.replacement_cost.url]
    return Packet(sweep=sweep, books=books, room=room or Room(), items=items, totals=Totals(
        book_count=len(books),
        books_identified=identified,
        books_unidentified=len(books) - identified,
        shelf_run_m=round(sum(book.spine_thickness_cm for book in books) / 100, 3),
        books_replacement_cost=float(sum(replacement)),
        books_used_value=float(sum(used)),
        items_replacement_cost_low=float(sum(Decimal(str(price.low)) for price in valued_items)),
        items_replacement_cost_high=float(sum(Decimal(str(price.high)) for price in valued_items)),
        excluded_from_totals=sum(new == 0 and secondhand == 0 for new, secondhand in zip(replacement, used))
        + len(items) - len(valued_items),
    ), review_queue=reviews)


def offer_label(source: PriceSource, amount: float, condition: str = "") -> str:
    if not source.url.startswith(("https://", "http://")) or not amount:
        return "Unavailable"
    date = source.retrieved_at[:10]
    details = " · ".join(part for part in (condition, source.method, date) if part)
    label = (f'<a href="{escape(source.url, quote=True)}">{escape(source.currency)} {amount:,.2f}</a>'
             f'<br><small>{escape(details)}</small>')
    if isinstance(source, BookPrice) and source.conversion:
        conversion = source.conversion
        label += (f'<br><small>Converted from {escape(conversion.original_currency)} {conversion.original_amount:,.2f} · '
                  f'<a href="{escape(conversion.url, quote=True)}">ECB rate for {escape(conversion.date)}</a></small>')
    return label


def room_summary(room: Room, frame_prefix: str = "") -> str:
    def metres(value: float) -> str:
        return f"{value:g} m" if value else "Unavailable"

    def area(square_m: float, square_ft: float | None) -> str:
        return f"{square_m:g} m² / {square_ft:g} ft²" if square_ft is not None else "Unavailable"

    links = " ".join(f'<a href="{escape(frame_prefix + frame, quote=True)}">Frame {index}</a>'
                     for index, frame in enumerate(room.frame_refs, 1))
    return f"""<p>Length {metres(room.length_m)} · Width {metres(room.width_m)} · Ceiling height {metres(room.height_m)}</p>
<ul><li>Floor area {area(room.floor_area_m2, room.floor_area_ft2)}</li>
<li>Gross wall area {area(room.wall_area_m2, room.wall_area_ft2)}</li>
<li>Shelving-covered area on the captured wall {area(room.shelved_wall_area_m2, room.shelved_wall_area_ft2)}</li></ul>
<p>{escape(room.shape)} {escape(room.scale_method)} {links}</p>"""


def comparison_table(comparison: dict, primary_currency: str) -> str:
    records = comparison.get("books", [])
    if not records:
        return ""
    rows = []
    for record in records:
        cells = []
        for market in ("local", "second_market"):
            for field in ("replacement_cost", "used_value"):
                price = BookPrice.model_validate(record[market].get(field, {}))
                cells.append(f"<td>{offer_label(price, price.amount, price.condition_assumed)}</td>")
        rows.append(f'<tr><td>{escape(record["title"])}<br><small>{escape(record["binding"])}</small></td>'
                    f'{"".join(cells)}</tr>')
    alternate_currency = escape(comparison["currency"])
    primary = escape(primary_currency)
    return f"""<h2>Book price comparison</h2>
<p>{len(records)} distinct works searched in both markets. Prices shown in each market's own currency.</p>
<div class="table-scroll"><table><thead><tr><th>Work</th><th>{primary} new</th><th>{primary} used</th>
<th>{alternate_currency} new</th><th>{alternate_currency} used</th></tr></thead><tbody>{"".join(rows)}</tbody></table></div>"""


def render_report(packet: Packet, pricing: dict | None = None, *, frame_prefix: str = "", pricing_replay: bool = False) -> str:
    rows = []
    for book in packet.books:
        if book.spine_height_cm:
            dimensions = f"{book.spine_height_cm:g} × {book.spine_thickness_cm:g} cm"
        else:
            dimensions = "Unavailable"
        rows.append(f"""<tr><td>{escape(book.shelf)} / {book.position}</td>
<td>{escape(book.title or 'Unidentified')}<br>{escape(book.author)}</td>
<td>{escape(book.status.replace('_', ' '))}</td><td>{dimensions}</td>
<td>{offer_label(book.replacement_cost, book.replacement_cost.amount, book.replacement_cost.condition_assumed)}</td>
<td>{offer_label(book.used_value, book.used_value.amount, book.used_value.condition_assumed)}</td>
<td><a href="{escape(frame_prefix + book.frame_ref, quote=True)}">Frame</a></td></tr>""")
    item_rows = []
    for item in packet.items:
        size = item.dimensions_cm
        dimensions = " × ".join(f"{axis:g}" if axis else "—" for axis in (size.w, size.h, size.d)) + " cm"
        price = item.replacement_cost
        labels = offer_label(price, price.low)
        if price.high_offer:
            labels += "<br>" + offer_label(price.high_offer, price.high)
        info = " · ".join(part for part in (item.material, item.brand_model, "Print confirmed" if item.confirmed_print else "") if part)
        item_rows.append(f"""<tr><td>{escape(item.category)}<br>{escape(item.description)}<br><small>{escape(info)}</small></td>
<td>{dimensions}</td><td>{escape(item.status.replace('_', ' '))}</td><td>{labels}</td>
<td><a href="{escape(frame_prefix + item.frame_ref, quote=True)}">Frame</a></td></tr>""")
    review = "".join(f"<li><strong>{escape(entry.ref_id)}</strong> {escape(entry.reason)}</li>"
                     for entry in packet.review_queue)
    totals = packet.totals
    measured = sum(book.spine_thickness_cm > 0 for book in packet.books)
    shelf_run = (f"Measured spine run {totals.shelf_run_m:g} m across {measured} of {totals.book_count} books."
                 if measured else "Measured spine run unavailable.")
    return f"""<!doctype html>
<html lang="en"><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Library claim report</title>
<style>
body {{ font: 16px/1.5 system-ui, sans-serif; max-width: 950px; margin: 2rem auto; padding: 0 1rem; }}
table {{ width: 100%; border-collapse: collapse; }}
td, th {{ padding: 0.45rem; border-bottom: 1px solid #aaa; text-align: left; }}
.table-scroll {{ overflow-x: auto; }}
@media print {{ tr {{ break-inside: avoid; }} }}
</style>
<h1>Library claim report</h1>
{"<p>Pricing replay on saved capture evidence.</p>" if pricing_replay else ""}
<p>Sweep {escape(packet.sweep.id)} · {escape(packet.sweep.captured_at)} ·
{escape(packet.sweep.country)} / {escape(packet.sweep.currency)}</p>
<p>{totals.book_count} books · {totals.books_identified} identified · {totals.books_unidentified} unidentified</p>
<p>{shelf_run}</p>
<p>Sourced book totals in {escape(packet.sweep.currency)}:
{totals.books_replacement_cost:,.2f} replacement · {totals.books_used_value:,.2f} used.
Non-book replacement {totals.items_replacement_cost_low:,.2f} to {totals.items_replacement_cost_high:,.2f}.
{totals.excluded_from_totals} lines without any sourced price.</p>
<h2>Books</h2>
<div class="table-scroll"><table><thead><tr><th>Shelf / position</th><th>Work</th><th>Status</th><th>Spine (height × thickness)</th><th>New</th><th>Used</th><th>Evidence</th></tr></thead>
<tbody>{''.join(rows)}</tbody></table></div>
{comparison_table((pricing or {}).get("market_comparison", {}), packet.sweep.currency)}
<h2>Non-book items</h2>
<div class="table-scroll"><table><thead><tr><th>Item</th><th>W × H × D</th><th>Status</th><th>Replacement</th><th>Evidence</th></tr></thead>
<tbody>{''.join(item_rows) or '<tr><td colspan="5">No items recorded.</td></tr>'}</tbody></table></div>
<h2>Room area</h2>{room_summary(packet.room, frame_prefix)}
<h2>Review queue</h2><ul>{review}</ul></html>"""
