"""Prijsberekening: incl./excl. BTW, verzendkosten en korting verdeeld over het aantal rollen."""


def r2(v):
    return None if v is None else round(v + 0.0, 2)


def compute(list_price: float | None, *, amounts_include_vat: bool = True, vat_rate: float = 21.0,
            quantity: int = 1, shipping_total: float | None = 0, discount_pct: float | None = 0,
            discount_total: float | None = 0, net_weight_g: float | None = 1000) -> dict:
    """Bereken de werkelijke kostprijs per rol.

    list_price      stuksprijs zoals op de factuur/webshop
    shipping_total  verzendkosten voor de hele bestelling (wordt over de rollen verdeeld)
    discount_pct    kortingspercentage op de stuksprijs
    discount_total  vast kortingsbedrag voor de hele bestelling (wordt verdeeld)
    """
    q = max(1, int(quantity or 1))
    f = 1 + (vat_rate or 0) / 100
    to_excl = (lambda v: (v or 0) / f) if amounts_include_vat else (lambda v: v or 0)
    if list_price is None:
        return {"list_price_excl": None, "discount_excl": None, "shipping_excl": None, "price_excl": None,
                "price_incl": None, "vat_rate": vat_rate, "per_kg_excl": None, "per_kg_incl": None}
    list_excl = to_excl(list_price)
    discount_excl = list_excl * (discount_pct or 0) / 100 + to_excl(discount_total) / q
    shipping_excl = to_excl(shipping_total) / q
    price_excl = max(0.0, list_excl - discount_excl + shipping_excl)
    kg = (net_weight_g or 1000) / 1000
    return {
        "list_price_excl": round(list_excl, 4),
        "discount_excl": round(discount_excl, 4),
        "shipping_excl": round(shipping_excl, 4),
        "price_excl": round(price_excl, 4),
        "price_incl": round(price_excl * f, 4),
        "vat_rate": vat_rate,
        "per_kg_excl": round(price_excl / kg, 4) if kg else None,
        "per_kg_incl": round(price_excl * f / kg, 4) if kg else None,
    }


def incl(price_excl: float | None, vat_rate: float | None) -> float | None:
    if price_excl is None:
        return None
    return price_excl * (1 + (vat_rate if vat_rate is not None else 21) / 100)
