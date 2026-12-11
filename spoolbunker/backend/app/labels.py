"""Labels maken en printen op netwerk-labelprinters.

Ondersteund (allemaal via het netwerk, poort 9100 'raw'):
  - zpl        Zebra en andere ZPL-printers (ook veel Honeywell/Intermec/TSC in ZPL-modus)
  - tspl       TSC, Xprinter, Munbyn, iDPRT en andere TSPL-printers
  - brother_ql Brother QL-serie met netwerk (QL-720NW, QL-810W/820NWB, QL-1110NWB), raster-protocol
  - browser    geen directe verbinding: het label opent in het printvenster van je telefoon/computer
                 (AirPrint/Bonjour-printers, Dymo, en alles wat je toestel kan printen)

Het label is een zwart-wit afbeelding op het ingestelde formaat (mm + dpi): merk/materiaal, kleur,
datum, rolnummer en een QR-code die de rol in de app opent.
"""
import io
import socket
import struct
from datetime import datetime

from PIL import Image, ImageDraw, ImageFont

from . import appsettings
from .models import Filament, Item, LabelPrinter, Location, Spool

DRIVERS = {"zpl": "Zebra / ZPL", "tspl": "TSC / TSPL (Xprinter, Munbyn ...)",
           "brother_ql": "Brother QL (netwerk)", "browser": "Printvenster (elke printer)"}
# Brother QL: printbare breedte (dots, 300 dpi) en rechtermarge per tapebreedte in mm
QL_TAPES = {12: (106, 29), 29: (306, 6), 38: (413, 12), 50: (554, 12), 54: (590, 0), 62: (696, 12), 102: (1164, 12)}
QL_WIDE_MODELS = ("QL-1050", "QL-1060", "QL-1100", "QL-1110", "QL-1115")


class LabelError(Exception):
    pass


# ---------------------------------------------------------------- tekenen
def _font(size: int, bold: bool = False):
    for name in (("DejaVuSans-Bold.ttf" if bold else "DejaVuSans.ttf"), ("Arial Bold.ttf" if bold else "Arial.ttf")):
        try:
            return ImageFont.truetype(name, size)
        except OSError:
            continue
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def _fit(draw, text: str, max_w: int, size: int, bold=False, min_size=10):
    while size > min_size:
        f = _font(size, bold)
        if draw.textlength(text, font=f) <= max_w:
            return f
        size -= 1
    f = _font(min_size, bold)
    while text and draw.textlength(text + "…", font=f) > max_w:
        text = text[:-1]
    return f


def _qr(data: str, size: int) -> Image.Image | None:
    try:
        import segno
    except ImportError:
        return None
    q = segno.make(data, error="m")
    buf = io.BytesIO()
    q.save(buf, kind="png", scale=1, border=1)
    img = Image.open(io.BytesIO(buf.getvalue())).convert("L")
    return img.resize((size, size), Image.NEAREST)


def link_for(kind: str, obj_id: int) -> str:
    base = (appsettings.get("public_url") or "").rstrip("/")
    path = f"#/voorraad?spool={obj_id}" if kind == "spool" else f"#/voorraad?item={obj_id}"
    return f"{base}/{path}" if base else f"SC{obj_id}" if kind == "spool" else f"IT{obj_id}"


def content_for(db, kind: str, obj_id: int, date_text: str | None = None) -> dict:
    if kind == "spool":
        s = db.get(Spool, obj_id)
        if not s:
            raise LabelError(f"Rol #{obj_id} niet gevonden")
        f: Filament = s.filament
        loc = s.location.name if s.location else ""
        when = (s.purchased_at or s.created_at)
        return {"title": f"{f.manufacturer.name} {f.material}", "big": f.name,
                "small": " · ".join(x for x in [{"refill": "Refill", "herbruikbaar": "Herbr. spoel", "vast": "Vaste spoel"}.get(s.spool_kind or "", ""),
                                                 f.article_number or "", loc] if x),
                "id": f"#{s.id}", "date": date_text or (when.strftime("%d-%m-%Y") if when else ""),
                "qr": link_for("spool", s.id), "color": f.color_hex}
    if kind == "item":
        it = db.get(Item, obj_id)
        if not it:
            raise LabelError(f"Artikel #{obj_id} niet gevonden")
        return {"title": "", "big": it.name, "small": it.article_number or "", "id": f"A{it.id}",
                "date": date_text or datetime.now().strftime("%d-%m-%Y"), "qr": link_for("item", it.id), "color": None}
    if kind == "location":
        loc = db.get(Location, obj_id)
        if not loc:
            raise LabelError("Locatie niet gevonden")
        parent = db.get(Location, loc.parent_id) if loc.parent_id else None
        base = (appsettings.get("public_url") or "").rstrip("/")
        return {"title": parent.name if parent else "Locatie", "big": loc.name, "small": "", "id": f"L{loc.id}",
                "date": "", "qr": f"{base}/#/voorraad?loc={loc.id}" if base else f"LOC{loc.id}", "color": None}
    raise LabelError("Onbekend soort label")


def render(c: dict, width_mm: float, height_mm: float, dpi: int) -> Image.Image:
    w = max(80, int(round(width_mm / 25.4 * dpi)))
    h = max(60, int(round(height_mm / 25.4 * dpi)))
    img = Image.new("L", (w, h), 255)
    d = ImageDraw.Draw(img)
    pad = max(4, int(h * 0.06))
    qr_size = h - 2 * pad if w > h * 1.6 else 0
    text_x = pad
    text_w = w - 2 * pad - (qr_size + pad if qr_size else 0)
    if qr_size:
        q = _qr(c["qr"], qr_size)
        if q:
            img.paste(q, (w - pad - qr_size, pad))
        else:
            text_w = w - 2 * pad
    y = pad
    rows = [(c.get("title"), 0.17, False), (c.get("big"), 0.27, True), (c.get("small"), 0.14, False)]
    for text, frac, bold in rows:
        if not text:
            continue
        f = _fit(d, text, text_w, int(h * frac), bold)
        d.text((text_x, y), text, fill=0, font=f)
        y += int(h * frac * 1.18)
    foot = "   ".join(x for x in [c.get("id"), c.get("date")] if x)
    if foot:
        f = _fit(d, foot, text_w, int(h * 0.16), True)
        d.text((text_x, h - pad - int(h * 0.17)), foot, fill=0, font=f)
    return img.point(lambda v: 0 if v < 160 else 255, "1")


# ---------------------------------------------------------------- printertalen
def _bits(img: Image.Image, invert: bool = False) -> tuple[int, int, bytes]:
    """1 bit per pixel, MSB eerst, rij voor rij. Standaard 1 = zwart."""
    img = img.convert("1")
    w, h = img.size
    bpr = (w + 7) // 8
    px = img.load()
    out = bytearray()
    for y in range(h):
        row = bytearray(bpr)
        for x in range(w):
            black = px[x, y] == 0
            if black != invert:
                row[x >> 3] |= 0x80 >> (x & 7)
        out += row
    return bpr, h, bytes(out)


def to_zpl(img: Image.Image, copies: int = 1) -> bytes:
    bpr, h, data = _bits(img)
    total = bpr * h
    return (f"^XA^PW{img.size[0]}^LL{h}^LH0,0^FO0,0^GFA,{total},{total},{bpr},{data.hex().upper()}^FS"
            f"^PQ{max(1, copies)}^XZ").encode()


def to_tspl(img: Image.Image, width_mm: float, height_mm: float, copies: int = 1) -> bytes:
    bpr, h, data = _bits(img, invert=True)    # TSPL: 0 = zwart
    head = (f"SIZE {width_mm:g} mm,{height_mm:g} mm\r\nGAP 2 mm,0 mm\r\nDIRECTION 1\r\nCLS\r\n"
            f"BITMAP 0,0,{bpr},{h},0,").encode()
    return head + data + f"\r\nPRINT 1,{max(1, copies)}\r\n".encode()


def to_brother_ql(img: Image.Image, width_mm: float, height_mm: float, model: str | None, copies: int = 1) -> bytes:
    tape = min(QL_TAPES, key=lambda t: abs(t - width_mm))
    dots, right = QL_TAPES[tape]
    line_bytes = 162 if (model or "").upper().startswith(QL_WIDE_MODELS) else 90
    # het label ligt 'staand' in de printer: breedte = tape, lengte = labellengte
    lab = img.convert("1")
    if lab.size[0] != dots:
        ratio = dots / lab.size[0]
        lab = lab.resize((dots, max(1, int(lab.size[1] * ratio))), Image.NEAREST)
    canvas = Image.new("1", (line_bytes * 8, lab.size[1]), 1)
    canvas.paste(lab, (line_bytes * 8 - dots - right, 0))
    canvas = canvas.transpose(Image.FLIP_LEFT_RIGHT)   # Brother print van rechts naar links
    bpr, rows, data = _bits(canvas)
    out = bytearray(b"\x00" * 200 + b"\x1b\x40")                   # wissen + initialiseren
    for n in range(max(1, copies)):
        out += b"\x1b\x69\x61\x01"                                    # rastermodus
        out += b"\x1b\x69\x7a" + bytes([0x86, 0x0A, tape, 0]) + struct.pack("<I", rows) + bytes([0 if n == 0 else 1, 0])
        out += b"\x1b\x69\x4d\x40"                                    # automatisch snijden
        out += b"\x1b\x69\x41\x01"                                    # na elk label
        out += b"\x1b\x69\x4b\x08"                                    # snijden aan het eind
        out += b"\x1b\x69\x64" + struct.pack("<H", 35)                # marge
        out += b"\x4d\x00"                                            # geen compressie
        for r in range(rows):
            out += b"\x67\x00" + bytes([bpr]) + data[r * bpr:(r + 1) * bpr]
        out += b"\x1a" if n == copies - 1 else b"\x0c"
    return bytes(out)


def send_raw(host: str, port: int, payload: bytes, timeout: float = 8) -> None:
    try:
        with socket.create_connection((host, int(port or 9100)), timeout=timeout) as s:
            s.sendall(payload)
    except OSError as e:
        raise LabelError(f"Printer {host}:{port} niet bereikbaar: {e}") from e


def png(img: Image.Image) -> bytes:
    buf = io.BytesIO()
    img.convert("L").save(buf, format="PNG")
    return buf.getvalue()


def print_labels(db, printer: LabelPrinter, contents: list[dict], copies: int = 1) -> dict:
    imgs = [render(c, printer.width_mm, printer.height_mm, printer.dpi) for c in contents]
    if printer.driver == "browser":
        return {"browser": True, "count": len(imgs)}
    if not printer.host:
        raise LabelError("Vul het IP-adres van de printer in")
    for img in imgs:
        if printer.driver == "zpl":
            data = to_zpl(img, copies)
        elif printer.driver == "tspl":
            data = to_tspl(img, printer.width_mm, printer.height_mm, copies)
        elif printer.driver == "brother_ql":
            data = to_brother_ql(img, printer.width_mm, printer.height_mm, printer.model, copies)
        else:
            raise LabelError(f"Onbekend printertype {printer.driver}")
        send_raw(printer.host, printer.port, data)
    return {"printed": len(imgs) * max(1, copies)}


def printer_out(p: LabelPrinter) -> dict:
    return {"id": p.id, "name": p.name, "driver": p.driver, "driver_label": DRIVERS.get(p.driver, p.driver),
            "host": p.host, "port": p.port, "model": p.model, "width_mm": p.width_mm, "height_mm": p.height_mm,
            "dpi": p.dpi, "is_default": p.is_default, "auto_print": p.auto_print}


def default_printer(db) -> LabelPrinter | None:
    from sqlalchemy import select
    return db.scalar(select(LabelPrinter).where(LabelPrinter.is_default.is_(True))) or db.scalar(select(LabelPrinter))


def auto_print_spools(db, spool_ids: list[int]) -> int:
    """Na inscannen/ontvangen: labels automatisch printen als dat aan staat (netwerkprinter)."""
    p = default_printer(db)
    if not p or not p.auto_print or p.driver == "browser" or not spool_ids:
        return 0
    try:
        print_labels(db, p, [content_for(db, "spool", sid) for sid in spool_ids])
        return len(spool_ids)
    except LabelError:
        return 0
