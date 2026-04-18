"""Embed projected GeoJSON into index.html.

Reads data/world_countries.geojson and data/world_rivers_top100.geojson,
projects all coordinates into the SVG viewBox (1000×500, equirectangular),
emits a single countries path string and a JSON array of {n, d, r} entries
for rivers, and substitutes them into the placeholder HTML.

Writes the final index.html into the project root (overwriting the template).
Also writes index.template.html as a backup before first run if missing.
"""

from __future__ import annotations

import json
from pathlib import Path

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
HTML = HERE / "index.html"
TEMPLATE = HERE / "index.template.html"

VIEW_W = 1000.0
VIEW_H = 500.0


def project(lon: float, lat: float) -> tuple[float, float]:
    x = (lon + 180.0) / 360.0 * VIEW_W
    y = (90.0 - lat) / 180.0 * VIEW_H
    return x, y


def fmt(v: float) -> str:
    # 2 decimals on a 1000×500 viewBox is ~0.1 km at equator precision. Keep it compact.
    s = f"{v:.2f}".rstrip("0").rstrip(".")
    return s if s else "0"


def ring_to_path(coords) -> str:
    parts = []
    for i, (lon, lat) in enumerate(coords):
        x, y = project(float(lon), float(lat))
        parts.append(f"{'M' if i == 0 else 'L'}{fmt(x)} {fmt(y)}")
    parts.append("Z")
    return "".join(parts)


def polygon_to_path(polygon) -> str:
    # polygon = [outer_ring, hole1, hole2, ...]
    return "".join(ring_to_path(ring) for ring in polygon)


def line_to_path(coords) -> str:
    parts = []
    for i, pt in enumerate(coords):
        lon, lat = float(pt[0]), float(pt[1])
        x, y = project(lon, lat)
        parts.append(f"{'M' if i == 0 else 'L'}{fmt(x)} {fmt(y)}")
    return "".join(parts)


def multiline_to_path(lines) -> str:
    return "".join(line_to_path(line) for line in lines)


def build_countries_path(countries_geojson) -> str:
    """All country geometries merged into a single SVG path string."""
    paths: list[str] = []
    for feat in countries_geojson["features"]:
        geom = feat["geometry"]
        if geom is None:
            continue
        t = geom["type"]
        if t == "Polygon":
            paths.append(polygon_to_path(geom["coordinates"]))
        elif t == "MultiPolygon":
            for poly in geom["coordinates"]:
                paths.append(polygon_to_path(poly))
        # Other types: skip.
    return "".join(paths)


def build_river_path(geom) -> str:
    t = geom["type"]
    if t == "LineString":
        return line_to_path(geom["coordinates"])
    if t == "MultiLineString":
        return multiline_to_path(geom["coordinates"])
    raise ValueError(f"Unexpected river geometry type: {t}")


def main() -> None:
    # On first run, snapshot the template so re-runs remain possible.
    if not TEMPLATE.exists() and HTML.exists():
        text = HTML.read_text(encoding="utf-8")
        if "__COUNTRIES_PATH__" in text and "__RIVERS_JSON__" in text:
            TEMPLATE.write_text(text, encoding="utf-8")
            print(f"[snapshot] wrote {TEMPLATE.name} for future builds")

    template_source = TEMPLATE if TEMPLATE.exists() else HTML
    template_text = template_source.read_text(encoding="utf-8")

    if "__COUNTRIES_PATH__" not in template_text or "__RIVERS_JSON__" not in template_text:
        raise RuntimeError(
            "Template placeholders not found. Re-create index.html from the template or keep "
            "index.template.html around."
        )

    countries = json.loads((DATA / "world_countries.geojson").read_text(encoding="utf-8"))
    rivers = json.loads((DATA / "world_rivers_top100.geojson").read_text(encoding="utf-8"))

    countries_path = build_countries_path(countries)
    print(f"[countries] path length: {len(countries_path):,} chars")

    river_objs = []
    for feat in rivers["features"]:
        props = feat["properties"]
        d = build_river_path(feat["geometry"])
        river_objs.append({
            "n": props["name"],
            "r": int(props["scalerank"]),
            "d": d,
        })

    rivers_json = json.dumps(river_objs, ensure_ascii=False, separators=(",", ":"))
    print(f"[rivers] {len(river_objs)} rivers, JSON size: {len(rivers_json):,} chars")

    # Escape only `</script>` which could prematurely close the inline JSON block.
    rivers_json_safe = rivers_json.replace("</", "<\\/")

    html = template_text.replace("__COUNTRIES_PATH__", countries_path)
    html = html.replace("__RIVERS_JSON__", rivers_json_safe)

    HTML.write_text(html, encoding="utf-8")
    size_kb = HTML.stat().st_size / 1024
    print(f"[done] wrote {HTML.name} ({size_kb:.0f} KB)")


if __name__ == "__main__":
    main()
