from __future__ import annotations

import datetime as dt
from urllib.parse import unquote

import pytest

import search
from search import IndexRange, Variable


class FakeGranule(dict):
    size = 1234.56

    def data_links(self, access: str) -> list[str]:
        return [f"{'s3' if access == 'direct' else 'https'}://example/granule.nc4"]


@pytest.fixture
def variables() -> dict[str, Variable]:
    sizes = {"time": 8, "lev": 42, "lat": 361, "lon": 576}
    out = {name: Variable(name, name, "", {name: n}) for name, n in sizes.items()}
    out["T"] = Variable("T", "air_temperature", "K", dict(sizes))
    out["PS"] = Variable("PS", "surface_pressure", "Pa", {d: sizes[d] for d in ("time", "lat", "lon")})
    return out


@pytest.fixture
def granule() -> FakeGranule:
    return FakeGranule(
        meta={"native-id": "GES_DISC:MERRA2_400.inst3_3d_asm_Np.20200101.nc4", "concept-id": "G1-GES_DISC"},
        umm={
            "TemporalExtent": {
                "RangeDateTime": {
                    "BeginningDateTime": "2020-01-01T00:00:00.000Z",
                    "EndingDateTime": "2020-01-01T23:59:59.000Z",
                }
            },
            "RelatedUrls": [
                {"Subtype": "USER'S GUIDE", "URL": "https://example/guide"},
                {"Subtype": "OPENDAP DATA", "URL": "https://example/opendap/granule.nc4"},
            ],
        },
    )


def test_index_range() -> None:
    r = IndexRange(3, 7)
    assert r.size == 5
    assert str(r) == "[3:1:7]"


def test_variable_is_coordinate(variables: dict[str, Variable]) -> None:
    assert variables["lon"].is_coordinate
    assert not variables["T"].is_coordinate


def test_axis_range_snaps_inward() -> None:
    assert search.axis_range(-10, 10, search.LON0, search.DLON, 576, "longitude") == IndexRange(272, 304)
    assert search.axis_range(20.1, 29.9, search.LAT0, search.DLAT, 361, "latitude") == IndexRange(221, 239)


def test_axis_range_clamps_to_grid() -> None:
    assert search.axis_range(-500, 500, search.LAT0, search.DLAT, 361, "latitude") == IndexRange(0, 360)


@pytest.mark.parametrize(("lo", "hi"), [(10, -10), (0.1, 0.2)])
def test_axis_range_rejects_bad_bounds(lo: float, hi: float) -> None:
    with pytest.raises(SystemExit, match="--bbox"):
        search.axis_range(lo, hi, search.LON0, search.DLON, 576, "longitude")


def test_build_subset_fields_only(variables: dict[str, Variable]) -> None:
    constraint, summary = search.build_subset(variables, ["PS"], None)
    assert constraint == "/PS;/time;/lat;/lon"
    assert summary == {"fields": ["PS"], "approx_uncompressed_mb": round(8 * 361 * 576 * 4 / 1e6, 1)}


def test_build_subset_fields_and_bbox(variables: dict[str, Variable]) -> None:
    constraint, summary = search.build_subset(variables, ["T"], [-10, 20, 10, 30])
    assert constraint == "/T[][][220:1:240][272:1:304];/time;/lev;/lat[220:1:240];/lon[272:1:304]"
    assert summary["fields"] == ["T"]
    assert summary["shape"] == {"lon": 33, "lat": 21}
    assert summary["bbox_snapped"] == [-10.0, 20.0, 10.0, 30.0]
    assert summary["index_ranges"] == {"lon": {"start": 272, "stop": 304}, "lat": {"start": 220, "stop": 240}}
    assert summary["approx_uncompressed_mb"] == round(8 * 42 * 21 * 33 * 4 / 1e6, 1)


def test_build_subset_defaults_to_all_data_fields(variables: dict[str, Variable]) -> None:
    _, summary = search.build_subset(variables, [], [-10, 20, 10, 30])
    assert summary["fields"] == ["T", "PS"]


def test_build_subset_unknown_field(variables: dict[str, Variable]) -> None:
    with pytest.raises(SystemExit, match=r"unknown field\(s\): NOPE\nvalid fields: PS, T"):
        search.build_subset(variables, ["NOPE"], None)


def test_opendap_url(granule: FakeGranule) -> None:
    assert search.opendap_url(granule) == "https://example/opendap/granule.nc4"
    assert search.opendap_url(FakeGranule(umm={})) is None


def test_describe_granule(granule: FakeGranule) -> None:
    info = search.describe_granule(granule, None)
    assert info == {
        "name": "MERRA2_400.inst3_3d_asm_Np.20200101.nc4",
        "concept_id": "G1-GES_DISC",
        "start": "2020-01-01T00:00:00.000Z",
        "end": "2020-01-01T23:59:59.000Z",
        "size_mb": 1234.6,
        "https": ["https://example/granule.nc4"],
        "s3": ["s3://example/granule.nc4"],
        "opendap": "https://example/opendap/granule.nc4",
    }


def test_describe_granule_subset_url(granule: FakeGranule) -> None:
    constraint = "/T[][][220:1:240][272:1:304];/lat[220:1:240]"
    url = search.describe_granule(granule, constraint)["opendap_subset"]
    prefix = "https://example/opendap/granule.nc4.dap.nc4?dap4.ce="
    assert url.startswith(prefix)
    encoded = url.removeprefix(prefix)
    assert "[" not in encoded and "]" not in encoded
    assert unquote(encoded) == constraint


def test_fetch_collections_filters_and_sorts(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = [
        {"umm": {"ShortName": "M2T1NXSLV", "Version": "5.12.4", "EntryTitle": " tavg1_2d_slv_Nx "}},
        {"umm": {"ShortName": "M2I3NPASM", "Version": "5.12.4", "EntryTitle": "inst3_3d_asm_Np"}},
        {"umm": {"ShortName": "M2I3NVASM", "Version": "5.12.4", "EntryTitle": "inst3_3d_asm_Nv"}},
    ]
    monkeypatch.setattr(search.earthaccess, "search_datasets", lambda **kwargs: fake)
    assert [c["short_name"] for c in search.fetch_collections("")] == ["M2I3NPASM", "M2I3NVASM", "M2T1NXSLV"]
    assert [c["short_name"] for c in search.fetch_collections("INST3_3D")] == ["M2I3NPASM", "M2I3NVASM"]
    assert search.fetch_collections("m2t1")[0]["title"] == "tavg1_2d_slv_Nx"


def test_parse_args(monkeypatch: pytest.MonkeyPatch) -> None:
    argv = ["search.py", "2020-01-01", "--fields", "T, U,,V", "--bbox", "-10", "20", "10", "30"]
    monkeypatch.setattr("sys.argv", argv)
    args = search.parse_args()
    assert args.date == dt.date(2020, 1, 1)
    assert args.fields == ["T", "U", "V"]
    assert args.bbox == [-10.0, 20.0, 10.0, 30.0]


def test_parse_args_date_optional_when_listing(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["search.py", "--list-collections"])
    assert search.parse_args().list_collections == ""


def test_parse_args_requires_date(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("sys.argv", ["search.py"])
    with pytest.raises(SystemExit):
        search.parse_args()
