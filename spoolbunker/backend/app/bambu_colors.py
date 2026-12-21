"""Bambu Lab-kleurcodes (bv. 10100 = PLA Basic Jade White) met de officiële kleuren uit Bambu Studio."""
from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

_FILE = Path(__file__).parent / "data" / "bambu_colors.json"
_CODE = re.compile(r"(?<!\d)(\d{5})(?!\d)")
LANG_IDX = {"en": 1, "nl": 2, "de": 3}


@lru_cache(maxsize=1)
def table() -> dict:
    try:
        return json.loads(_FILE.read_text(encoding="utf-8"))["codes"]
    except (OSError, ValueError, KeyError):
        return {}


def find_code(text: str | None) -> str | None:
    """Haalt een Bambu-kleurcode uit tekst als '10100', 'Jade White (10100)' of 'A00-W1 10100'."""
    for c in _CODE.findall(str(text or "")):
        if c in table():
            return c
    return None


def lookup(code: str | None, lang: str = "nl") -> dict | None:
    c = find_code(code)
    if not c:
        return None
    t = table()[c]
    hexes = t[4]
    return {"code": c, "manufacturer": "Bambu Lab", "material": t[0], "color_name": t[LANG_IDX.get(lang, 1)] or t[1],
            "name_en": t[1], "color_hex": hexes[0], "color_hexes": hexes if len(hexes) > 1 else [], "color_mode": t[5],
            "bambu_info_idx": t[6] or None}


def is_bambu(manufacturer: str | None) -> bool:
    return not manufacturer or "bambu" in manufacturer.lower()


def fill(data: dict, lang: str = "nl") -> dict | None:
    """Vult ontbrekende kleur, naam en materiaal aan bij een Bambu-kleurcode. Overschrijft niets wat is ingevuld,
    behalve de grijze standaardkleur."""
    info = lookup(data.get("article_number"), lang)
    if not info or not is_bambu(data.get("manufacturer")):
        return None
    data.setdefault("manufacturer", None)
    data["manufacturer"] = data["manufacturer"] or info["manufacturer"]
    data["material"] = data.get("material") or info["material"]
    data["color_name"] = data.get("color_name") or info["color_name"]
    if (data.get("color_hex") or "#888888").lower() == "#888888":
        data["color_hex"] = info["color_hex"]
        if info["color_hexes"] and data.get("color_mode") in (None, "single"):
            data["color_mode"], data["color_hexes"] = info["color_mode"], info["color_hexes"]
    data["bambu_info_idx"] = data.get("bambu_info_idx") or info["bambu_info_idx"]
    return info
