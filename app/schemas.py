from typing import Literal

from pydantic import BaseModel, Field, model_validator


class SweepInfo(BaseModel):
    id: str
    captured_at: str
    device: str
    duration_s: int = 0
    country: str
    currency: str


class Room(BaseModel):
    length_m: float = 0.0
    width_m: float = 0.0
    height_m: float = 0.0
    floor_area_m2: float = 0.0
    wall_area_m2: float = 0.0
    shelved_wall_area_m2: float = 0.0
    scale_method: str = ""
    confidence: float = 0.0
    floor_area_ft2: float | None = None
    wall_area_ft2: float | None = None
    shelved_wall_area_ft2: float | None = None
    shape: str = ""
    frame_refs: list[str] = Field(default_factory=list)


class PriceSource(BaseModel):
    source: str = ""
    url: str = ""
    retrieved_at: str = ""
    currency: str = ""
    method: str = ""


class PriceConversion(BaseModel):
    original_currency: str
    original_amount: float
    rate: float
    date: str
    url: str


class BookPrice(PriceSource):
    amount: float = Field(0.0, ge=0)
    converted: bool = False
    condition_assumed: str = ""
    conversion: PriceConversion | None = None


class Book(BaseModel):
    id: str
    shelf: str
    position: int
    frame_ref: str
    status: Literal["identified", "unidentified", "needs_appraisal"]
    title: str = ""
    author: str = ""
    edition: str = ""
    isbn: str = ""
    spine_height_cm: float = 0.0
    spine_thickness_cm: float = 0.0
    id_confidence: float = 0.0
    replacement_cost: BookPrice = Field(default_factory=BookPrice)
    used_value: BookPrice = Field(default_factory=BookPrice)
    spine_box: tuple[int, int, int, int]
    catalog_url: str = ""
    visible_publisher: str = ""
    scale_method: str = ""


class ItemDimensions(BaseModel):
    w: float = 0.0
    h: float = 0.0
    d: float = 0.0


class ItemPrice(PriceSource):
    low: float = Field(0.0, ge=0)
    high: float = Field(0.0, ge=0)
    high_offer: PriceSource | None = None


class Item(BaseModel):
    id: str
    category: str
    description: str
    brand_model: str
    frame_ref: str
    dimensions_cm: ItemDimensions = Field(default_factory=ItemDimensions)
    status: Literal["priced", "range", "needs_appraisal", "unpriced"]
    replacement_cost: ItemPrice = Field(default_factory=ItemPrice)
    confidence: float = 0.0
    material: str = ""
    confirmed_print: bool = False


class Totals(BaseModel):
    book_count: int = 0
    books_identified: int = 0
    books_unidentified: int = 0
    shelf_run_m: float = 0.0
    books_replacement_cost: float = 0.0
    books_used_value: float = 0.0
    items_replacement_cost_low: float = 0.0
    items_replacement_cost_high: float = 0.0
    excluded_from_totals: int = 0


class Review(BaseModel):
    ref_id: str
    reason: str


class Packet(BaseModel):
    sweep: SweepInfo
    room: Room = Field(default_factory=Room)
    books: list[Book] = Field(default_factory=list)
    items: list[Item] = Field(default_factory=list)
    totals: Totals
    review_queue: list[Review] = Field(default_factory=list)


class SpineObservation(BaseModel):
    # Coordinates follow Gemini's y-min, x-min, y-max, x-max convention.
    box: list[int] = Field(min_length=4, max_length=4)
    orientation: Literal["vertical", "horizontal"]
    title_text: str
    author_text: str
    publisher_text: str
    appraisal_signal: bool

    @model_validator(mode="after")
    def valid_box(self) -> "SpineObservation":
        y1, x1, y2, x2 = self.box
        if not (0 <= y1 < y2 <= 1000 and 0 <= x1 < x2 <= 1000):
            raise ValueError("Invalid normalized spine box")
        return self


class RowObservation(BaseModel):
    spines: list[SpineObservation]
    shelf_edges: list[int] = Field(min_length=0, max_length=2)
    coverage: Literal["complete", "cropped", "occluded", "uncertain"]
