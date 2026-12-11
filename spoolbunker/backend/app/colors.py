"""Kleurnamen bij hex-codes (voor leesbare meldingen zoals 'PLA Rood -> PLA Geel')."""

NAMES = [
    ("Zwart", "#000000"), ("Wit", "#ffffff"), ("Grijs", "#808080"), ("Lichtgrijs", "#c8c8c8"),
    ("Donkergrijs", "#404040"), ("Rood", "#d32f2f"), ("Donkerrood", "#8b0000"), ("Oranje", "#f57c00"),
    ("Geel", "#fdd835"), ("Goud", "#d4af37"), ("Beige", "#e8d8b0"), ("Bruin", "#795548"),
    ("Groen", "#2e7d32"), ("Lichtgroen", "#8bc34a"), ("Donkergroen", "#1b5e20"), ("Turquoise", "#00bcd4"),
    ("Blauw", "#1565c0"), ("Lichtblauw", "#64b5f6"), ("Donkerblauw", "#0d1b5e"), ("Paars", "#7b1fa2"),
    ("Lila", "#b39ddb"), ("Roze", "#f06292"), ("Magenta", "#d81b60"), ("Zilver", "#b0b0b0"),
]


def _rgb(h: str) -> tuple[int, int, int]:
    h = (h or "#808080").lstrip("#")[:6].ljust(6, "0")
    try:
        return int(h[0:2], 16), int(h[2:4], 16), int(h[4:6], 16)
    except ValueError:
        return 128, 128, 128


def distance(a: str, b: str) -> float:
    """Gewogen RGB-afstand (0 = gelijk, ~765 = max)."""
    (r1, g1, b1), (r2, g2, b2) = _rgb(a), _rgb(b)
    rm = (r1 + r2) / 2
    dr, dg, db = r1 - r2, g1 - g2, b1 - b2
    return (((512 + rm) * dr * dr) / 256 + 4 * dg * dg + ((767 - rm) * db * db) / 256) ** 0.5


def name_for(hex_color: str | None) -> str:
    if not hex_color:
        return "Onbekend"
    return min(NAMES, key=lambda n: distance(hex_color, n[1]))[0]
