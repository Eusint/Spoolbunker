"""Kosten per print: filament (kostprijs van de gebruikte rollen) + stroom (printtijd × vermogen × stroomprijs)."""
import json

from . import appsettings, pricing

# gemiddeld verbruik tijdens het printen (W), als niets is ingesteld
DEFAULT_POWER = {"A1 mini": 80, "A1": 95, "P1P": 110, "P1S": 120, "P2S": 130, "X1C": 140, "X1E": 160, "H2D": 200, "H2S": 180}


def power_for(printer) -> float:
    if printer is None:
        return 100.0
    if printer.power_w:
        return float(printer.power_w)
    return float(DEFAULT_POWER.get(printer.model or "", 100))


def price_per_gram(spool) -> float | None:
    """Kostprijs incl. BTW per gram voor deze rol."""
    pe = spool.price_excl
    if pe is None or not spool.initial_weight:
        return None
    vat = spool.vat_rate if spool.vat_rate is not None else float(appsettings.get("vat_rate"))
    return pricing.incl(pe, vat) / spool.initial_weight


def energy_cost(seconds: float, printer) -> float:
    kwh = (seconds or 0) / 3600 * power_for(printer) / 1000
    return round(kwh * float(appsettings.get("energy_price_kwh") or 0), 2)


def job_usage(j) -> list[dict]:
    try:
        return json.loads(j.usage or "[]")
    except ValueError:
        return []
