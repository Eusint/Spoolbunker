"""Versie wordt gelezen uit het VERSION-bestand in de root van de release."""
from pathlib import Path

_f = Path(__file__).resolve().parents[2] / "VERSION"
__version__ = _f.read_text().strip() if _f.exists() else "0.0.0-dev"


def parse(v: str) -> tuple:
    parts = []
    for p in v.split("-")[0].split("."):
        parts.append(int(p) if p.isdigit() else 0)
    return tuple((parts + [0, 0, 0])[:3])
