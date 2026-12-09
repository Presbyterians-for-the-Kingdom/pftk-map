#!/usr/bin/env python3
"""
Builds data/presbytery_coverage.geojson for coverage.html: for each
presbytery, how many congregations the sheet lists and how many of them PftK
has reviewed, drawn on an approximate outline of the presbytery.

Called by sync_sheet_to_geojson.py after the congregation file is written.
It is published, so it holds counts only, never a church's name or rating:

    name      presbytery name, as written in the sheet
    total     congregations in the sheet for that presbytery, leaving out any
              whose status says closed
    reviewed  how many of those are reviewed: any rating (lib_level not blank), or a
              date_of_review with no rating yet
    on_map    how many are on the public map (already public anyway)
    synod     from scripts/synods.json; a "synods" list holds the same
              counts and joined outlines per synod

Presbytery boundaries aren't published anywhere we can use, so each outline
is approximate, built from county borders (scripts/us-counties.json, US
Census via us-atlas), since presbyteries mostly follow county lines:
  - a county goes to the presbytery that has most of its congregations;
  - a county with none goes to the presbytery of the nearest congregation;
  - a county split between presbyteries (big metro counties) is divided
    between them, each part going to its nearest congregation.
Presbyteries whose congregations are spread across other presbyteries'
ground (the Korean American presbyteries, Dakota) get no outline; they are
listed with geometry null so the page can show them in its list.
"""

import json
import os
from collections import Counter, defaultdict

HERE = os.path.dirname(os.path.abspath(__file__))
COUNTIES_PATH = os.path.join(HERE, "us-counties.json")
SYNODS_PATH = os.path.join(HERE, "synods.json")
OUTPUT_PATH = os.environ.get(
    "COVERAGE_OUTPUT", os.path.join(HERE, "..", "data", "presbytery_coverage.geojson"))

# Non-geographic presbyteries: their churches sit inside other presbyteries.
NON_GEOGRAPHIC_WORDS = ("korean", "hanmi")
NON_GEOGRAPHIC_NAMES = {"dakota"}

# A county goes wholly to the presbytery with at least this share of its
# congregations; below it, the county is split between them.
SPLIT_SHARE = 0.75

# Holes smaller than this (square degrees, about 15 square miles) are gaps
# left between counties, not real holes, and are filled in.
MIN_HOLE_AREA = 0.004

# Lon is squeezed so a degree east-west is about as long as a degree
# north-south across the lower 48 (cos 38°), which keeps the areas honest.
X_SCALE = 0.79


def is_non_geographic(name):
    n = name.lower()
    return n in NON_GEOGRAPHIC_NAMES or any(w in n for w in NON_GEOGRAPHIC_WORDS)


def clean_name(value):
    return " ".join(str(value or "").split())


def name_key(name):
    """Loose match between the sheet's spelling and synods.json's."""
    n = clean_name(name).lower().replace("&", "and").replace(".", "")
    for prefix in ("presbytery of the ", "presbytery of ", "presbiterio del ", "presbiterio de ", "the "):
        if n.startswith(prefix):
            n = n[len(prefix):]
    return n


def load_synods():
    with open(SYNODS_PATH, encoding="utf-8") as f:
        data = json.load(f)
    lookup = {name_key(p): synod for synod, ps in data.items() if not synod.startswith("_") for p in ps}
    return lambda name: lookup.get(name_key(name))


def build(entries):
    """entries: dicts with presbytery, reviewed (bool), on_map (bool), and
    lat/lon (None when the row has no usable coordinates)."""
    # Shapely is only needed here, so a missing install can't stop the main
    # congregation sync (the caller catches errors from this module).
    import shapely
    from shapely.geometry import Polygon, shape, mapping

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

    # Outlines are built from county borders, since presbyteries mostly
    # follow county lines (see the module docstring).
    keys = list(points)
    owner = [points[k].most_common(1)[0][0] for k in keys]
    weight = [sum(points[k].values()) for k in keys]
    with open(COUNTIES_PATH, encoding="utf-8") as f:
        counties = [shape(g) for g in json.load(f)["counties"].values()]
    counties = [shapely.transform(c, lambda xy: xy * [X_SCALE, 1]) for c in counties]
    county_tree = shapely.STRtree(counties)
    point_geoms = shapely.points(keys)
    point_tree = shapely.STRtree(point_geoms)

    # Which county each congregation is in (nearest, for a pin just offshore).
    in_county = defaultdict(list)
    for i, pt in enumerate(point_geoms):
        hits = county_tree.query(pt, predicate="intersects")
        ci = int(hits[0]) if len(hits) else int(county_tree.nearest(pt))
        in_county[ci].append(i)

    by_name = defaultdict(list)
    for ci, county in enumerate(counties):
        idx = in_county.get(ci)
        if not idx:
            # No congregations: goes to whoever's congregation is nearest.
            near = int(point_tree.nearest(county.representative_point()))
            by_name[owner[near]].append(county)
            continue
        votes = Counter()
        for i in idx:
            votes[owner[i]] += weight[i]
        top, n = votes.most_common(1)[0]
        if n >= SPLIT_SHARE * sum(votes.values()) or len(idx) < 2:
            by_name[top].append(county)
            continue
        # A county shared between presbyteries (a big metro county): split
        # just this county, giving each part to its nearest congregation.
        cells = shapely.voronoi_polygons(
            shapely.multipoints([keys[i] for i in idx]), extend_to=county.envelope.buffer(1), ordered=True)
        for cell, i in zip(cells.geoms, idx):
            piece = cell.intersection(county)
            if not piece.is_empty:
                by_name[owner[i]].append(piece)

    names = sorted(by_name)
    raw_areas = [shapely.union_all(by_name[n]).buffer(0) for n in names]

    synod_of = load_synods()
    unknown = sorted(n for n in counts if synod_of(n) is None)
    if unknown:
        print(f"WARNING: not in scripts/synods.json, so in no synod: {unknown}")

    # Synod outlines are their presbyteries' outlines joined, before
    # simplifying, so they don't pick up slivers along old borders.
    synod_parts = defaultdict(list)
    for n, a in zip(names, raw_areas):
        if synod_of(n):
            synod_parts[synod_of(n)].append(a)
    synod_names = sorted(synod_parts)
    synod_areas = [shapely.union_all(synod_parts[n]) for n in synod_names]

    def drop_specks(geom):
        # Tiny holes (gaps between simplified counties) would show as white
        # specks inside an outline: fill them.
        polys = getattr(geom, "geoms", [geom])
        kept = [Polygon(p.exterior, [r for r in p.interiors if Polygon(r).area > MIN_HOLE_AREA])
                for p in polys if p.geom_type == "Polygon"]
        return shapely.union_all(kept) if kept else geom

    def finish(areas):
        areas = [drop_specks(a) for a in areas]
        # Simplify a whole layer together so neighbours keep a shared border.
        areas = shapely.coverage_simplify(areas, 0.01)
        areas = [drop_specks(a) for a in areas]
        return [shapely.transform(a, lambda xy: xy / [X_SCALE, 1]) for a in areas]

    geometry = dict(zip(names, finish(raw_areas)))
    synod_geometry = dict(zip(synod_names, finish(synod_areas)))

    def rounded(coords):
        if isinstance(coords[0], (int, float)):
            return [round(coords[0], 3), round(coords[1], 3)]
        return [rounded(c) for c in coords]

    def geojson(geom):
        if geom is None or geom.is_empty:
            return None
        gj = mapping(geom)
        return {"type": gj["type"], "coordinates": rounded(gj["coordinates"])}

    features = []
    synod_counts = defaultdict(Counter)
    for name in sorted(counts):
        c = counts[name]
        synod = synod_of(name)
        if synod:
            synod_counts[synod].update({k: c[k] for k in ("total", "reviewed", "on_map")})
            synod_counts[synod]["presbyteries"] += 1
        features.append({
            "type": "Feature",
            "geometry": geojson(geometry.get(name)),
            "properties": {
                "name": name,
                "synod": synod,
                "total": c["total"],
                "reviewed": c["reviewed"],
                "on_map": c["on_map"],
                "spread_out": is_non_geographic(name),
            },
        })

    synod_features = [{
        "type": "Feature",
        "geometry": geojson(synod_geometry.get(name)),
        "properties": {
            "name": name,
            "total": c["total"],
            "reviewed": c["reviewed"],
            "on_map": c["on_map"],
            "presbyteries": c["presbyteries"],
        },
    } for name, c in sorted(synod_counts.items())]

    # No timestamp in the file: it only changes (and gets committed) when a
    # count or outline does. The page reads the date from Last-Modified.
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w", encoding="utf-8") as f:
        f.write('{"type":"FeatureCollection",')
        f.write(f'"no_presbytery":{unassigned},"synods":[\n')
        f.write(",\n".join(json.dumps(ft, separators=(",", ":")) for ft in synod_features))
        f.write('\n],"features":[\n')
        f.write(",\n".join(json.dumps(ft, separators=(",", ":")) for ft in features))
        f.write("\n]}\n")

    total = sum(c["total"] for c in counts.values())
    reviewed = sum(c["reviewed"] for c in counts.values())
    print(
        f"Wrote {len(features)} presbyteries in {len(synod_features)} synods to "
        f"{os.path.normpath(OUTPUT_PATH)}: {reviewed} of {total} congregations reviewed"
        f"{f', {unassigned} with no presbytery' if unassigned else ''}."
    )
    return features
