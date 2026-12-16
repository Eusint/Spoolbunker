"""Bestellingen: uploaden (e-mail/PDF/HTML/tekst), uitlezen, controleren, ontvangen met scannen.

Het uitlezen werkt met herkenning in plaats van een vast formaat per winkel:
  1. kleurcodes zoals 'Jade White (10100)' (Bambu Lab) koppelen direct aan het juiste filament;
  2. regels met een materiaal (PLA Basic, PETG HF, ...) en een kleur;
  3. per regel aantal en prijs uit de omliggende tekst.
De gebruiker controleert de regels altijd voordat de bestelling wordt aangemaakt.
"""
import email
import email.policy
import html
import io
import json
import re
from datetime import datetime
from html.parser import HTMLParser

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from . import appsettings, audit, events, notify, services
from .models import Barcode, Filament, Item, Manufacturer, Order, OrderLine, Spool, utcnow

MATERIALS = sorted([
    "PLA Basic Gradient", "PLA Basic", "PLA Matte", "PLA Silk+", "PLA Silk Multi-Color", "PLA Silk", "PLA Metal",
    "PLA Marble", "PLA Sparkle", "PLA Galaxy", "PLA Glow", "PLA Translucent", "PLA Tough+", "PLA Tough",
    "PLA Aero", "PLA Wood", "PLA-CF", "PLA Lite", "PETG HF", "PETG Translucent", "PETG-CF", "PETG Basic",
    "PETG", "ABS-GF", "ABS", "ASA Aero", "ASA-CF", "ASA", "TPU 95A HF", "TPU for AMS", "TPU 85A", "TPU 90A",
    "TPU 64D", "TPU", "PA6-GF", "PA6-CF", "PAHT-CF", "PA-CF", "PC FR", "PC", "PVA", "Support for PLA/PETG",
    "Support for PLA", "Support for ABS", "Support for PA/PET", "PET-CF", "PPA-CF", "PPS-CF", "HIPS", "PLA",
], key=len, reverse=True)
MAT_RE = re.compile("|".join(re.escape(m) for m in MATERIALS), re.I)
CODE_RE = re.compile(r"\((\d{5})\)")
QTY_RES = [re.compile(r"(?:×|\bx|\bqty:?|\baantal:?|\bquantity:?|\banzahl:?|\bstuks?:?)\s*(\d{1,3})\b", re.I),
           re.compile(r"\b(\d{1,3})\s*(?:×|x\b|stuks?\b|pcs\b|st\.)", re.I)]
EUR_RE = re.compile(r"(?:€|eur)\s*(\d{1,4}(?:[.,]\d{3})*[.,]\d{2})|(\d{1,4}(?:[.,]\d{3})*[.,]\d{2})\s*(?:€|eur)", re.I)
REF_RE = re.compile(r"(?:order(?:nummer| number| no\.?| #)?|bestel(?:ling|nummer)(?:snummer)?|ordernr\.?)\s*[:#]?\s*#?\s*([A-Z0-9][A-Z0-9-]{4,24})", re.I)
SHIP_RE = re.compile(r"(?:verzend\w*|shipping|bezorg\w*|versand\w*)[^\n€]{0,40}?(?:€|eur)\s*(\d{1,4}[.,]\d{2})", re.I)
DISC_RE = re.compile(r"(?:korting|discount|rabatt|coupon)[^\n€]{0,40}?-?\s*(?:€|eur)\s*-?(\d{1,4}[.,]\d{2})", re.I)
TOTAL_RE = re.compile(r"(?:totaal|total|gesamt)[^\n€]{0,30}?(?:€|eur)\s*(\d{1,5}(?:[.,]\d{3})*[.,]\d{2})", re.I)


class OrderError(Exception):
    pass


# ---------------------------------------------------------------- tekst uit het bestand halen
class _Strip(HTMLParser):
    BLOCK = {"p", "div", "tr", "br", "li", "h1", "h2", "h3", "h4", "table", "td", "th", "section"}

    def __init__(self):
        super().__init__()
        self.out = []

    def handle_starttag(self, tag, attrs):
        if tag in self.BLOCK:
            self.out.append("\n" if tag != "td" and tag != "th" else "  ")

    def handle_data(self, data):
        self.out.append(data)


def html_to_text(s: str) -> str:
    p = _Strip()
    try:
        p.feed(s)
    except Exception:  # noqa: BLE001
        return re.sub(r"<[^>]+>", " ", s)
    return html.unescape("".join(p.out))


def pdf_text(data: bytes) -> str:
    try:
        from pypdf import PdfReader
    except ImportError as e:
        raise OrderError("PDF lezen is niet beschikbaar (pakket pypdf ontbreekt)") from e
    reader = PdfReader(io.BytesIO(data))
    return "\n".join((pg.extract_text() or "") for pg in reader.pages[:20])


def extract_text(filename: str, data: bytes) -> tuple[str, dict]:
    name = (filename or "").lower()
    meta: dict = {}
    if name.endswith(".pdf") or data[:4] == b"%PDF":
        return pdf_text(data), meta
    if name.endswith((".eml", ".msg")) or re.match(rb"^(Received|Return-Path|From|Delivered-To|MIME-Version|Date|Subject):", data[:200], re.I | re.M):
        msg = email.message_from_bytes(data, policy=email.policy.default)
        meta["subject"] = str(msg.get("subject") or "")
        meta["from"] = str(msg.get("from") or "")
        try:
            meta["date"] = email.utils.parsedate_to_datetime(msg.get("date")).isoformat() if msg.get("date") else None
        except Exception:  # noqa: BLE001
            pass
        parts_plain, parts_html, pdfs = [], [], []
        for part in msg.walk():
            ctype = part.get_content_type()
            if part.get_content_maintype() == "multipart":
                continue
            payload = part.get_payload(decode=True) or b""
            if ctype == "application/pdf" or (part.get_filename() or "").lower().endswith(".pdf"):
                pdfs.append(payload)
            elif ctype == "text/plain":
                parts_plain.append(payload.decode(part.get_content_charset() or "utf-8", "replace"))
            elif ctype == "text/html":
                parts_html.append(html_to_text(payload.decode(part.get_content_charset() or "utf-8", "replace")))
        text = "\n".join(parts_html or parts_plain)
        for p in pdfs:
            try:
                text += "\n" + pdf_text(p)
            except OrderError:
                pass
        return f"{meta.get('subject', '')}\n{text}", meta
    raw = data.decode("utf-8", "replace")
    if "<html" in raw[:2000].lower() or "<table" in raw.lower() or name.endswith((".htm", ".html")):
        return html_to_text(raw), meta
    if name.endswith((".png", ".jpg", ".jpeg", ".heic", ".webp")):
        raise OrderError("Een foto of schermafbeelding kan niet gelezen worden. Upload de bevestigingsmail (.eml), "
                         "de PDF-factuur, of plak de tekst van de mail")
    return raw, meta


# ---------------------------------------------------------------- regels herkennen
def _money(s: str) -> float:
    s = s.strip()
    if re.search(r"[.,]\d{2}$", s):
        whole, cents = s[:-3], s[-2:]
        return float(re.sub(r"[.,]", "", whole) + "." + cents)
    return float(s.replace(",", "."))


def _clean_lines(text: str) -> list[str]:
    out = []
    for ln in text.replace("\r", "\n").split("\n"):
        ln = re.sub(r"[ \t\u00a0]+", " ", ln).strip(" |-–")
        if ln:
            out.append(ln)
    return out


def _color_from(line: str, material: str | None) -> str | None:
    m = CODE_RE.search(line)
    s = line[:m.start()] if m else line
    if material:
        s = re.sub(re.escape(material), " ", s, flags=re.I)
    s = re.sub(r"\b(bambu lab|bambu|filament|with spool|met spoel|refill|navulling|1\s?kg|0[.,]5\s?kg|1[.,]75\s?mm|"
               r"spool|spoel|kleur|color|colour)\b", " ", s, flags=re.I)
    s = re.sub(r"[€\d.,×x:/()\-]+\s*$", " ", s)
    s = re.sub(r"\s{2,}", " ", s).strip(" -/:,")
    return s[:60] or None


def parse_text(text: str, meta: dict | None = None) -> dict:
    meta = meta or {}
    lines = _clean_lines(text)
    shop = "Bambu Lab" if re.search(r"bambu\s?lab|bambulab", text, re.I) else None
    if not shop and meta.get("from"):
        m = re.search(r"@([\w.-]+)", meta["from"])
        shop = m.group(1).split(".")[-2].capitalize() if m and "." in m.group(1) else None
    anchors = [i for i, ln in enumerate(lines) if CODE_RE.search(ln) or MAT_RE.search(ln)]
    # regels die alleen een materiaal noemen direct boven een kleurcode-regel horen bij die regel
    merged = []
    for i in anchors:
        if merged and i - merged[-1] == 1 and not CODE_RE.search(lines[merged[-1]]) and CODE_RE.search(lines[i]):
            merged[-1] = i
            continue
        if merged and i - merged[-1] == 1 and CODE_RE.search(lines[merged[-1]]) and not CODE_RE.search(lines[i]) \
                and not EUR_RE.search(lines[i]):
            continue
        merged.append(i)
    items = []
    for n, i in enumerate(merged):
        nxt = merged[n + 1] if n + 1 < len(merged) else len(lines)
        window = lines[max(0, i - 2):min(nxt, i + 6)]
        ctx = " \n".join(window)
        if re.search(r"\b(subtotaal|subtotal|totaal|total|verzend|shipping|btw|vat)\b", lines[i], re.I) and not CODE_RE.search(lines[i]):
            continue
        code = (CODE_RE.search(lines[i]) or CODE_RE.search(ctx))
        code = code.group(1) if code else None
        mat = MAT_RE.search(lines[i]) or MAT_RE.search(" ".join(lines[max(0, i - 2):i + 1]))
        material = mat.group(0) if mat else None
        if material:
            material = next((m for m in MATERIALS if m.lower() == material.lower()), material)
        color = _color_from(lines[i], material)
        if not code and not material:
            continue
        qty = 1
        for rx in QTY_RES:
            q = rx.search("\n".join(window[2 if i >= 2 else i:]))
            if q:
                qty = max(1, min(int(q.group(1)), 99))
                break
        amounts = [_money(a or b) for a, b in EUR_RE.findall("\n".join(lines[i:min(nxt, i + 6)]))]
        unit = None
        if amounts:
            if qty > 1 and len(amounts) >= 2 and any(abs(x * qty - y) < 0.06 for x in amounts for y in amounts):
                unit = min(amounts)
            else:
                unit = round(amounts[-1] / qty, 2) if qty > 1 else amounts[0]
        own = " \n".join(lines[i:min(nxt, i + 6)])   # alleen deze regel en wat erna komt
        refill = bool(re.search(r"refill|navul", own, re.I))
        kind = "refill" if refill else ("herbruikbaar" if re.search(r"with spool|met spoel|reusable spool|herbruikbare spoel", own, re.I) else None)
        items.append({"description": (f"{material or ''} {color or ''}".strip() or lines[i])[:200] + (" (navulling)" if refill else ""),
                      "material": material, "color_name": color, "code": code, "quantity": qty,
                      "unit_price_incl": unit, "refill": refill, "spool_kind": kind, "source_line": lines[i][:200]})
    # zelfde product twee keer genoemd (bv. tabel + samenvatting): samenvoegen op kleurcode
    dedup: dict = {}
    for it in items:
        k = it["code"] or f"{(it['material'] or '').lower()}|{(it['color_name'] or '').lower()}"
        if k in dedup:
            if it["unit_price_incl"] and not dedup[k]["unit_price_incl"]:
                dedup[k]["unit_price_incl"] = it["unit_price_incl"]
            continue
        dedup[k] = it
    ref = REF_RE.search(text)
    ship = SHIP_RE.search(text)
    disc = DISC_RE.search(text)
    total = TOTAL_RE.findall(text)
    return {"shop": shop, "reference": ref.group(1) if ref else None,
            "shipping_incl": _money(ship.group(1)) if ship else None,
            "discount_incl": _money(disc.group(1)) if disc else None,
            "total_incl": _money(total[-1]) if total else None,
            "ordered_at": meta.get("date"), "lines": list(dedup.values())}


def _norm(s: str | None) -> str:
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()


def match_filaments(db: Session, draft: dict) -> dict:
    from .stockimages import translate_color
    fils = db.scalars(select(Filament).where(Filament.archived.is_(False))).unique().all()
    for ln in draft["lines"]:
        ln["filament_id"], ln["match"] = None, None
        if ln.get("code"):
            hit = next((f for f in fils if (f.article_number or "").strip() == ln["code"]), None)
            if not hit:
                b = db.scalar(select(Barcode).where(Barcode.code == ln["code"]))
                hit = db.get(Filament, b.filament_id) if b and b.filament_id else None
            if hit:
                ln["filament_id"], ln["match"] = hit.id, "kleurcode"
        if not ln["filament_id"] and ln.get("material"):
            want_c = _norm(translate_color(ln.get("color_name") or ""))
            for f in fils:
                if _norm(f.material) != _norm(ln["material"]):
                    continue
                have = _norm(translate_color(f.name))
                if want_c and (want_c == have or want_c == _norm(f.name)):
                    ln["filament_id"], ln["match"] = f.id, "materiaal + kleur"
                    break
        if ln["filament_id"]:
            f = db.get(Filament, ln["filament_id"])
            ln["filament_label"] = f"{f.manufacturer.name} {f.material} {f.name}"
            ln["color_hex"] = f.color_hex
        else:
            ln["new"] = {"manufacturer": draft.get("shop") if draft.get("shop") == "Bambu Lab" else (draft.get("shop") or ""),
                         "material": ln.get("material") or "", "color_name": ln.get("color_name") or "",
                         "article_number": ln.get("code")}
    return draft


def parse_upload(db: Session, filename: str, data: bytes) -> dict:
    if len(data) > 15 * 1024 * 1024:
        raise OrderError("Bestand is groter dan 15 MB")
    text, meta = extract_text(filename, data)
    if not text.strip():
        raise OrderError("Er staat geen leesbare tekst in dit bestand")
    draft = parse_text(text, meta)
    draft = match_filaments(db, draft)
    draft["source_name"] = filename
    draft["text_preview"] = "\n".join(_clean_lines(text))[:4000]
    return draft


# ---------------------------------------------------------------- aanmaken / ontvangen
def order_out(db: Session, o: Order) -> dict:
    lines = db.scalars(select(OrderLine).where(OrderLine.order_id == o.id).order_by(OrderLine.id)).all()
    out_lines = []
    for ln in lines:
        f = db.get(Filament, ln.filament_id) if ln.filament_id else None
        it = db.get(Item, ln.item_id) if ln.item_id else None
        out_lines.append({"id": ln.id, "description": ln.description, "filament_id": ln.filament_id, "item_id": ln.item_id,
                          "label": (f"{f.manufacturer.name} {f.material} {f.name}" if f else (it.name if it else ln.description)),
                          "color_hex": f.color_hex if f else None, "quantity": ln.quantity, "received": ln.received,
                          "unit_price_incl": ln.unit_price_incl, "code": ln.code, "spool_kind": ln.spool_kind,
                          "article_number": (f.article_number if f else (it.article_number if it else None)),
                          "spool_ids": json.loads(ln.spool_ids or "[]")})
    units = sum(ln.quantity for ln in lines)
    got = sum(min(ln.received, ln.quantity) for ln in lines)
    return {"id": o.id, "shop": o.shop, "reference": o.reference, "status": o.status,
            "ordered_at": o.ordered_at.isoformat() if o.ordered_at else None,
            "created_at": o.created_at.isoformat(), "received_at": o.received_at.isoformat() if o.received_at else None,
            "shipping_incl": o.shipping_incl, "discount_incl": o.discount_incl, "total_incl": o.total_incl,
            "location_id": o.location_id, "notes": o.notes, "source_name": o.source_name, "created_by": o.created_by,
            "lines": out_lines, "units": units, "units_received": got,
            "value_incl": round(sum((ln.unit_price_incl or 0) * ln.quantity for ln in lines), 2)}


def create_order(db: Session, data: dict, actor: str | None) -> Order:
    lines = [ln for ln in data.get("lines") or [] if ln.get("include", True) and (ln.get("quantity") or 0) > 0]
    if not lines:
        raise OrderError("Geen regels om te bestellen")
    o = Order(shop=data.get("shop"), reference=data.get("reference"), status="onderweg",
              shipping_incl=data.get("shipping_incl"), discount_incl=data.get("discount_incl"),
              total_incl=data.get("total_incl"), location_id=data.get("location_id"),
              source_name=data.get("source_name"), notes=data.get("notes"), created_by=actor)
    if data.get("ordered_at"):
        try:
            o.ordered_at = datetime.fromisoformat(str(data["ordered_at"]).replace("Z", "+00:00"))
        except ValueError:
            pass
    db.add(o)
    db.flush()
    for ln in lines:
        fid, iid = ln.get("filament_id"), ln.get("item_id")
        if not fid and not iid and ln.get("new"):
            nw = ln["new"]
            if nw.get("manufacturer") and nw.get("material") and nw.get("color_name"):
                f = services.find_or_create_filament(db, {"manufacturer": nw["manufacturer"], "material": nw["material"],
                                                          "color_name": nw["color_name"], "color_hex": nw.get("color_hex"),
                                                          "article_number": nw.get("article_number") or ln.get("code")})
                fid = f.id
        db.add(OrderLine(order_id=o.id, description=(ln.get("description") or "")[:300] or "Regel", filament_id=fid,
                         item_id=iid, quantity=float(ln.get("quantity") or 1),
                         unit_price_incl=ln.get("unit_price_incl"), code=ln.get("code"),
                         spool_kind=ln.get("spool_kind") if ln.get("spool_kind") in services.SPOOL_KINDS else None))
    db.commit()
    audit.log(db, actor, "bestelling aangemaakt", "order", o.id, f"{o.shop or 'Bestelling'} {o.reference or ''}".strip())
    from . import stockimages
    for ln in db.scalars(select(OrderLine).where(OrderLine.order_id == o.id)):
        if ln.filament_id:
            stockimages.worker.add(ln.filament_id)
    return o


def resolve_code(db: Session, code: str) -> dict:
    """Wat is deze gescande code? Eigen label, link, RFID, geleerde barcode, kleurcode of artikelcode."""
    c = (code or "").strip()
    if not c:
        return {"type": "unknown"}
    m = re.search(r"(?:spool=|^SC-?|/s/)(\d+)\b", c, re.I)
    if m and db.get(Spool, int(m.group(1))):
        return {"type": "spool", "spool_id": int(m.group(1))}
    b = db.scalar(select(Barcode).where(Barcode.code == c))
    if b:
        if b.filament_id:
            return {"type": "filament", "filament_id": b.filament_id, "spool_kind": b.spool_kind, "learned": True}
        if b.item_id:
            return {"type": "item", "item_id": b.item_id, "learned": True}
    s = db.scalar(select(Spool).where(Spool.external_id == c))
    if s:
        return {"type": "spool", "spool_id": s.id}
    f = db.scalar(select(Filament).where(Filament.article_number == c, Filament.archived.is_(False)))
    if f:
        return {"type": "filament", "filament_id": f.id}
    it = db.scalar(select(Item).where(Item.article_number == c, Item.archived.is_(False)))
    if it:
        return {"type": "item", "item_id": it.id}
    return {"type": "unknown", "code": c}


def learn(db: Session, code: str, filament_id: int | None = None, item_id: int | None = None,
          spool_kind: str | None = None) -> None:
    c = (code or "").strip()
    if not c or re.match(r"^SC-?\d+$", c, re.I) or "spool=" in c:
        return
    b = db.scalar(select(Barcode).where(Barcode.code == c)) or Barcode(code=c)
    b.filament_id, b.item_id = filament_id, item_id
    b.spool_kind = spool_kind if filament_id and spool_kind in services.SPOOL_KINDS else None
    db.add(b)
    db.commit()
    if filament_id and re.fullmatch(r"\d{8,14}", c):   # alleen echte EAN/UPC-barcodes delen
        from . import barcode_catalog, hub
        f = db.get(Filament, filament_id)
        if f:
            hub.barcode_contribute(c, barcode_catalog.product_of(f, b.spool_kind))


def receive(db: Session, o: Order, line: OrderLine, actor: str | None, qty: int = 1) -> list[int]:
    """Eén (of meer) eenheden van een regel ontvangen: rollen aanmaken met prijs en bestelgegevens."""
    if o.status != "onderweg":
        raise OrderError("Deze bestelling is al afgerond")
    rest = int(round(line.quantity - line.received))
    qty = max(0, min(qty, rest))
    if qty <= 0:
        raise OrderError("Deze regel is al compleet ontvangen")
    created: list[int] = []
    if line.filament_id:
        lines = db.scalars(select(OrderLine).where(OrderLine.order_id == o.id)).all()
        units = sum(ln.quantity for ln in lines) or 1
        ship_share = ((o.shipping_incl or 0) - (o.discount_incl or 0)) / units
        price = (line.unit_price_incl or 0) + ship_share if (line.unit_price_incl is not None) else None
        spools = services.quick_add(db, {"filament_id": line.filament_id, "quantity": qty, "price": price,
                                         "spool_kind": line.spool_kind,
                                         "prices_include_vat": True, "location_id": o.location_id,
                                         "supplier": o.shop, "order_ref": o.reference or f"bestelling {o.id}"}, actor)
        created = [s.id for s in spools]
    elif line.item_id:
        from . import categories
        it = db.get(Item, line.item_id)
        categories.adjust(db, it, qty, actor, f"bestelling {o.reference or o.id}")
    line.received += qty
    line.spool_ids = json.dumps(json.loads(line.spool_ids or "[]") + created)
    db.commit()
    all_lines = db.scalars(select(OrderLine).where(OrderLine.order_id == o.id)).all()
    if all(ln.received >= ln.quantity for ln in all_lines):
        complete(db, o, actor, auto=True)
    return created


def complete(db: Session, o: Order, actor: str | None, auto: bool = False) -> None:
    lines = db.scalars(select(OrderLine).where(OrderLine.order_id == o.id)).all()
    missing = [ln for ln in lines if ln.received < ln.quantity]
    o.status, o.received_at = "ontvangen", utcnow()
    if missing:
        o.notes = ((o.notes or "") + "\nNiet ontvangen: " + ", ".join(
            f"{ln.description} ({int(ln.quantity - ln.received)}×)" for ln in missing)).strip()
    db.commit()
    title = f"Bestelling {o.reference or o.id} compleet ontvangen" if not missing else f"Bestelling {o.reference or o.id} afgerond, er ontbreekt iets"
    notify.send(db, "order_received", title,
                ("Alles is binnen en op voorraad gezet." if not missing else
                 "Ontbreekt: " + ", ".join(f"{ln.description} ({int(ln.quantity - ln.received)}×)" for ln in missing)),
                level="info" if not missing else "warn", data={"order_id": o.id},
                actions=[{"id": "open", "label": "Bekijken", "url": f"#/inkoop?order={o.id}"}])
    events.catalog_changed()
