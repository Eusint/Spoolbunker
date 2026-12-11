"""Bestellijst (automatisch uit de minimumvoorraad + handmatige regels) en prijsalarm."""
import json
import logging
import re
import urllib.parse

from sqlalchemy import select
from sqlalchemy.orm import Session

from . import appsettings, notify, services
from .models import Filament, Item, Order, OrderLine, PricePoint, ShoppingItem, utcnow

log = logging.getLogger("inkoop")


def _on_order(db: Session) -> tuple[dict, dict]:
    """Aantallen die al onderweg zijn (bestellingen die nog niet compleet ontvangen zijn)."""
    fil, it = {}, {}
    rows = db.execute(select(OrderLine).join(Order).where(Order.status == "onderweg")).scalars()
    for ln in rows:
        rest = max(0.0, (ln.quantity or 0) - (ln.received or 0))
        if ln.filament_id:
            fil[ln.filament_id] = fil.get(ln.filament_id, 0) + rest
        elif ln.item_id:
            it[ln.item_id] = it.get(ln.item_id, 0) + rest
    return fil, it


def unit_price_incl(f: Filament) -> float | None:
    if f.shop_price is not None:
        return f.shop_price
    if f.price_excl is not None:
        return round(f.price_excl * (1 + float(appsettings.get("vat_rate") or 21) / 100), 2)
    return None


def search_url(f: Filament) -> str:
    q = urllib.parse.quote(f"{f.material} {f.name}")
    return f"{(appsettings.get('bambu_store_url') or 'https://eu.store.bambulab.com').rstrip('/')}/search?q={q}"


def shopping_list(db: Session) -> dict:
    on_f, on_i = _on_order(db)
    lines = []
    for d in services.low_stock(db):
        f = db.get(Filament, d["id"])
        need = max(0, d["shortage"] - on_f.get(f.id, 0))
        price = unit_price_incl(f)
        lines.append({
            "key": f"f{f.id}", "type": "filament", "filament_id": f.id, "label": f"{f.manufacturer.name} {f.material} {f.name}",
            "color_hex": f.color_hex, "color_hexes": services.colors_of(f), "color_mode": f.color_mode,
            "article_number": f.article_number, "stock": d["stock_count"], "min": f.min_stock,
            "shortage": d["shortage"], "on_order": on_f.get(f.id, 0), "quantity": need,
            "target": max(f.target_stock or 0, f.min_stock), "to_target": max(0, d["to_target"] - on_f.get(f.id, 0)),
            "url": f.shop_url or (search_url(f) if "bambu" in f.manufacturer.name.lower() else None),
            "url_exact": bool(f.shop_url), "unit_price": price,
            "on_sale": bool(f.shop_compare_price and f.shop_price and f.shop_compare_price > f.shop_price),
            "compare_price": f.shop_compare_price, "image_url": f"media/filaments/{f.image}" if f.image else None})
    for i in db.scalars(select(Item).where(Item.archived.is_(False), Item.min_stock > 0,
                                           Item.quantity < Item.min_stock)).unique():
        short = i.min_stock - i.quantity
        price = round(i.price_excl * (1 + (i.vat_rate or 0) / 100), 2) if i.price_excl is not None else None
        lines.append({"key": f"i{i.id}", "type": "item", "item_id": i.id, "label": i.name,
                      "article_number": i.article_number, "stock": i.quantity, "min": i.min_stock,
                      "shortage": short, "on_order": on_i.get(i.id, 0),
                      "quantity": max(0, short - on_i.get(i.id, 0)), "unit": i.unit, "url": None,
                      "unit_price": price, "supplier": i.supplier})
    for m in db.scalars(select(ShoppingItem).order_by(ShoppingItem.id)):
        f = db.get(Filament, m.filament_id) if m.filament_id else None
        lines.append({"key": f"m{m.id}", "type": "manual", "id": m.id, "label": m.label, "quantity": m.quantity,
                      "filament_id": m.filament_id, "item_id": m.item_id,
                      "url": m.url or (f.shop_url if f else None), "note": m.note, "by": m.created_by,
                      "unit_price": unit_price_incl(f) if f else None,
                      "color_hex": f.color_hex if f else None})
    total = sum((ln.get("unit_price") or 0) * (ln.get("quantity") or 0) for ln in lines)
    return {"lines": lines, "total_incl": round(total, 2),
            "orders_open": [{"id": o.id, "shop": o.shop, "reference": o.reference,
                             "created_at": o.created_at.isoformat()}
                            for o in db.scalars(select(Order).where(Order.status == "onderweg")
                                                .order_by(Order.id.desc()))]}


# ---------------------------------------------------------------- prijsalarm
VARIANT_RE = re.compile(r"/products/([^/?#]+).*[?&]variant=(\d+)")


def check_prices(db: Session) -> dict:
    """Haal per filament met een webshoplink (Shopify, bv. Bambu Lab) de actuele prijs op."""
    from .stockimages import _get
    min_pct = float(appsettings.get("price_alert_min_pct") or 5)
    checked = alerts = 0
    products: dict[str, dict] = {}
    for f in db.scalars(select(Filament).where(Filament.archived.is_(False), Filament.shop_url.is_not(None))).unique():
        m = VARIANT_RE.search(f.shop_url or "")
        if not m:
            continue
        base = f.shop_url.split("/products/")[0]
        key = f"{base}/products/{m.group(1)}"
        try:
            if key not in products:
                products[key] = _get(f"{key}.js")
            v = next((x for x in products[key].get("variants") or [] if str(x.get("id")) == m.group(2)), None)
        except Exception as e:  # noqa: BLE001
            log.info("Prijs %s niet opgehaald: %s", f.shop_url, e)
            continue
        if not v or not isinstance(v.get("price"), (int, float)):
            continue
        checked += 1
        price = round(v["price"] / 100, 2)
        cmp = round(v["compare_at_price"] / 100, 2) if v.get("compare_at_price") else None
        old, old_cmp = f.shop_price, f.shop_compare_price
        f.shop_checked_at = utcnow()
        if price != old or cmp != old_cmp:
            db.add(PricePoint(filament_id=f.id, price=price, compare_price=cmp))
            f.shop_price, f.shop_compare_price = price, cmp
        drop = (old - price) / old * 100 if old else 0
        new_sale = bool(cmp and cmp > price and not (old_cmp and old_cmp > (old or 0)))
        in_use = services.filament_count(db, f) > 0 or (f.min_stock or 0) > 0
        if in_use and appsettings.get("price_alert_enabled") and ((old and drop >= min_pct) or new_sale):
            alerts += 1
            label = f"{f.manufacturer.name} {f.material} {f.name}"
            pct = round((cmp - price) / cmp * 100) if cmp and cmp > price else round(drop)
            notify.send(db, "price_alert", f"Aanbieding: {label} nu €{price:.2f}",
                        f"{pct}% goedkoper" + (f" (was €{old:.2f})" if old and old != price else (f" (adviesprijs €{cmp:.2f})" if cmp else "")),
                        data={"filament_id": f.id, "price": price, "previous": old, "compare_price": cmp},
                        actions=[{"id": "shop", "label": "Naar de webshop", "url": f.shop_url}])
    db.commit()
    return {"checked": checked, "alerts": alerts}


def price_history(db: Session, fid: int) -> list[dict]:
    return [{"price": p.price, "compare": p.compare_price, "time": p.created_at.isoformat()}
            for p in db.scalars(select(PricePoint).where(PricePoint.filament_id == fid).order_by(PricePoint.id))]


def json_list(s: str | None) -> list:
    try:
        v = json.loads(s or "[]")
        return v if isinstance(v, list) else []
    except ValueError:
        return []
