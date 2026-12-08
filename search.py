"""Search NASA CMR for a day or date range of MERRA-2 inst3_3d_asm_Np (M2I3NPASM).

Searching needs no Earthdata login. With --fields and/or --bbox the script
also builds the OPeNDAP subset URL that a download step can fetch.
"""

from __future__ import annotations

import argparse
import datetime as dt
import json
import math
import sys
from dataclasses import asdict, dataclass
from urllib.parse import quote

import earthaccess
import requests

SHORT_NAME = "M2I3NPASM"
VERSION = "5.12.4"
PROJECT = "MERRA-2"
MANIFEST_SCHEMA = 1
CMR_VARIABLES_URL = "https://cmr.earthdata.nasa.gov/search/variables.umm_json"

# MERRA-2 grid: cell-centred, lon = LON0 + i * DLON, lat = LAT0 + j * DLAT
LON0, DLON = -180.0, 0.625
LAT0, DLAT = -90.0, 0.5
BYTES_PER_VALUE = 4


@dataclass
class Variable:
    name: str
    long_name: str
    units: str
    dims: dict[str, int]

    @property
    def is_coordinate(self) -> bool:
        return list(self.dims) == [self.name]


@dataclass
class IndexRange:
    start: int
    stop: int

    @property
    def size(self) -> int:
        return self.stop - self.start + 1

    def __str__(self) -> str:
        return f"[{self.start}:1:{self.stop}]"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("date", nargs="?", type=dt.date.fromisoformat, help="day to search, YYYY-MM-DD")
    parser.add_argument(
        "end_date",
        nargs="?",
        type=dt.date.fromisoformat,
        help="last day of an inclusive date range, YYYY-MM-DD; omit to search a single day",
    )
    parser.add_argument(
        "--fields",
        type=lambda s: [f.strip() for f in s.split(",") if f.strip()],
        default=[],
        help="comma-separated variable names to subset, e.g. T,U,V",
    )
    parser.add_argument(
        "--bbox",
        type=float,
        nargs=4,
        metavar=("WEST", "SOUTH", "EAST", "NORTH"),
        help="region subset in degrees, longitudes in [-180, 180]",
    )
    parser.add_argument("--list-fields", action="store_true", help="list the collection's variables and exit")
    parser.add_argument(
        "--list-collections",
        nargs="?",
        const="",
        metavar="FILTER",
        help=f"list {PROJECT} collections (short name, version, title) and exit; "
        "FILTER keeps those whose short name or title contains it, e.g. inst3_3d",
    )
    parser.add_argument("--json", action="store_true", help="print results as JSON")
    args = parser.parse_args()
    if args.date is None and args.list_collections is None and not args.list_fields:
        parser.error("a date is required unless --list-collections or --list-fields is given")
    if args.date and args.end_date and args.end_date < args.date:
        parser.error(f"end date {args.end_date} is before start date {args.date}")
    return args


def fetch_collections(text_filter: str) -> list[dict[str, str]]:
    needle = text_filter.lower()
    collections = [
        {"short_name": c["umm"]["ShortName"], "version": c["umm"]["Version"], "title": c["umm"]["EntryTitle"].strip()}
        for c in earthaccess.search_datasets(project=PROJECT)
    ]
    return sorted(
        (c for c in collections if needle in c["short_name"].lower() or needle in c["title"].lower()),
        key=lambda c: (c["short_name"], c["version"]),
    )


def fetch_variables() -> dict[str, Variable]:
    collections = earthaccess.search_datasets(short_name=SHORT_NAME, version=VERSION)
    if not collections:
        sys.exit(f"collection {SHORT_NAME} v{VERSION} not found in CMR")
    concept_ids = collections[0]["meta"].get("associations", {}).get("variables", [])
    response = requests.get(
        CMR_VARIABLES_URL,
        params={"concept_id[]": concept_ids, "page_size": 200},
        timeout=60,
    )
    response.raise_for_status()
    variables = {}
    for item in response.json()["items"]:
        umm = item["umm"]
        variables[umm["Name"]] = Variable(
            name=umm["Name"],
            long_name=umm.get("LongName", ""),
            units=umm.get("Units", ""),
            dims={d["Name"]: d["Size"] for d in umm.get("Dimensions", [])},
        )
    return variables


def axis_range(lo: float, hi: float, origin: float, step: float, size: int, name: str) -> IndexRange:
    """Indices of the grid points lying within [lo, hi]."""
    if lo > hi:
        sys.exit(f"--bbox: {name} bounds are reversed ({lo} > {hi}); antimeridian-crossing boxes are not supported")
    eps = 1e-9
    start = max(0, math.ceil((lo - origin) / step - eps))
    stop = min(size - 1, math.floor((hi - origin) / step + eps))
    if start > stop:
        sys.exit(f"--bbox: no {name} grid points between {lo} and {hi}")
    return IndexRange(start, stop)


def build_subset(
    variables: dict[str, Variable], fields: list[str], bbox: list[float] | None
) -> tuple[str, dict[str, object]]:
    """Return the DAP4 constraint expression and a summary of the subset."""
    unknown = [f for f in fields if f not in variables]
    if unknown:
        valid = ", ".join(sorted(v.name for v in variables.values() if not v.is_coordinate))
        sys.exit(f"unknown field(s): {', '.join(unknown)}\nvalid fields: {valid}")
    selected = [variables[f] for f in fields] or [v for v in variables.values() if not v.is_coordinate]

    ranges: dict[str, IndexRange] = {}
    if bbox:
        west, south, east, north = bbox
        ranges["lon"] = axis_range(west, east, LON0, DLON, variables["lon"].dims["lon"], "longitude")
        ranges["lat"] = axis_range(south, north, LAT0, DLAT, variables["lat"].dims["lat"], "latitude")

    terms = []
    n_values = 0
    for var in selected:
        slices = "".join(str(ranges[d]) if d in ranges else "[]" for d in var.dims) if ranges else ""
        terms.append(f"/{var.name}{slices}")
        n_values += math.prod(ranges[d].size if d in ranges else n for d, n in var.dims.items())
    coords = dict.fromkeys(d for var in selected for d in var.dims)
    for dim in coords:
        terms.append(f"/{dim}{ranges[dim]}" if dim in ranges else f"/{dim}")

    summary: dict[str, object] = {
        "fields": [v.name for v in selected],
        "approx_uncompressed_mb": round(n_values * BYTES_PER_VALUE / 1e6, 1),
    }
    if bbox:
        lon, lat = ranges["lon"], ranges["lat"]
        summary["bbox_requested"] = bbox
        summary["bbox_snapped"] = [
            LON0 + lon.start * DLON,
            LAT0 + lat.start * DLAT,
            LON0 + lon.stop * DLON,
            LAT0 + lat.stop * DLAT,
        ]
        summary["index_ranges"] = {name: asdict(r) for name, r in ranges.items()}
        summary["shape"] = {name: r.size for name, r in ranges.items()}
    return ";".join(terms), summary


def opendap_url(granule: earthaccess.DataGranule) -> str | None:
    for related in granule["umm"].get("RelatedUrls", []):
        if related.get("Subtype") == "OPENDAP DATA":
            return related["URL"]
    return None


def describe_granule(granule: earthaccess.DataGranule, constraint: str | None) -> dict[str, object]:
    temporal = granule["umm"]["TemporalExtent"]["RangeDateTime"]
    base = opendap_url(granule)
    info: dict[str, object] = {
        "name": granule["meta"]["native-id"].split(":", 1)[-1],
        "concept_id": granule["meta"]["concept-id"],
        "start": temporal["BeginningDateTime"],
        "end": temporal["EndingDateTime"],
        "size_mb": round(granule.size, 1),
        "https": granule.data_links(access="external"),
        "s3": granule.data_links(access="direct"),
        "opendap": base,
    }
    if constraint and base:
        info["opendap_subset"] = f"{base}.dap.nc4?dap4.ce={quote(constraint, safe='/;:')}"
    return info


def print_fields(variables: dict[str, Variable]) -> None:
    for var in sorted(variables.values(), key=lambda v: (v.is_coordinate, len(v.dims), v.name)):
        dims = ", ".join(f"{d}={n}" for d, n in var.dims.items())
        print(f"{var.name:<6} {var.long_name:<38} {var.units:<16} ({dims})")


def print_collections(collections: list[dict[str, str]]) -> None:
    for c in collections:
        marker = "*" if (c["short_name"], c["version"]) == (SHORT_NAME, VERSION) else " "
        print(f"{marker} {c['short_name']:<12} {c['version']:<8} {c['title']}")
    print(f"\n{len(collections)} {PROJECT} collection(s); * marks the one this script searches")


def print_report(granules: list[dict[str, object]], subset: dict[str, object] | None) -> None:
    for g in granules:
        print(f"{g['name']}  ({g['size_mb']} MB)")
        print(f"  time     {g['start']} -> {g['end']}")
        for label in ("https", "s3"):
            for link in g[label]:
                print(f"  {label:<8} {link}")
        print(f"  opendap  {g['opendap']}")
        if "opendap_subset" in g:
            print(f"  subset   {g['opendap_subset']}")
    if subset:
        print("\nsubset")
        print(f"  fields   {', '.join(subset['fields'])}")
        if "bbox_snapped" in subset:
            west, south, east, north = subset["bbox_snapped"]
            shape = subset["shape"]
            print(f"  region   lon {west} to {east} ({shape['lon']} pts), lat {south} to {north} ({shape['lat']} pts)")
        print(f"  size     ~{subset['approx_uncompressed_mb']} MB uncompressed per granule")


def main() -> None:
    args = parse_args()
    if args.list_collections is not None:
        collections = fetch_collections(args.list_collections)
        if args.json:
            print(json.dumps(collections, indent=2))
        else:
            print_collections(collections)
        return

    wants_subset = bool(args.fields or args.bbox)

    variables = fetch_variables() if (wants_subset or args.list_fields) else {}
    if args.list_fields:
        print_fields(variables)
        return

    constraint, subset = build_subset(variables, args.fields, args.bbox) if wants_subset else (None, None)

    start = args.date.isoformat()
    end = (args.end_date or args.date).isoformat()
    results = earthaccess.search_data(
        short_name=SHORT_NAME,
        version=VERSION,
        temporal=(f"{start}T00:00:00", f"{end}T23:59:59"),
    )
    if not results:
        span = start if start == end else f"{start} to {end}"
        sys.exit(f"no {SHORT_NAME} granules found for {span}")
    granules = sorted((describe_granule(g, constraint) for g in results), key=lambda g: g["start"])

    if args.json:
        payload = {
            "schema": MANIFEST_SCHEMA,
            "short_name": SHORT_NAME,
            "version": VERSION,
            "start_date": start,
            "end_date": end,
            "granules": granules,
            "subset": subset,
        }
        print(json.dumps(payload, indent=2))
    else:
        print_report(granules, subset)


if __name__ == "__main__":
    main()
