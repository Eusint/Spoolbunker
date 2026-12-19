"""Datamodel.

Fabrikant -> Filament (product) -> Rol (fysieke spoel) op een Locatie.
Printer -> PrinterTray (AMS-/externe slots, gekoppeld aan een Rol).
Meldingen worden per gebruiker als gelezen gemarkeerd.
Nieuwe kolommen worden bij het starten automatisch toegevoegd (zie migrations.py).
"""
from datetime import datetime, timezone

from sqlalchemy import Boolean, DateTime, Float, ForeignKey, Integer, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from .db import Base


def utcnow() -> datetime:
    return datetime.now(timezone.utc)


ROLES = ("viewer", "editor", "admin")
SPOOL_STATUSES = ("nieuw", "open", "leeg", "archief", "verkocht")
LOCATION_KINDS = ("opslag", "droogbox", "printer", "ams")


class AppSetting(Base):
    __tablename__ = "app_settings"
    key: Mapped[str] = mapped_column(String(64), primary_key=True)
    value: Mapped[str] = mapped_column(Text)  # JSON


class User(Base):
    __tablename__ = "users"
    id: Mapped[int] = mapped_column(primary_key=True)
    username: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    display_name: Mapped[str] = mapped_column(String(120), default="")
    password_hash: Mapped[str] = mapped_column(String(255))
    role: Mapped[str] = mapped_column(String(16), default="editor")
    active: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_inapp: Mapped[bool] = mapped_column(Boolean, default=True)
    notify_muted: Mapped[str] = mapped_column(Text, default="[]")  # JSON-lijst met uitgezette types
    ha_user_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)  # gekoppelde HA-gebruiker
    totp_secret: Mapped[str | None] = mapped_column(String(64), nullable=True)     # 2FA (base32)
    totp_enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    recovery_codes: Mapped[str] = mapped_column(Text, default="[]")               # sha256-hashes (JSON)
    prefs: Mapped[str] = mapped_column(Text, default="{}")                        # persoonlijke weergave (JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ApiToken(Base):
    __tablename__ = "api_tokens"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    prefix: Mapped[str] = mapped_column(String(12))
    role: Mapped[str] = mapped_column(String(16), default="editor")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Manufacturer(Base):
    __tablename__ = "manufacturers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120), unique=True, index=True)
    empty_spool_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    website: Mapped[str | None] = mapped_column(String(255), nullable=True)
    extra: Mapped[str] = mapped_column(Text, default="{}")   # Spoolman-compatibele extra velden
    created_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), default=utcnow, nullable=True)
    filaments: Mapped[list["Filament"]] = relationship(back_populates="manufacturer")


class Filament(Base):
    __tablename__ = "filaments"
    id: Mapped[int] = mapped_column(primary_key=True)
    manufacturer_id: Mapped[int] = mapped_column(ForeignKey("manufacturers.id"), index=True)
    material: Mapped[str] = mapped_column(String(40), index=True)
    name: Mapped[str] = mapped_column(String(120))
    color_hex: Mapped[str] = mapped_column(String(9), default="#888888")
    color_mode: Mapped[str] = mapped_column(String(10), default="single")   # single|dual|gradient|multi
    color_hexes: Mapped[str] = mapped_column(Text, default="[]")            # alle kleuren (JSON), bij multicolor
    image: Mapped[str | None] = mapped_column(String(80), nullable=True)    # bestandsnaam productafbeelding
    image_source: Mapped[str | None] = mapped_column(String(16), nullable=True)  # upload | url | bambu
    image_match: Mapped[str | None] = mapped_column(String(160), nullable=True)  # bv. "PLA Basic · Jade White"
    image_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    diameter: Mapped[float] = mapped_column(Float, default=1.75)
    density: Mapped[float | None] = mapped_column(Float, nullable=True)
    net_weight: Mapped[float] = mapped_column(Float, default=1000)
    spool_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    nozzle_temp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    bed_temp: Mapped[int | None] = mapped_column(Integer, nullable=True)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)        # v1, niet meer gebruikt
    price_excl: Mapped[float | None] = mapped_column(Float, nullable=True)   # standaard stuksprijs excl. BTW
    article_number: Mapped[str | None] = mapped_column(String(80), nullable=True)
    bambu_info_idx: Mapped[str | None] = mapped_column(String(32), nullable=True)  # Bambu filament-ID (bv. GFA00)
    category_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)  # subcategorie (PLA, PETG ...)
    category_manual: Mapped[bool] = mapped_column(Boolean, default=False)  # zelf gekozen, niet automatisch
    rating: Mapped[int | None] = mapped_column(Integer, nullable=True)            # 1-5 sterren
    print_speed: Mapped[str | None] = mapped_column(String(60), nullable=True)    # bv. "250 mm/s"
    print_notes: Mapped[str | None] = mapped_column(Text, nullable=True)          # ervaring / instellingen
    shop_url: Mapped[str | None] = mapped_column(String(400), nullable=True)      # productpagina (variant)
    shop_price: Mapped[float | None] = mapped_column(Float, nullable=True)        # laatst bekende webshopprijs incl. BTW
    shop_compare_price: Mapped[float | None] = mapped_column(Float, nullable=True)  # adviesprijs (bij aanbieding)
    shop_checked_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    min_stock: Mapped[int] = mapped_column(Integer, default=0)
    target_stock: Mapped[int] = mapped_column(Integer, default=0)   # streefvoorraad (0 = geen)
    default_spool_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)
    min_stock_mode: Mapped[str] = mapped_column(String(8), default="alle")  # alle | nieuw
    low_stock_alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    extra: Mapped[str] = mapped_column(Text, default="{}")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    manufacturer: Mapped[Manufacturer] = relationship(back_populates="filaments", lazy="joined")
    spools: Mapped[list["Spool"]] = relationship(back_populates="filament")


class Location(Base):
    __tablename__ = "locations"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    kind: Mapped[str] = mapped_column(String(16), default="opslag")
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), nullable=True)
    slot: Mapped[str | None] = mapped_column(String(20), nullable=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    parent_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)   # hoofdlocatie
    owner_user_id: Mapped[int | None] = mapped_column(Integer, nullable=True)           # eigenaar (hoofdlocatie)
    # droogbox: sensoren uit Home Assistant
    humidity_entity: Mapped[str | None] = mapped_column(String(120), nullable=True)
    temp_entity: Mapped[str | None] = mapped_column(String(120), nullable=True)
    humidity_max: Mapped[float | None] = mapped_column(Float, nullable=True)
    humidity: Mapped[float | None] = mapped_column(Float, nullable=True)
    temperature: Mapped[float | None] = mapped_column(Float, nullable=True)
    sensor_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    humid_alerted: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=False)


class Spool(Base):
    __tablename__ = "spools"
    id: Mapped[int] = mapped_column(primary_key=True)
    filament_id: Mapped[int] = mapped_column(ForeignKey("filaments.id"), index=True)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"), nullable=True, index=True)
    previous_location_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # vóór plaatsing in printer
    status: Mapped[str] = mapped_column(String(16), default="nieuw", index=True)
    initial_weight: Mapped[float] = mapped_column(Float)
    remaining_weight: Mapped[float] = mapped_column(Float)
    spool_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    spool_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)   # refill | herbruikbaar | vast
    lot_nr: Mapped[str | None] = mapped_column(String(80), nullable=True)
    article_number: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)  # eigen artikelcode rol
    # prijzen (per rol)
    price: Mapped[float | None] = mapped_column(Float, nullable=True)            # v1, niet meer gebruikt
    price_excl: Mapped[float | None] = mapped_column(Float, nullable=True)       # werkelijke kostprijs excl. BTW
    vat_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    list_price_excl: Mapped[float | None] = mapped_column(Float, nullable=True)
    discount_excl: Mapped[float | None] = mapped_column(Float, nullable=True)
    shipping_excl: Mapped[float | None] = mapped_column(Float, nullable=True)
    supplier: Mapped[str | None] = mapped_column(String(120), nullable=True)
    order_ref: Mapped[str | None] = mapped_column(String(80), nullable=True)
    purchased_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    external_id: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)  # Bambu RFID tray_uuid
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    almost_empty_alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    extra: Mapped[str] = mapped_column(Text, default="{}")   # bv. tag, last_dried (SpoolmanScale)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    opened_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    emptied_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    filament: Mapped[Filament] = relationship(back_populates="spools", lazy="joined")
    location: Mapped[Location | None] = relationship(lazy="joined")


class UsageEvent(Base):
    __tablename__ = "usage_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    spool_id: Mapped[int] = mapped_column(ForeignKey("spools.id", ondelete="CASCADE"), index=True)
    delta: Mapped[float] = mapped_column(Float)
    weight_after: Mapped[float] = mapped_column(Float)
    source: Mapped[str] = mapped_column(String(16), default="handmatig")
    actor: Mapped[str | None] = mapped_column(String(120), nullable=True)
    note: Mapped[str | None] = mapped_column(String(255), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class Scale(Base):
    """Weegschaal. 'esp' = eenvoudige ESP via MQTT/HTTP (meldt zich zelf aan),
    'fvscale' = FV Scale, gekoppeld met een code en een eigen token."""
    __tablename__ = "scales"
    id: Mapped[int] = mapped_column(primary_key=True)
    key: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    kind: Mapped[str] = mapped_column(String(16), default="esp")
    device_id: Mapped[str | None] = mapped_column(String(64), nullable=True, index=True)
    token_id: Mapped[int | None] = mapped_column(ForeignKey("api_tokens.id", ondelete="SET NULL"), nullable=True)
    firmware: Mapped[str | None] = mapped_column(String(40), nullable=True)
    model: Mapped[str | None] = mapped_column(String(60), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    rssi: Mapped[int | None] = mapped_column(Integer, nullable=True)
    notify_on_scale: Mapped[bool] = mapped_column(Boolean, default=True)
    paired_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    last_stable: Mapped[bool] = mapped_column(Boolean, default=False)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    active_spool_id: Mapped[int | None] = mapped_column(ForeignKey("spools.id", ondelete="SET NULL"), nullable=True)
    armed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_result: Mapped[str | None] = mapped_column(String(255), nullable=True)


class ScalePairing(Base):
    """Koppelverzoek van een weegschaal (alleen vanaf het lokale netwerk). De weegschaal
    toont een code; wie die code in de app invoert, keurt het verzoek goed."""
    __tablename__ = "scale_pairings"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String(64), index=True)
    code: Mapped[str] = mapped_column(String(12))
    name: Mapped[str] = mapped_column(String(120), default="")
    firmware: Mapped[str | None] = mapped_column(String(40), nullable=True)
    model: Mapped[str | None] = mapped_column(String(60), nullable=True)
    ip: Mapped[str | None] = mapped_column(String(45), nullable=True)
    status: Mapped[str] = mapped_column(String(12), default="pending")  # pending|approved|claimed|rejected|expired
    token_plain: Mapped[str | None] = mapped_column(String(80), nullable=True)  # alleen tot de weegschaal hem ophaalt
    scale_id: Mapped[int | None] = mapped_column(ForeignKey("scales.id", ondelete="CASCADE"), nullable=True)
    approved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))


class ScaleCommand(Base):
    """Opdracht van de app naar een weegschaal (bewaard tot de weegschaal hem bevestigt)."""
    __tablename__ = "scale_commands"
    id: Mapped[int] = mapped_column(primary_key=True)
    scale_id: Mapped[int] = mapped_column(ForeignKey("scales.id", ondelete="CASCADE"), index=True)
    type: Mapped[str] = mapped_column(String(32))
    payload: Mapped[str] = mapped_column(Text, default="{}")
    status: Mapped[str] = mapped_column(String(12), default="pending", index=True)  # pending|sent|done|failed|expired
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    sent_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    done_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    result: Mapped[str | None] = mapped_column(String(255), nullable=True)


class Monitor(Base):
    """SpoolBunker Monitor: rond schermpje (ESP32-C3) dat de status van een printer toont.
    Belt zelf naar buiten, en werkt dus ook vanuit een ander netwerk."""
    __tablename__ = "monitors"
    id: Mapped[int] = mapped_column(primary_key=True)
    device_id: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    token_id: Mapped[int | None] = mapped_column(ForeignKey("api_tokens.id", ondelete="SET NULL"), nullable=True)
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="SET NULL"), nullable=True)  # leeg = alle printers
    show_stock: Mapped[bool] = mapped_column(Boolean, default=False)   # mag de monitor de spoelvoorraad tonen?
    firmware: Mapped[str | None] = mapped_column(String(40), nullable=True)
    rssi: Mapped[int | None] = mapped_column(Integer, nullable=True)
    paired_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    paired_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    # beheer op afstand (firmware 2.1+): eigen geheime sleutel per monitor, bij het koppelen aangemaakt
    secret: Mapped[str | None] = mapped_column(String(64), nullable=True)
    license_id: Mapped[str | None] = mapped_column(String(64), nullable=True)   # licentie waarmee gekoppeld is
    remote_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True)     # staat beheer op afstand aan op de monitor zelf?
    cfg_rev: Mapped[int | None] = mapped_column(Integer, nullable=True)        # versie van de gewenste instellingen
    cfg_applied: Mapped[int | None] = mapped_column(Integer, nullable=True)    # versie die de monitor heeft overgenomen
    desired: Mapped[str | None] = mapped_column(Text, nullable=True)           # JSON: name, tz, rot, layout, cmd
    reported: Mapped[str | None] = mapped_column(Text, nullable=True)          # JSON: wat de monitor zelf meldt
    reported_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class MonitorInvite(Base):
    """Eenmalige koppelcode voor een monitor (alleen de hash wordt bewaard)."""
    __tablename__ = "monitor_invites"
    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    name: Mapped[str] = mapped_column(String(120), default="")
    printer_id: Mapped[int | None] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), nullable=True)
    show_stock: Mapped[bool] = mapped_column(Boolean, default=False)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    monitor_id: Mapped[int | None] = mapped_column(Integer, nullable=True)


class Printer(Base):
    __tablename__ = "printers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    vendor: Mapped[str] = mapped_column(String(32), default="bambulab")
    model: Mapped[str | None] = mapped_column(String(64), nullable=True)
    serial: Mapped[str | None] = mapped_column(String(64), nullable=True)
    host: Mapped[str | None] = mapped_column(String(255), nullable=True)
    access_code: Mapped[str | None] = mapped_column(String(64), nullable=True)
    ams_units: Mapped[int] = mapped_column(Integer, default=0)
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    status: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_seen_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    sort: Mapped[int] = mapped_column(Integer, default=0)
    # urentellers (zelf bijgehouden vanaf het koppelen) + beginstand van het printerscherm
    online_seconds: Mapped[float] = mapped_column(Float, default=0)
    print_seconds: Mapped[float] = mapped_column(Float, default=0)
    base_print_hours: Mapped[float] = mapped_column(Float, default=0)
    power_w: Mapped[float | None] = mapped_column(Float, nullable=True)   # gemiddeld verbruik tijdens printen (W)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # nieuwe prints automatisch bij dit project
    stats_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Project(Base):
    """Een verzameling prints, bijvoorbeeld "Cosplay helm": totale grammen, kosten en printuren."""
    __tablename__ = "projects"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    note: Mapped[str | None] = mapped_column(Text, nullable=True)
    color: Mapped[str | None] = mapped_column(String(9), nullable=True)
    status: Mapped[str] = mapped_column(String(20), default="actief")      # actief | klaar
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class PrintJob(Base):
    """Eén print, bijgehouden uit de printerstatus."""
    __tablename__ = "print_jobs"
    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), index=True)
    file: Mapped[str | None] = mapped_column(String(255), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="bezig")   # bezig | klaar | mislukt | geannuleerd
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    seconds: Mapped[float] = mapped_column(Float, default=0)          # werkelijke printtijd (zonder pauzes)
    total_layers: Mapped[int | None] = mapped_column(Integer, nullable=True)
    grams: Mapped[float | None] = mapped_column(Float, nullable=True)
    error: Mapped[str | None] = mapped_column(String(40), nullable=True)
    usage: Mapped[str | None] = mapped_column(Text, nullable=True, default="[]")  # [{spool_id, grams, cost}] per gebruikte rol
    cost_filament: Mapped[float | None] = mapped_column(Float, nullable=True)
    cost_energy: Mapped[float | None] = mapped_column(Float, nullable=True)
    project_id: Mapped[int | None] = mapped_column(Integer, nullable=True, index=True)


class PrinterTray(Base):
    """Laatst bekende inhoud van een slot. Wordt vergeleken om wissels te detecteren."""
    __tablename__ = "printer_trays"
    __table_args__ = (UniqueConstraint("printer_id", "slot"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    printer_id: Mapped[int] = mapped_column(ForeignKey("printers.id", ondelete="CASCADE"), index=True)
    slot: Mapped[str] = mapped_column(String(20))          # AMS1-2, HT1-1, EXT, EXT-L ...
    unit: Mapped[str] = mapped_column(String(20), default="")  # AMS1, HT1, EXT
    unit_type: Mapped[str] = mapped_column(String(20), default="ams")  # ams | ams_ht | ams_lite | ext
    position: Mapped[int] = mapped_column(Integer, default=0)
    empty: Mapped[bool] = mapped_column(Boolean, default=True)
    material: Mapped[str | None] = mapped_column(String(40), nullable=True)
    sub_brand: Mapped[str | None] = mapped_column(String(80), nullable=True)
    color_hex: Mapped[str | None] = mapped_column(String(9), nullable=True)
    tray_uuid: Mapped[str | None] = mapped_column(String(64), nullable=True)
    tray_info_idx: Mapped[str | None] = mapped_column(String(32), nullable=True)
    remain: Mapped[float | None] = mapped_column(Float, nullable=True)
    tray_weight: Mapped[float | None] = mapped_column(Float, nullable=True)
    humidity: Mapped[str | None] = mapped_column(String(8), nullable=True)
    spool_id: Mapped[int | None] = mapped_column(ForeignKey("spools.id", ondelete="SET NULL"), nullable=True)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Notification(Base):
    __tablename__ = "notifications"
    id: Mapped[int] = mapped_column(primary_key=True)
    type: Mapped[str] = mapped_column(String(32), index=True)
    level: Mapped[str] = mapped_column(String(8), default="info")   # info | warn
    title: Mapped[str] = mapped_column(String(200))
    message: Mapped[str] = mapped_column(Text, default="")
    data: Mapped[str] = mapped_column(Text, default="{}")
    actions: Mapped[str] = mapped_column(Text, default="[]")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)


class NotificationRead(Base):
    __tablename__ = "notification_reads"
    __table_args__ = (UniqueConstraint("notification_id", "user_id"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    notification_id: Mapped[int] = mapped_column(ForeignKey("notifications.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class ExtraField(Base):
    """Definitie van een Spoolman-'extra field' (o.a. gebruikt door SpoolmanScale)."""
    __tablename__ = "extra_fields"
    __table_args__ = (UniqueConstraint("entity_type", "key"),)
    id: Mapped[int] = mapped_column(primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(16))   # spool | filament | vendor
    key: Mapped[str] = mapped_column(String(64))
    name: Mapped[str] = mapped_column(String(120))
    field_type: Mapped[str] = mapped_column(String(16), default="text")
    default_value: Mapped[str | None] = mapped_column(Text, nullable=True)
    unit: Mapped[str | None] = mapped_column(String(16), nullable=True)
    order: Mapped[int] = mapped_column(Integer, default=0)


class Category(Base):
    """Voorraadcategorie, twee niveaus: hoofdcategorie (Filament, Platen, Nozzles ...) en subcategorie.
    kind 'filament' = rollen (subcategorieën ontstaan automatisch per materiaal), 'items' = artikelen."""
    __tablename__ = "categories"
    id: Mapped[int] = mapped_column(primary_key=True)
    parent_id: Mapped[int | None] = mapped_column(ForeignKey("categories.id", ondelete="CASCADE"), nullable=True, index=True)
    name: Mapped[str] = mapped_column(String(80))
    kind: Mapped[str] = mapped_column(String(12), default="items")       # filament | items
    icon: Mapped[str] = mapped_column(String(16), default="")
    sort: Mapped[int] = mapped_column(Integer, default=0)
    hidden: Mapped[bool] = mapped_column(Boolean, default=False)
    materials: Mapped[str] = mapped_column(Text, default="[]")           # filament-subcategorie: materialen (JSON)
    fields: Mapped[str] = mapped_column(Text, default="[]")              # extra velden voor artikelen (JSON)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Item(Base):
    """Artikel dat geen filamentrol is: printplaat, nozzle, onderdeel ..."""
    __tablename__ = "items"
    id: Mapped[int] = mapped_column(primary_key=True)
    category_id: Mapped[int] = mapped_column(ForeignKey("categories.id"), index=True)
    name: Mapped[str] = mapped_column(String(160))
    article_number: Mapped[str | None] = mapped_column(String(80), nullable=True, index=True)
    quantity: Mapped[float] = mapped_column(Float, default=0)
    unit: Mapped[str] = mapped_column(String(16), default="st")
    min_stock: Mapped[float] = mapped_column(Float, default=0)
    low_stock_alerted: Mapped[bool] = mapped_column(Boolean, default=False)
    location_id: Mapped[int | None] = mapped_column(ForeignKey("locations.id", ondelete="SET NULL"), nullable=True)
    price_excl: Mapped[float | None] = mapped_column(Float, nullable=True)
    vat_rate: Mapped[float | None] = mapped_column(Float, nullable=True)
    supplier: Mapped[str | None] = mapped_column(String(120), nullable=True)
    printers: Mapped[str] = mapped_column(Text, default="[]")       # geschikt voor (printermodellen, JSON)
    extra: Mapped[str] = mapped_column(Text, default="{}")          # waarden van de extra velden
    image: Mapped[str | None] = mapped_column(String(80), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    archived: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)

    location: Mapped["Location | None"] = relationship(lazy="joined")


class ItemEvent(Base):
    __tablename__ = "item_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    item_id: Mapped[int] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), index=True)
    delta: Mapped[float] = mapped_column(Float)
    quantity_after: Mapped[float] = mapped_column(Float)
    actor: Mapped[str | None] = mapped_column(String(120), nullable=True)
    note: Mapped[str | None] = mapped_column(String(200), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Friend(Base):
    """Gekoppelde vriend: een andere Filamentvoorraad-installatie."""
    __tablename__ = "friends"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(120))
    url: Mapped[str] = mapped_column(String(300))
    their_token: Mapped[str] = mapped_column(String(120))                 # waarmee wij hen aanroepen
    my_token_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)  # waarmee zij ons aanroepen
    scope: Mapped[str] = mapped_column(Text, default='{"all": true}')     # wat zij van ons mogen zien
    their_scope: Mapped[str] = mapped_column(Text, default="{}")          # wat wij van hen mogen zien (info)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    last_seen: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_error: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FriendInvite(Base):
    __tablename__ = "friend_invites"
    id: Mapped[int] = mapped_column(primary_key=True)
    code_hash: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    label: Mapped[str | None] = mapped_column(String(120), nullable=True)
    scope: Mapped[str] = mapped_column(Text, default='{"all": true}')
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True))
    used_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


# ====================================================================== v3.0
class AuditEvent(Base):
    """Logboek: wie heeft wat gewijzigd."""
    __tablename__ = "audit_events"
    id: Mapped[int] = mapped_column(primary_key=True)
    actor: Mapped[str | None] = mapped_column(String(120), nullable=True)
    action: Mapped[str] = mapped_column(String(32))            # aangemaakt | gewijzigd | verwijderd | teruggezet ...
    kind: Mapped[str] = mapped_column(String(32), index=True)  # spool | filament | item | location | ...
    ref_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    label: Mapped[str | None] = mapped_column(String(200), nullable=True)
    detail: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class TrashItem(Base):
    """Prullenbak: verwijderde records (30 dagen terug te zetten)."""
    __tablename__ = "trash"
    id: Mapped[int] = mapped_column(primary_key=True)
    kind: Mapped[str] = mapped_column(String(32))
    ref_id: Mapped[int] = mapped_column(Integer)
    label: Mapped[str] = mapped_column(String(200))
    data: Mapped[str] = mapped_column(Text)                    # JSON: rijen per tabel
    deleted_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    deleted_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow, index=True)


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    endpoint: Mapped[str] = mapped_column(String(600), unique=True)
    p256dh: Mapped[str] = mapped_column(String(200))
    auth: Mapped[str] = mapped_column(String(100))
    device: Mapped[str | None] = mapped_column(String(160), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    last_ok: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Barcode(Base):
    """Geleerde barcodes (EAN op de doos) -> filament of artikel."""
    __tablename__ = "barcodes"
    id: Mapped[int] = mapped_column(primary_key=True)
    code: Mapped[str] = mapped_column(String(80), unique=True, index=True)
    filament_id: Mapped[int | None] = mapped_column(ForeignKey("filaments.id", ondelete="CASCADE"), nullable=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), nullable=True)
    spool_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)   # refill en met spoel hebben eigen barcodes
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class ShoppingItem(Base):
    """Handmatige regel op de bestellijst (automatische regels komen uit de minimumvoorraad)."""
    __tablename__ = "shopping_items"
    id: Mapped[int] = mapped_column(primary_key=True)
    label: Mapped[str] = mapped_column(String(200))
    quantity: Mapped[float] = mapped_column(Float, default=1)
    filament_id: Mapped[int | None] = mapped_column(ForeignKey("filaments.id", ondelete="CASCADE"), nullable=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id", ondelete="CASCADE"), nullable=True)
    url: Mapped[str | None] = mapped_column(String(400), nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class PricePoint(Base):
    __tablename__ = "price_history"
    id: Mapped[int] = mapped_column(primary_key=True)
    filament_id: Mapped[int] = mapped_column(ForeignKey("filaments.id", ondelete="CASCADE"), index=True)
    price: Mapped[float] = mapped_column(Float)
    compare_price: Mapped[float | None] = mapped_column(Float, nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Order(Base):
    """Bestelling: geüpload of handmatig, 'onderweg' tot alles gescand/ontvangen is."""
    __tablename__ = "orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    shop: Mapped[str | None] = mapped_column(String(120), nullable=True)
    reference: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="onderweg")   # concept | onderweg | ontvangen
    ordered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    shipping_incl: Mapped[float | None] = mapped_column(Float, nullable=True)
    discount_incl: Mapped[float | None] = mapped_column(Float, nullable=True)
    total_incl: Mapped[float | None] = mapped_column(Float, nullable=True)
    location_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    source_name: Mapped[str | None] = mapped_column(String(200), nullable=True)
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    received_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class OrderLine(Base):
    __tablename__ = "order_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    order_id: Mapped[int] = mapped_column(ForeignKey("orders.id", ondelete="CASCADE"), index=True)
    description: Mapped[str] = mapped_column(String(300))
    filament_id: Mapped[int | None] = mapped_column(ForeignKey("filaments.id", ondelete="SET NULL"), nullable=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id", ondelete="SET NULL"), nullable=True)
    quantity: Mapped[float] = mapped_column(Float, default=1)
    received: Mapped[float] = mapped_column(Float, default=0)
    unit_price_incl: Mapped[float | None] = mapped_column(Float, nullable=True)
    code: Mapped[str | None] = mapped_column(String(80), nullable=True)      # kleurcode / sku uit de bestelling
    spool_kind: Mapped[str | None] = mapped_column(String(12), nullable=True)
    spool_ids: Mapped[str] = mapped_column(Text, default="[]")              # aangemaakte rollen


class LabelPrinter(Base):
    __tablename__ = "label_printers"
    id: Mapped[int] = mapped_column(primary_key=True)
    name: Mapped[str] = mapped_column(String(80))
    driver: Mapped[str] = mapped_column(String(16), default="zpl")   # brother_ql | zpl | tspl | browser
    host: Mapped[str | None] = mapped_column(String(120), nullable=True)
    port: Mapped[int] = mapped_column(Integer, default=9100)
    model: Mapped[str | None] = mapped_column(String(40), nullable=True)
    width_mm: Mapped[float] = mapped_column(Float, default=62)
    height_mm: Mapped[float] = mapped_column(Float, default=29)
    dpi: Mapped[int] = mapped_column(Integer, default=300)
    is_default: Mapped[bool] = mapped_column(Boolean, default=False)
    auto_print: Mapped[bool] = mapped_column(Boolean, default=False)  # automatisch bij ontvangen/inscannen
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class StockCount(Base):
    """Inventarisatie / telronde."""
    __tablename__ = "stock_counts"
    id: Mapped[int] = mapped_column(primary_key=True)
    location_id: Mapped[int | None] = mapped_column(Integer, nullable=True)   # leeg = alles
    status: Mapped[str] = mapped_column(String(16), default="bezig")         # bezig | afgerond
    expected: Mapped[str] = mapped_column(Text, default="[]")               # rol-id's die er horen te zijn
    found: Mapped[str] = mapped_column(Text, default="{}")                  # rol-id -> {weight, location_id, at}
    result: Mapped[str] = mapped_column(Text, default="{}")
    started_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    finished_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Reservation(Base):
    __tablename__ = "reservations"
    id: Mapped[int] = mapped_column(primary_key=True)
    spool_id: Mapped[int] = mapped_column(ForeignKey("spools.id", ondelete="CASCADE"), index=True)
    project: Mapped[str] = mapped_column(String(160))
    grams: Mapped[float | None] = mapped_column(Float, nullable=True)
    reserved_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    until: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class Loan(Base):
    """Uitlenen (out) of lenen (in)."""
    __tablename__ = "loans"
    id: Mapped[int] = mapped_column(primary_key=True)
    direction: Mapped[str] = mapped_column(String(4), default="out")      # out | in
    spool_id: Mapped[int | None] = mapped_column(ForeignKey("spools.id", ondelete="SET NULL"), nullable=True)
    item_id: Mapped[int | None] = mapped_column(ForeignKey("items.id", ondelete="SET NULL"), nullable=True)
    label: Mapped[str] = mapped_column(String(200))
    person: Mapped[str] = mapped_column(String(120))
    friend_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    remote_uid: Mapped[str | None] = mapped_column(String(32), nullable=True, index=True)   # gedeeld met de vriend
    color_hex: Mapped[str | None] = mapped_column(String(9), nullable=True)                 # voor geleend van een vriend
    synced: Mapped[bool] = mapped_column(Boolean, default=True)
    quantity: Mapped[float] = mapped_column(Float, default=1)
    due_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    reminded: Mapped[bool] = mapped_column(Boolean, default=False)
    returned_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    note: Mapped[str | None] = mapped_column(String(300), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GroupOrder(Base):
    __tablename__ = "group_orders"
    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(String(32), unique=True, index=True)
    title: Mapped[str] = mapped_column(String(160))
    shop: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open")     # open | besteld | ontvangen | afgerond
    deadline: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    shipping_incl: Mapped[float] = mapped_column(Float, default=0)
    discount_incl: Mapped[float] = mapped_column(Float, default=0)
    shared: Mapped[bool] = mapped_column(Boolean, default=True)         # zichtbaar voor vrienden
    notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class GroupOrderLine(Base):
    __tablename__ = "group_order_lines"
    id: Mapped[int] = mapped_column(primary_key=True)
    group_id: Mapped[int] = mapped_column(ForeignKey("group_orders.id", ondelete="CASCADE"), index=True)
    person: Mapped[str] = mapped_column(String(120))
    friend_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    description: Mapped[str] = mapped_column(String(300))
    quantity: Mapped[float] = mapped_column(Float, default=1)
    unit_price_incl: Mapped[float] = mapped_column(Float, default=0)
    url: Mapped[str | None] = mapped_column(String(400), nullable=True)
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)


class FriendRequest(Base):
    """Verzoek om een rol (spoedverzoek) tussen vrienden; aan beide kanten bewaard met hetzelfde uid."""
    __tablename__ = "friend_requests"
    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(String(32), index=True)
    friend_id: Mapped[int] = mapped_column(Integer, index=True)
    direction: Mapped[str] = mapped_column(String(4), default="in")       # in = aan mij gevraagd, out = ik vroeg
    filament_id: Mapped[int | None] = mapped_column(Integer, nullable=True)  # filament van de eigenaar
    label: Mapped[str] = mapped_column(String(200), default="")
    color_hex: Mapped[str | None] = mapped_column(String(9), nullable=True)
    quantity: Mapped[float] = mapped_column(Float, default=1)
    message: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    contact: Mapped[str | None] = mapped_column(String(200), nullable=True)
    from_user: Mapped[str | None] = mapped_column(String(120), nullable=True)
    status: Mapped[str] = mapped_column(String(16), default="open")       # open | uitgeleend | verkocht | afgewezen
    answer: Mapped[str | None] = mapped_column(String(1000), nullable=True)
    decided_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
    decided_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)


class Sale(Base):
    """Rol verkocht aan (out) of gekocht van (in) een vriend. Blijft open tot de betaling is voldaan."""
    __tablename__ = "sales"
    id: Mapped[int] = mapped_column(primary_key=True)
    uid: Mapped[str] = mapped_column(String(32), index=True)
    friend_id: Mapped[int | None] = mapped_column(Integer, nullable=True)
    person: Mapped[str] = mapped_column(String(120), default="")
    direction: Mapped[str] = mapped_column(String(4), default="out")
    spool_id: Mapped[int | None] = mapped_column(ForeignKey("spools.id", ondelete="SET NULL"), nullable=True)
    label: Mapped[str] = mapped_column(String(200), default="")
    color_hex: Mapped[str | None] = mapped_column(String(9), nullable=True)
    price_incl: Mapped[float | None] = mapped_column(Float, nullable=True)
    paid: Mapped[bool] = mapped_column(Boolean, default=False)
    paid_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    request_uid: Mapped[str | None] = mapped_column(String(32), nullable=True)
    created_by: Mapped[str | None] = mapped_column(String(120), nullable=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), default=utcnow)
