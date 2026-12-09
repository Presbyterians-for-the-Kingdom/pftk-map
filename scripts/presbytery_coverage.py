#!/usr/bin/env python3
"""
Builds data/presbytery_coverage.geojson for coverage.html: for each
presbytery, how many congregations the sheet lists and how many of them PftK
has reviewed, drawn on an approximate outline of the presbytery.

Called by sync_sheet_to_geojson.py after the congregation file is written.
It is published, so it holds counts only, never a church's name or rating:

    name      presbytery name, as written in the sheet
    total     congregations in the sheet for that presbytery
    reviewed  how many of those have any rating (lib_level not blank)
    on_map    how many are on the public map (already public anyway)

Presbytery boundaries aren't published anywhere we can use, so each outline
is approximate: every congregation with coordinates is given the area closer
to it than to any other congregation (a Voronoi diagram), the areas are
joined by presbytery and clipped to the US coastline (scripts/us-land.json).
Presbyteries whose congregations are spread across other presbyteries'
ground (the Korean American presbyteries, Dakota) get no outline; they are
listed with geometry null so the page can show them in its list.
"""

import json
import math
import os
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
LAND_PATH = os.path.join(HERE, "us-land.json")
OUTPUT_PATH = os.environ.get(
    "COVERAGE_OUTPUT", os.path.join(HERE, "..", "data", "presbytery_coverage.geojson"))

# Non-geographic presbyteries: their churches sit inside other presbyteries.
NON_GEOGRAPHIC_WORDS = ("korean", "hanmi")
NON_GEOGRAPHIC_NAMES = {"dakota"}

# Lon is squeezed so a degree east-west is about as long as a degree
# north-south across the lower 48 (cos 38°), which keeps the areas honest.
X_SCALE = 0.79


def is_non_geographic(name):
    n = name.lower()
    return n in NON_GEOGRAPHIC_NAMES or any(w in n for w in NON_GEOGRAPHIC_WORDS)


def clean_name(value):
    return " ".join(str(value or "").split())


def build(entries):
    """entries: dicts with presbytery, reviewed (bool), on_map (bool), and
    lat/lon (None when the row has no usable coordinates)."""
    # Shapely is only needed here, so a missing install can't stop the main
    # congregation sync (the caller catches errors from this module).
    import shapely
    from shapely.geometry import MultiPoint, shape, mapping

    counts = defaultdict(Counter)
    points = defaultdict(Counter)  # rounded (x, y) -> presbytery votes
    for e in entries:
        name = clean_name(e.get("presbytery"))
        if not name:
            counts[None]["total"] += 1
            continue
        c = counts[name]
        c["total"] += 1
        c["reviewed"] += bool(e.get("reviewed"))
        c["on_map"] += bool(e.get("on_map"))
        if e.get("lat") is not None and not is_non_geographic(name):
            key = (round(e["lon"] * X_SCALE, 4), round(e["lat"], 4))
            points[key][name] += 1

    unassigned = counts.pop(None, Counter())["total"]

    # Voronoi cells, one per distinct location, in the same order.
    keys = list(points)
    owner = [points[k].most_common(1)[0][0] for k in keys]
    land_raw = json.load(open(LAND_PATH, encoding="utf-8"))["geometry"]
    land = shape(land_raw)
    land = shapely.transform(land, lambda xy: xy * [X_SCALE, 1])
    cells = shapely.voronoi_polygons(MultiPoint(keys), extend_to=land.envelope.buffer(5), ordered=True)

    by_name = defaultdict(list)
    for cell, name in zip(cells.geoms, owner):
        by_name[name].append(cell)
    names = sorted(by_name)
    areas = [shapely.union_all(by_name[n]).intersection(land) for n in names]
    # Simplify all outlines together so neighbours keep a shared border.
    areas = shapely.coverage_simplify(areas, 0.02)
    areas = [shapely.transform(a, lambda xy: xy / [X_SCALE, 1]) for a in areas]
    geometry = dict(zip(names, areas))

    def rounded(coords):
        if isinstance(coords[0], (int, float)):
            return [round(coords[0], 3), round(coords[1], 3)]
        return [rounded(c) for c in coords]

    features = []
    for name in sorted(counts):
        c = counts[name]
        geom = geometry.get(name)
        gj = None
        if geom is not None and not geom.is_empty:
            gj = mapping(geom)
            gj = {"type": gj["type"], "coordinates": rounded(gj["coordinates"])}
        features.append({
            "type": "Feature",
            "geometry": gj,
            "properties": {
                "name": name,
                "total": c["total"],
                "reviewed": c["reviewed"],
                "on_map": c["on_map"],
                "spread_out": is_non_geographic(name),
            },
        })

    # No timestamp in the file: it only changes (and gets committed) when a
    # count or outline does. The page reads the date from Last-Modified.
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        f.write('{"type":"FeatureCollection",')
        f.write(f'"no_presbytery":{unassigned},"features":[\n')
        f.write(",\n".join(json.dumps(ft, separators=(",", ":")) for ft in features))
        f.write("\n]}\n")

    total = sum(c["total"] for c in counts.values())
    reviewed = sum(c["reviewed"] for c in counts.values())
    print(
        f"Wrote {len(features)} presbyteries to {os.path.normpath(OUTPUT_PATH)}: "
        f"{reviewed} of {total} congregations reviewed"
        f"{f', {unassigned} with no presbytery' if unassigned else ''}."
    )
    return features
