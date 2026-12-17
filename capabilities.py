"""프린터가 제공하는 값과 렌더러가 처리할 수 있는 값의 교집합."""

from dataclasses import dataclass

A4 = "iso_a4_210x297mm"
LETTER = "na_letter_8.5x11in"
SIZES = {A4: (21000, 29700), LETTER: (21590, 27940)}
EDGES = ("left", "right", "top", "bottom")
RGB, GRAY = "srgb_8", "sgray_8"
SIDES = ("one-sided", "two-sided-long-edge", "two-sided-short-edge")
BACKS = {"normal": "DM1", "flipped": "DM2", "rotated": "DM3", "manual-tumble": "DM4"}


def values(attrs, key, default=()):
    value = attrs.get(key, default)
    return value if isinstance(value, (tuple, list)) else (value,)


@dataclass(frozen=True)
class Capabilities:
    resolutions: tuple
    types: tuple
    papers: tuple
    margins: tuple
    sides: tuple
    back: str

    @property
    def color(self):
        return RGB in self.types

    @property
    def modes(self):
        return (
            ["auto"]
            + (["color"] if self.color else [])
            + (["monochrome"] if GRAY in self.types else [])
        )

    @property
    def urf(self):
        formats = ["W8"] if GRAY in self.types else []
        if self.color:
            formats.append("SRGB24")
        formats.append("RS" + "-".join(map(str, self.resolutions)))
        if len(self.sides) > 1:
            formats.append(BACKS[self.back])
        return formats + ["CP1"]

    def settings(self, attrs):
        media = attrs.get("media", self.papers[0])
        collection = attrs.get("media-col", {})
        if type(collection) is not dict:
            raise ValueError
        if "media-size" in collection:
            size = collection["media-size"]
            if type(size) is not dict:
                raise ValueError
            pair = size.get("x-dimension"), size.get("y-dimension")
            media = next((k for k, v in SIZES.items() if v == pair), None)
        dpi = attrs.get("printer-resolution", self.resolutions[-1])
        sides = attrs.get("sides", "one-sided")
        mode = attrs.get("print-color-mode", "auto")
        if (
            media not in self.papers
            or dpi not in self.resolutions
            or sides not in self.sides
            or mode not in self.modes
        ):
            raise ValueError("지원하지 않는 인쇄 옵션")
        if len(self.types) == 1:
            mode = "color" if self.color else "monochrome"
        return media, dpi, sides, mode


def detect(attrs):
    resolutions = values(
        attrs,
        "pwg-raster-document-resolution-supported",
        values(
            attrs,
            "printer-resolution-supported",
            attrs.get("printer-resolution-default", 300),
        ),
    )
    dpi = tuple(n for n in (300, 600) if n in resolutions)
    formats = values(attrs, "pwg-raster-document-type-supported", (GRAY,))
    types = tuple(
        t
        for t in (GRAY, RGB)
        if t in formats and (t != RGB or attrs.get("color-supported") is not False)
    )
    default = attrs.get("media-default", A4)
    available = values(attrs, "media-supported", default)
    papers = tuple(
        sorted((p for p in SIZES if p in available), key=lambda p: p != default)
    )
    sides = tuple(s for s in SIDES if s in values(attrs, "sides-supported", SIDES[0]))
    back = attrs.get("pwg-raster-document-sheet-back", "normal")
    if not dpi or not types or not papers or SIDES[0] not in sides:
        raise ValueError("지원하는 해상도, 색상, 용지 또는 단면 인쇄가 없습니다")
    if back not in tuple(BACKS):
        sides, back = (SIDES[0],), "normal"
    margins = []
    col = attrs.get("media-col-default", {})
    if type(col) is not dict:
        raise ValueError("잘못된 용지 속성")
    for edge in EDGES:
        key = "media-" + edge + "-margin"
        options = values(attrs, key + "-supported")
        safe = [x for x in options if type(x) is int and 0 <= x <= 5000]
        value = col.get(key) if default == papers[0] else None
        if type(value) is not int or not 0 <= value <= 5000:
            value = max(safe, default=635)
        margins.append(value)
    return Capabilities(dpi, types, papers, tuple(margins), sides, back)
