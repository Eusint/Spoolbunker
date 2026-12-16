"""Invoer-validatie (pydantic). Uitvoer wordt opgebouwd in services.*_out."""
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field

Role = Literal["viewer", "editor", "admin"]
SpoolStatus = Literal["nieuw", "open", "leeg", "archief"]
LocationKind = Literal["opslag", "droogbox", "printer", "ams"]


class LoginIn(BaseModel):
    username: str
    password: str


class PasswordChangeIn(BaseModel):
    current_password: str = ""
    new_password: str = Field(min_length=8)


class UserIn(BaseModel):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = ""
    password: str | None = Field(default=None, min_length=8)
    role: Role = "editor"
    active: bool = True


class PrefsIn(BaseModel):
    notify_inapp: bool = True
    notify_muted: list[str] = []


class TokenIn(BaseModel):
    name: str
    role: Role = "editor"


class ManufacturerIn(BaseModel):
    name: str
    empty_spool_weight: float | None = None
    website: str | None = None


class FilamentIn(BaseModel):
    manufacturer_id: int | None = None
    manufacturer: str | None = None
    material: str
    name: str
    color_hex: str = "#888888"
    color_mode: Literal["single", "dual", "gradient", "multi"] = "single"
    color_hexes: list[str] = []
    diameter: float = 1.75
    density: float | None = None
    net_weight: float = 1000
    spool_weight: float | None = None
    nozzle_temp: int | None = None
    bed_temp: int | None = None
    price_excl: float | None = None
    article_number: str | None = None
    bambu_info_idx: str | None = None
    category_id: int | None = None          # leeg = automatisch op materiaal
    rating: int | None = None               # 1-5
    print_speed: str | None = None
    print_notes: str | None = None
    shop_url: str | None = None
    min_stock: int = 0
    target_stock: int | None = None
    min_stock_mode: Literal["alle", "nieuw"] = "alle"
    notes: str | None = None
    archived: bool = False


class LocationIn(BaseModel):
    name: str
    kind: LocationKind = "opslag"
    printer_id: int | None = None
    slot: str | None = None
    sort: int = 0
    parent_id: int | None = None
    owner_user_id: int | None = None


class QuickAddIn(BaseModel):
    """Rol(len) toevoegen in één stap, inclusief prijsberekening."""
    filament_id: int | None = None
    manufacturer: str | None = None
    material: str | None = None
    color_name: str | None = None
    color_hex: str | None = None
    color_mode: Literal["single", "dual", "gradient", "multi"] | None = None
    color_hexes: list[str] | None = None
    diameter: float | None = 1.75
    net_weight: float | None = None
    spool_weight: float | None = None
    empty_spool_weight: float | None = None
    spool_tare_override: float | None = None
    spool_kind: Literal["refill", "herbruikbaar", "vast"] | None = None
    nozzle_temp: int | None = None
    bed_temp: int | None = None
    article_number: str | None = None
    min_stock: int | None = None
    min_stock_mode: Literal["alle", "nieuw"] | None = None
    location_id: int | None = None
    quantity: int = 1
    lot_nr: str | None = None
    spool_article_number: str | None = None   # artikelcode per rol (afwijkend van het filament)
    remaining_weight: float | None = None
    gross_weight: float | None = None
    notes: str | None = None
    # prijzen
    price: float | None = None               # stuksprijs
    prices_include_vat: bool | None = None   # gelden de bedragen incl. BTW?
    vat_rate: float | None = None
    shipping_total: float | None = None      # verzendkosten hele bestelling
    discount_pct: float | None = None
    discount_total: float | None = None      # vaste korting hele bestelling
    supplier: str | None = None
    order_ref: str | None = None
    purchased_at: datetime | None = None


class PriceCalcIn(BaseModel):
    price: float | None = None
    prices_include_vat: bool = True
    vat_rate: float | None = None
    quantity: int = 1
    shipping_total: float | None = None
    discount_pct: float | None = None
    discount_total: float | None = None
    net_weight: float | None = 1000


class SpoolUpdateIn(BaseModel):
    filament_id: int | None = None
    location_id: int | None = None
    status: SpoolStatus | None = None
    initial_weight: float | None = None
    spool_weight: float | None = None
    spool_kind: Literal["refill", "herbruikbaar", "vast"] | None = None
    lot_nr: str | None = None
    article_number: str | None = None
    price_excl: float | None = None
    vat_rate: float | None = None
    supplier: str | None = None
    order_ref: str | None = None
    external_id: str | None = None
    notes: str | None = None


class UseIn(BaseModel):
    grams: float = Field(gt=0)
    note: str | None = None


class WeighIn(BaseModel):
    gross_weight: float | None = None
    remaining_weight: float | None = None
    scale: str | None = None
    note: str | None = None


class MoveIn(BaseModel):
    location_id: int | None = None


class ScaleReadingIn(BaseModel):
    weight: float
    stable: bool | None = None


class ScaleArmIn(BaseModel):
    spool_id: int | None = None


class ScaleUpdateIn(BaseModel):
    name: str


class PrinterIn(BaseModel):
    name: str
    vendor: str = "bambulab"
    model: str | None = None
    serial: str | None = None
    host: str | None = None
    access_code: str | None = None
    enabled: bool = True
    sort: int = 0
    power_w: float | None = None


class PrinterTestIn(BaseModel):
    host: str
    serial: str
    access_code: str | None = None
    printer_id: int | None = None   # bestaande printer: opgeslagen access code gebruiken


class TrayLinkIn(BaseModel):
    spool_id: int | None = None
