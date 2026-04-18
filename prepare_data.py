"""Prepare world rivers + countries GeoJSON for the Fluesse quiz.

Downloads Natural Earth data, filters the top 100 rivers by scalerank,
dissolves segments by English name, and writes two compact GeoJSON files
(WGS84) ready to be embedded into index.html.

Run with: python prepare_data.py
"""

from __future__ import annotations

import importlib.util
import subprocess
import sys
import zipfile
from pathlib import Path


# ---------------------------------------------------------------------------
# 1. Bootstrap: auto-install missing packages
# ---------------------------------------------------------------------------

REQUIRED = {
    "geopandas": "geopandas",
    "shapely": "shapely",
    "pyogrio": "pyogrio",
    "requests": "requests",
}


def ensure_packages() -> None:
    missing = [pkg for mod, pkg in REQUIRED.items() if importlib.util.find_spec(mod) is None]
    if not missing:
        return
    print(f"[bootstrap] Installing missing packages: {', '.join(missing)}")
    subprocess.run(
        [sys.executable, "-m", "pip", "install", *missing],
        check=True,
    )


ensure_packages()

import requests  # noqa: E402
import geopandas as gpd  # noqa: E402
from shapely.ops import transform as shapely_transform  # noqa: E402


# ---------------------------------------------------------------------------
# 2. Paths
# ---------------------------------------------------------------------------

HERE = Path(__file__).resolve().parent
DATA = HERE / "data"
DATA.mkdir(exist_ok=True)

SOURCES = {
    "rivers": {
        "url": "https://naciscdn.org/naturalearth/10m/physical/ne_10m_rivers_lake_centerlines.zip",
        "zip": DATA / "ne_10m_rivers_lake_centerlines.zip",
        "dir": DATA / "ne_10m_rivers",
        "shp_stem": "ne_10m_rivers_lake_centerlines",
    },
    "countries": {
        "url": "https://naciscdn.org/naturalearth/110m/cultural/ne_110m_admin_0_countries.zip",
        "zip": DATA / "ne_110m_admin_0_countries.zip",
        "dir": DATA / "ne_110m_countries",
        "shp_stem": "ne_110m_admin_0_countries",
    },
}


# ---------------------------------------------------------------------------
# 3. Download + unzip
# ---------------------------------------------------------------------------

def download(url: str, dest: Path) -> None:
    if dest.exists() and dest.stat().st_size > 0:
        print(f"[skip] {dest.name} already present")
        return
    print(f"[download] {url}")
    r = requests.get(url, stream=True, timeout=60, headers={"User-Agent": "Mozilla/5.0"})
    r.raise_for_status()
    with dest.open("wb") as f:
        for chunk in r.iter_content(chunk_size=1 << 15):
            f.write(chunk)
    print(f"[ok] saved {dest.name} ({dest.stat().st_size / 1024:.0f} KB)")


def unzip(archive: Path, target: Path) -> None:
    target.mkdir(exist_ok=True)
    if any(target.iterdir()):
        print(f"[skip] {target.name} already unzipped")
        return
    print(f"[unzip] {archive.name} -> {target.name}")
    with zipfile.ZipFile(archive) as z:
        z.extractall(target)


for info in SOURCES.values():
    download(info["url"], info["zip"])
    unzip(info["zip"], info["dir"])


def find_shp(directory: Path, stem: str) -> Path:
    candidates = list(directory.rglob(f"{stem}.shp"))
    if not candidates:
        raise FileNotFoundError(f"{stem}.shp not found under {directory}")
    return candidates[0]


# ---------------------------------------------------------------------------
# 4. Countries
# ---------------------------------------------------------------------------

print("\n[countries] loading ...")
countries_shp = find_shp(SOURCES["countries"]["dir"], SOURCES["countries"]["shp_stem"])
countries = gpd.read_file(countries_shp)

# Normalize column names (they can be NAME or name depending on NE version).
name_col = "NAME" if "NAME" in countries.columns else "name"
cont_col = "CONTINENT" if "CONTINENT" in countries.columns else "continent"

countries = countries[[name_col, cont_col, "geometry"]].rename(
    columns={name_col: "name", cont_col: "continent"}
)
countries = countries.to_crs("EPSG:4326")

countries_out = DATA / "world_countries.geojson"
if countries_out.exists():
    countries_out.unlink()
countries.to_file(countries_out, driver="GeoJSON")
print(f"[countries] wrote {countries_out.name} ({len(countries)} features, "
      f"{countries_out.stat().st_size / 1024:.0f} KB)")


# ---------------------------------------------------------------------------
# 5. Rivers: filter, dissolve, top 100
# ---------------------------------------------------------------------------

print("\n[rivers] loading ...")
rivers_shp = find_shp(SOURCES["rivers"]["dir"], SOURCES["rivers"]["shp_stem"])
rivers = gpd.read_file(rivers_shp)
print(f"[rivers] raw features: {len(rivers)}")

# Normalize columns we care about.
for col in ("name_en", "scalerank"):
    if col not in rivers.columns:
        raise RuntimeError(f"expected column '{col}' missing in rivers shapefile: {list(rivers.columns)}")

# Drop rows without an English name.
rivers = rivers[rivers["name_en"].notna() & (rivers["name_en"].astype(str).str.strip() != "")]
print(f"[rivers] with name_en: {len(rivers)}")

rivers = rivers.to_crs("EPSG:4326")

# Dissolve by name_en, keep minimum scalerank (= most prominent segment).
dissolved = rivers.dissolve(by="name_en", aggfunc={"scalerank": "min"}).reset_index()
print(f"[rivers] unique rivers after dissolve: {len(dissolved)}")

# Compute length in metric CRS for tie-breaking.
dissolved["length_m"] = dissolved.to_crs("EPSG:6933").geometry.length

# Sort by scalerank asc, length desc.
dissolved = dissolved.sort_values(
    by=["scalerank", "length_m"], ascending=[True, False]
).reset_index(drop=True)

# ---------------------------------------------------------------------------
# 5b. Blacklist: Nebenarme, Quellflüsse, Mündungsarme, NE-Datenfehler.
# Diese Einträge bezeichnen Abschnitte von bereits enthaltenen Hauptflüssen
# oder sind für ein weltweites Quiz zu unbekannt. Sie werden entfernt, die
# freien Plätze werden mit dem nächsten scalerank-Rang aufgefüllt.
# ---------------------------------------------------------------------------
BLACKLIST = {
    # NE-Datenfehler (scalerank 0 für kleinen US-Fluss)
    "Santee",
    # Nil-Quellflüsse und Mündungsarme
    "White Nile", "Blue Nile", "Kagera", "Lesser Abay",
    "Rosetta Branch", "Damietta Branch",
    # Amazon-Quellflüsse
    "Ucayali",
    # Yangtze-Quellflüsse
    "Jinsha", "Tongtian", "Tuotuo He",
    # Lena-Mündungsarme
    "Olenekskaya Protoka", "Bykovskaya Protoka",
    # Missouri-Quellfluss
    "Madison",
    # Donau-Mündungsarme
    "Chilia branch", "Borcea branch", "Sulina branch", "Sfântu Gheorghe branch",
    # Kongo-Quellflüsse / -Zuflüsse
    "Lualaba", "Kibali", "Uele",
    # Brahmaputra-Quellflüsse
    "Yarlung", "Maquan",
    # Selenga-Quellfluss
    "Ider",
    # Mekong-Quellfluss
    "Za",
    # Indus-Quellfluss
    "Sengge Zangbo",
    # Madeira-Nebenflüsse
    "Guaporé", "Mamoré",
    # Amur-Quellfluss
    "Argun",
    # Darling-Quellflüsse
    "Barwon", "Weir",
    # Huang = alternative Schreibung für Huang He (schon als "Yellow" drin)
    "Huang",
    # Ohio-Nebenfluss
    "Allegheny",
    # Yukon-Nebenfluss
    "Teslin",
    # St-Lorenz-Verbindungen zwischen großen Seen
    "St. Clair", "Niagara",
    # Tigris+Euphrat Zusammenfluss
    "Shatt al-Arab",
    # Pearl-River-Oberlauf
    "Nanpan",
    # Zu lokal / unbekannt für ein weltweites Quiz
    "La Grande", "Benue", "Vaal", "North Saskatchewan",
    "Shire",
    # Rhein-Mündungsarme in den Niederlanden
    "Lek", "IJssel", "Nederrijn", "Waal",
    # Pearl-River-Segmente (Xi, Hongshui, Qianjiang, Xunjiang)
    "Xi", "Hongshui", "Qianjiang", "Xunjiang",
    # Irrawaddy-Quellfluss
    "Derung-Nmai",
    # Jenissei-Quellflüsse
    "Verkhniy Yenisey", "Little Yenisei", "Shishged",
    # Amazon-/Paraná-Nebenflüsse
    "Paranaíba", "Javaés", "Indaiá", "Japurá", "Xingu", "Marañón", "Tapajós",
    "Neuquén",
    # Darling-Nebenflüsse
    "Lachlan", "Macquarie",
    # Sibirische Nebenflüsse
    "Sukhona", "Vychegda", "Tobol", "Nizhnyaya Tunguska", "Indigirka",
    # Senegal-Quellfluss
    "Bafing",
    # Tigris-Mündungsarm
    "Shatt al-Hayy",
    # Volta-Teilstück / zu lokal
    "Black Volta",
    # Saskatchewan-System (Nelson führt genug)
    "Saskatchewan", "Athabasca", "Thelon",
    # Rio Grande do Sul / kleine SA-Flüsse
    "San Juan",
    # Zentralasiatische Quellflüsse von Amudarja/Syrdarja
    "Panj", "Pamir", "Naryn",
    # Tennessee-Quellfluss
    "Holston",
    # Usumacinta-Zufluss
    "Chixoy",
    # Xingu/Tapajós-Zuflüsse (Hauptflüsse eh geblacklisted)
    "Culuene", "Juruena",
    # Klamath-Nebenfluss
    "Sprague",
    # Darling-Nebenfluss
    "Macintyre",
    # Tamar-Quellfluss
    "South Esk",
    # Russische Binnen-Verbindungsflüsse
    "Svir",
    # Weitere Lena-Mündungsarme
    "Trofimovskaya Protoka", "Tumatskaya Protoka",
    # Paraná-Duplikat (Haupt-Paraná ist als "Paraná River" drin)
    "Paraná",
}

# ---------------------------------------------------------------------------
# 5c. Deutsche Namen für die Anzeige im Spiel.
# Für Flüsse ohne Eintrag bleibt der englische Name erhalten.
# ---------------------------------------------------------------------------
NAME_DE = {
    "Rhine": "Rhein",
    "Danube": "Donau",
    "Nile": "Nil",
    "Yangtze": "Jangtsekiang",
    "Yellow": "Gelber Fluss",
    "Amazon": "Amazonas",
    "Volga": "Wolga",
    "Dnieper": "Dnepr",
    "Vistula": "Weichsel",
    "Tagus": "Tejo",
    "Yenisey": "Jenissei",
    "Pechora": "Petschora",
    "Northern Dvina": "Nördliche Dwina",
    "Euphrates": "Euphrat",
    "Congo": "Kongo",
    "Zambezi": "Sambesi",
    "Orange": "Oranje",
    "Grande": "Rio Grande",
    "St. Lawrence": "Sankt-Lorenz-Strom",
    "Paraná River": "Paraná",
    "Daugava": "Düna",
    "Salween": "Saluen",
    "Irtysh": "Irtysch",
    "Negro": "Rio Negro",
    "Syr Dar": "Syrdarja",
    "Amu Darya": "Amudarja",
    "Neva": "Newa",
    "Peace": "Peace River",
    "Slave": "Slave River",
    "Fitzroy": "Fitzroy River",
    "Snake": "Snake River",
    "Fraser": "Fraser River",
    "Red of the South": "Red River",
    "South Saskatchewan": "Saskatchewan",
}

before = len(dissolved)
dissolved = dissolved[~dissolved["name_en"].isin(BLACKLIST)].reset_index(drop=True)
print(f"[rivers] blacklist removed {before - len(dissolved)} rivers, {len(dissolved)} left")

# Entferne Duplikate (z.B. zwei Flüsse namens "Paraná"): behalte den längeren.
dup_names = dissolved["name_en"][dissolved["name_en"].duplicated(keep=False)].unique()
if len(dup_names):
    print(f"[rivers] name duplicates: {sorted(dup_names)}")
    dissolved = (
        dissolved.sort_values(by=["name_en", "length_m"], ascending=[True, False])
        .drop_duplicates(subset="name_en", keep="first")
        .sort_values(by=["scalerank", "length_m"], ascending=[True, False])
        .reset_index(drop=True)
    )
    print(f"[rivers] after de-dupe: {len(dissolved)}")

top = dissolved.head(100).copy()


# ---------------------------------------------------------------------------
# 6. Continent tagging via spatial join on country centroid
# ---------------------------------------------------------------------------

# Use each river's centroid to find the country it lies in, then grab that
# country's continent. Rivers that straddle multiple continents get "Multi".
print("\n[rivers] tagging continents ...")
centroids = top.copy()
centroids["geometry"] = centroids.geometry.representative_point()
joined = gpd.sjoin(
    centroids[["name_en", "geometry"]],
    countries[["continent", "geometry"]],
    how="left",
    predicate="within",
)
# A single river can join to multiple (overlapping) countries — keep first.
continent_map = (
    joined.dropna(subset=["continent"])
    .groupby("name_en")["continent"]
    .first()
    .to_dict()
)
top["continent"] = top["name_en"].map(continent_map).fillna("Multi")


# ---------------------------------------------------------------------------
# 7. Round coordinates to 4 decimals to shrink output
# ---------------------------------------------------------------------------

def round_coords(x, y, z=None):
    if z is None:
        return (round(x, 4), round(y, 4))
    return (round(x, 4), round(y, 4), round(z, 4))


# Douglas-Peucker-Vereinfachung in Grad — bei einer 1000×500-SVG-Karte entspricht
# 1 px ≈ 0.36° Länge. 0.05° ist deutlich unter 1 px → visuell identisch, aber
# reduziert die Punktzahl grob um Faktor 3-5.
top["geometry"] = top.geometry.simplify(0.05, preserve_topology=False)
top["geometry"] = top.geometry.apply(lambda g: shapely_transform(round_coords, g))


# ---------------------------------------------------------------------------
# 8. Export rivers
# ---------------------------------------------------------------------------

export = top[["name_en", "scalerank", "continent", "geometry"]].copy()
# Map to German display names; fall back to English where no mapping exists.
export["name"] = export["name_en"].map(lambda n: NAME_DE.get(n, n))
export = export[["name", "name_en", "scalerank", "continent", "geometry"]]
# Ensure scalerank is plain int (not numpy int) for GeoJSON cleanliness.
export["scalerank"] = export["scalerank"].astype(int)

rivers_out = DATA / "world_rivers_top100.geojson"
if rivers_out.exists():
    rivers_out.unlink()
export.to_file(rivers_out, driver="GeoJSON")
print(f"[rivers] wrote {rivers_out.name} ({len(export)} features, "
      f"{rivers_out.stat().st_size / 1024:.0f} KB)")


# ---------------------------------------------------------------------------
# 9. Print river list for manual review
# ---------------------------------------------------------------------------

print("\n" + "=" * 60)
print(f"TOP {len(export)} RIVERS (by scalerank, tie-break by length)")
print("=" * 60)
rows = list(export[["name", "name_en", "scalerank", "continent"]].itertuples(index=False))
for i, row in enumerate(rows, 1):
    label = row.name if row.name == row.name_en else f"{row.name} ({row.name_en})"
    print(f"{i:3d}. [{row.scalerank}] {label:<42s} {row.continent}")
print("=" * 60)
print(f"Done. Files in: {DATA}")
