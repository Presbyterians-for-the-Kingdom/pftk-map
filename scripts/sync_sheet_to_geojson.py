#!/usr/bin/env python3
"""
Pulls congregation data from the private "Master" worksheet in an Excel
workbook stored on SharePoint/OneDrive (via Microsoft Graph) and rebuilds
data/PCUSA_Congregations.geojson, keeping ONLY the public-safe columns.

This reconciles the automated pipeline with the transform the mapping
chairman was running by hand against a downloaded copy of the workbook:
  - only congregations with lib_level 2 or 3 are published, plus any whose
    map_override cell is true (published without their rating; see below)
  - size is bucketed into XS/S/M/L/XL rather than published as a raw number
  - url is normalized (scheme forced to https, query/fragment stripped)
  - the public property set is church_name, lib_level, full_address, url,
    google_maps_url, size_bucket, affliate (NOT the broader set the pipeline
    used briefly before this reconciliation)

IMPORTANT: app.js currently reads address_line_1/city/state/zip, presbytery,
pastor, phone, email, and notes_public for its popups -- NONE of those exist
in this schema anymore. app.js needs a matching update (full_address,
lib_level, size_bucket, affliate) or popups will render blank for those
fields. This script intentionally does not touch app.js.

Security model: ALLOWED_COLUMNS is an allowlist, not a blocklist. Any column
that exists in the sheet but is NOT listed here is dropped silently. That
means a new column someone adds to the sheet later (another internal
tracking field, say) is private by default -- it has to be added to this
list on purpose before it will ever reach the public repo.

Required environment variables (set as GitHub Actions secrets):
  MS_TENANT_ID      -- Directory (tenant) ID from the Entra app registration
  MS_CLIENT_ID      -- Application (client) ID from the app registration
  MS_CLIENT_SECRET  -- client secret value
  MS_SITE_HOSTNAME  -- e.g. "yourorg.sharepoint.com"
  MS_SITE_PATH      -- e.g. "/sites/PFTK" (the site's path, not the file path)
  MS_FILE_PATH      -- path to the .xlsx file within that site's default
                        document library, e.g. "General/Congregation Data.xlsx"
Optional:
  WORKSHEET_NAME    -- worksheet/tab to read from (default: "Master")

The Entra app needs the Microsoft Graph *application* permission
"Sites.Selected", with admin consent granted, and then must be explicitly
granted "read" access to this one SharePoint site.
"""

import json
import os
import re
import sys
from collections import Counter
from urllib.parse import urlparse, urlunparse

import requests
import msal

import check_links

# --- Config -----------------------------------------------------------

# Chairman's narrower set, per explicit sign-off. NOTE this does NOT match
# what app.js currently reads -- see the module docstring above.
ALLOWED_COLUMNS = [
    "church_name",
    "lib_level",
    "full_address",
    "url",
    "google_maps_url",
    # size_bucket and affliate are computed/renamed below, not read directly
    # off the row via this list -- see build_properties().
]

# Columns the sheet is expected to have but that must NEVER be published,
# regardless of which curated view is in use. Not used for filtering (the
# allowlist above already excludes them) -- listed here so the intent is
# explicit and this fails loudly if one of them ever shows up in
# ALLOWED_COLUMNS by mistake.
FORBIDDEN_COLUMNS = [
    "notes_private",
    "confidence",
    "date_of_review",
    "responsible",
    "removed",
    "orgs",
    "pftk",
]

# Only congregations with lib_level in this set are published at all...
PUBLISHED_LIB_LEVELS = {3, 2}

# ...unless their map_override cell (column AB) is true: PftK has chosen to
# include them anyway, e.g. where there are few other churches nearby. Their
# rating is NOT published (lib_level is written as null) and they're flagged
# with OVERRIDE_OUTPUT_KEY so the map shows them as "Included by PftK".
# Used only for the counts in data/presbytery_coverage.geojson (see
# presbytery_coverage.py); the presbytery itself is not published per church.
PRESBYTERY_COLUMN_CANDIDATES = ["presbytery"]
# Congregations whose status says "closed" are left out of the coverage
# totals (coverage.html only; the map itself doesn't use this column).
STATUS_COLUMN_CANDIDATES = ["status"]

OVERRIDE_COLUMN_CANDIDATES = ["map_override", "map override", "override"]
OVERRIDE_OUTPUT_KEY = "included"

SIZE_BUCKET_BINS = [0, 40, 100, 300, 800, 100000]  # right-open: [a, b)
SIZE_BUCKET_LABELS = ["XS", "S", "M", "L", "XL"]

# The chairman's script read this from a column literally spelled "affliate"
# (missing the 'i') -- checking both spellings here so we don't have to bet
# on which one the real sheet (column AA) actually uses.
AFFILIATE_COLUMN_CANDIDATES = ["affliate", "affiliate"]
AFFILIATE_OUTPUT_KEY = "affiliate"

LAT_COLUMN_CANDIDATES = ["latitude", "lat"]
LON_COLUMN_CANDIDATES = ["longitude", "lon", "lng"]
# Fallback: a single WKT-style column, e.g. "POINT (-81.79 36.63)" (lon lat),
# which is how the sheet stores coordinates today. A literal placeholder
# like "(POINT: None  None)" simply won't match this pattern and falls
# through to "no coordinates found", same as a blank cell.
GEO_COLUMN_CANDIDATES = ["geolocation", "geo_location", "location"]
WKT_POINT_RE = re.compile(r"POINT\s*\(\s*(-?\d+\.?\d*)\s+(-?\d+\.?\d*)\s*\)", re.IGNORECASE)

OUTPUT_PATH = "data/PCUSA_Congregations.geojson"

GRAPH_ROOT = "https://graph.microsoft.com/v1.0"
SCOPES = ["https://graph.microsoft.com/.default"]


def has_value(value):
    """True if a sheet cell holds anything, 0 included."""
    return value is not None and str(value).strip() != ""


def get_token():
    app = msal.ConfidentialClientApplication(
        client_id=os.environ["MS_CLIENT_ID"],
        client_credential=os.environ["MS_CLIENT_SECRET"],
        authority=f"https://login.microsoftonline.com/{os.environ['MS_TENANT_ID']}",
    )
    result = app.acquire_token_for_client(scopes=SCOPES)
    if "access_token" not in result:
        print(f"Failed to get token: {result.get('error_description', result)}", file=sys.stderr)
        sys.exit(1)
    return result["access_token"]


def graph_get(url, token):
    resp = requests.get(url, headers={"Authorization": f"Bearer {token}"})
    if not resp.ok:
        print(f"Graph request failed ({resp.status_code}): {resp.text}", file=sys.stderr)
        sys.exit(1)
    return resp.json()


def get_site_id(token):
    hostname = os.environ["MS_SITE_HOSTNAME"]
    site_path = os.environ["MS_SITE_PATH"]
    url = f"{GRAPH_ROOT}/sites/{hostname}:{site_path}"
    data = graph_get(url, token)
    return data["id"]


def get_used_range(token, site_id, file_path, worksheet_name):
    url = (
        f"{GRAPH_ROOT}/sites/{site_id}/drive/root:/{file_path}:"
        f"/workbook/worksheets('{worksheet_name}')/usedRange(valuesOnly=true)"
    )
    data = graph_get(url, token)
    return data["values"]  # 2D array; first row is headers


def find_column(headers, candidates):
    lower = {h.strip().lower(): h for h in headers if isinstance(h, str)}
    for c in candidates:
        if c in lower:
            return lower[c]
    return None


def clean_url(value):
    """Mirrors the chairman's clean_url(): force https, strip query/fragment,
    drop a bare "/" path. Non-URL-looking strings pass through unchanged."""
    if value is None:
        return ""
    s = str(value).strip()
    if not s:
        return ""
    p = urlparse(s)
    if not p.netloc:
        return s
    path = p.path if p.path != "/" else ""
    return urlunparse((p.scheme or "https", p.netloc, path, "", "", ""))


def bucket_size(raw_size):
    """Mirrors the chairman's pd.cut(bins=SIZE_BUCKET_BINS, right=False):
    values <= 0, non-numeric, or >= the top bin edge come back as None."""
    try:
        s = float(raw_size)
    except (TypeError, ValueError):
        return None
    if s <= 0:
        return None
    for i in range(len(SIZE_BUCKET_BINS) - 1):
        if SIZE_BUCKET_BINS[i] <= s < SIZE_BUCKET_BINS[i + 1]:
            return SIZE_BUCKET_LABELS[i]
    return None


def parse_lib_level(value):
    """Returns an int if value cleanly represents one of the published
    levels' underlying numeric type, else None."""
    if value is None or value == "":
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    if f != int(f):
        return None
    return int(f)


def is_true(value):
    """Excel TRUE/FALSE arrive from Graph as booleans; also accept the usual
    typed spellings. Anything else, including blank, is false."""
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return value == 1
    return str(value or "").strip().lower() in {"true", "yes", "y", "x", "1"}


def build_properties(row, affiliate_col):
    properties = {}
    for col in ALLOWED_COLUMNS:
        value = row.get(col, "")
        properties[col] = value if value not in ("", None) else None

    properties["url"] = clean_url(row.get("url")) or None
    properties["size_bucket"] = bucket_size(row.get("size"))
    properties[AFFILIATE_OUTPUT_KEY] = (row.get(affiliate_col) or None) if affiliate_col else None

    return properties


def main():
    overlap = set(ALLOWED_COLUMNS) & set(FORBIDDEN_COLUMNS)
    if overlap:
        print(f"REFUSING TO RUN: {overlap} listed as both allowed and forbidden.", file=sys.stderr)
        sys.exit(1)

    worksheet_name = os.environ.get("WORKSHEET_NAME", "Master")
    file_path = os.environ["MS_FILE_PATH"]

    token = get_token()
    site_id = get_site_id(token)
    values = get_used_range(token, site_id, file_path, worksheet_name)

    if not values or len(values) < 2:
        print("No data rows returned from the sheet -- refusing to overwrite existing file.", file=sys.stderr)
        sys.exit(1)

    headers = values[0]
    data_rows = values[1:]
    rows = []
    for raw_row in data_rows:
        padded = list(raw_row) + [None] * (len(headers) - len(raw_row))
        rows.append(dict(zip(headers, padded)))

    lat_col = find_column(headers, LAT_COLUMN_CANDIDATES)
    lon_col = find_column(headers, LON_COLUMN_CANDIDATES)
    geo_col = find_column(headers, GEO_COLUMN_CANDIDATES)

    if not (lat_col and lon_col) and not geo_col:
        print(
            f"Could not find latitude/longitude columns, nor a WKT geolocation "
            f"column, among headers: {headers}",
            file=sys.stderr,
        )
        sys.exit(1)

    affiliate_col = find_column(headers, AFFILIATE_COLUMN_CANDIDATES)
    if not affiliate_col:
        print(
            f"WARNING: no column matching {AFFILIATE_COLUMN_CANDIDATES} found in "
            f"headers -- '{AFFILIATE_OUTPUT_KEY}' will be null for every feature. "
            f"Headers seen: {headers}",
            file=sys.stderr,
        )

    override_col = find_column(headers, OVERRIDE_COLUMN_CANDIDATES)
    if not override_col:
        print(
            f"WARNING: no column matching {OVERRIDE_COLUMN_CANDIDATES} found -- "
            f"only lib_level {sorted(PUBLISHED_LIB_LEVELS)} will be published.",
            file=sys.stderr,
        )

    presbytery_col = find_column(headers, PRESBYTERY_COLUMN_CANDIDATES)
    status_col = find_column(headers, STATUS_COLUMN_CANDIDATES)
    if presbytery_col and not status_col:
        print(
            f"WARNING: no column matching {STATUS_COLUMN_CANDIDATES} found -- "
            f"closed congregations will still count in the coverage totals.",
            file=sys.stderr,
        )
    skipped_closed = 0
    status_values = Counter()
    if not presbytery_col:
        print(
            f"WARNING: no column matching {PRESBYTERY_COLUMN_CANDIDATES} found -- "
            f"the presbytery coverage file will not be rebuilt.",
            file=sys.stderr,
        )

    features = []
    coverage_entries = []
    included_by_override = 0
    skipped_no_coords = 0
    skipped_no_name = 0
    skipped_lib_level = 0

    for i, row in enumerate(rows):
        lat = lon = None

        if lat_col and lon_col:
            try:
                lat = float(row[lat_col])
                lon = float(row[lon_col])
            except (TypeError, ValueError):
                lat = lon = None

        if (lat is None or lon is None) and geo_col:
            m = WKT_POINT_RE.search(str(row.get(geo_col) or ""))
            if m:
                lon, lat = float(m.group(1)), float(m.group(2))

        if lat is not None and lon is not None and not (-90 <= lat <= 90 and -180 <= lon <= 180):
            lat = lon = None

        church_name = str(row.get("church_name") or "").strip()
        coverage = None
        status = str(row.get(status_col) or "").strip() if status_col else ""
        status_values[status or "(blank)"] += 1
        closed = "closed" in status.lower()
        if closed:
            skipped_closed += 1
        if church_name and presbytery_col and not closed:
            # Counted for coverage.html whether or not it's on the map.
            coverage = {
                "presbytery": row.get(presbytery_col),
                # Reviewed: any rating (0 included, so not a plain truth
                # test), or a review date with no rating yet.
                "reviewed": has_value(row.get("lib_level")) or has_value(row.get("date_of_review")),
                "on_map": False,
                "lat": lat,
                "lon": lon,
            }
            coverage_entries.append(coverage)

        if lat is None or lon is None:
            skipped_no_coords += 1
            continue

        if not church_name:
            skipped_no_name += 1
            continue

        lib_level = parse_lib_level(row.get("lib_level"))
        overridden = lib_level not in PUBLISHED_LIB_LEVELS and override_col and is_true(row.get(override_col))
        if lib_level not in PUBLISHED_LIB_LEVELS and not overridden:
            skipped_lib_level += 1
            continue

        properties = build_properties(row, affiliate_col)
        if overridden:
            # Keep the unpublished rating private.
            properties["lib_level"] = None
            properties[OVERRIDE_OUTPUT_KEY] = True
            included_by_override += 1
        else:
            properties["lib_level"] = lib_level

        if coverage:
            coverage["on_map"] = True
        features.append({
            "id": str(i),
            "type": "Feature",
            # 6 decimals is about 10 cm, far finer than a pin needs.
            "geometry": {"type": "Point", "coordinates": [round(lon, 6), round(lat, 6)]},
            "properties": properties,
        })

    # Links the weekly check found to be gambling, porn or dead stay hidden.
    # Ones that are no longer in the sheet have been corrected, so forget them.
    link_status = check_links.load_status()
    still_used = check_links.hide_links(features, link_status)
    corrected = set(link_status["hidden"]) - still_used - set(link_status["always_show"])
    if corrected:
        for url in corrected:
            del link_status["hidden"][url]
        check_links.save_status(link_status)
    print(f"Hid {len(still_used)} bad website links; {len(corrected)} have been corrected in the sheet.")

    # Compact, one feature per line: about half the size of indented JSON,
    # and a change to one church is still a one-line diff.
    os.makedirs(os.path.dirname(OUTPUT_PATH), exist_ok=True)
    with open(OUTPUT_PATH, "w") as f:
        f.write('{"type":"FeatureCollection","features":[\n')
        f.write(",\n".join(json.dumps(feat, separators=(",", ":")) for feat in features))
        f.write("\n]}\n")

    print(
        f"Wrote {len(features)} features to {OUTPUT_PATH}, "
        f"{included_by_override} of them included by {override_col or 'map_override'} "
        f"({skipped_no_coords} skipped for missing/invalid coordinates, "
        f"{skipped_no_name} skipped for missing church_name, "
        f"{skipped_lib_level} skipped for lib_level not in {sorted(PUBLISHED_LIB_LEVELS)})."
    )

    # Counts-only summary for coverage.html. Separate and non-fatal: if it
    # fails, the congregation file above is still written and committed.
    if presbytery_col:
        try:
            import presbytery_coverage
            if status_col:
                # Counts per status value (no church names), so the log shows
                # which values exist and which were treated as closed.
                print("Coverage: status values: " + ", ".join(
                    f"{v!r} {n}" for v, n in status_values.most_common()))
            if skipped_closed:
                print(f"Coverage: left out {skipped_closed} congregations whose status says closed.")
            presbytery_coverage.build(coverage_entries)
        except Exception as exc:  # noqa: BLE001
            print(f"WARNING: presbytery coverage not rebuilt: {exc!r}", file=sys.stderr)


if __name__ == "__main__":
    main()
