from __future__ import annotations

from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

from vzc.cmr import _opendap as opendap
from vzc.cmr._discover import (
    ShortNamesCSVError,
    build_collection_rows,
    collection_row_from_umm,
    discover,
    discover_short_names,
    fetch_short_name_dicts,
    read_short_names_csv,
)
from vzc.state._io import load_state


@pytest.fixture(autouse=True)
def _stub_opendap_service_ids(monkeypatch):
    """Stub the CMR services lookup so discover tests don't hit the network."""
    opendap.cloud_opendap_service_ids.cache_clear()
    monkeypatch.setattr(
        "vzc.cmr._discover.cloud_opendap_service_ids",
        lambda: frozenset({"S-OPENDAP"}),
    )
    yield
    opendap.cloud_opendap_service_ids.cache_clear()


def _build_umm(
    concept_id: str = "C-PODAAC",
    *,
    provider: str = "PODAAC",
    file_dist_format: str | None = "NetCDF-4",
    file_arch_format: str | None = None,
    processing_level: str | None = "L3",
    with_temporal: bool = True,
) -> dict[str, Any]:
    """Build a minimal UMM-C dict for ``collection_row_from_umm`` tests."""
    archive: dict[str, Any] = {}
    if file_dist_format is not None:
        archive["FileDistributionInformation"] = [{"Format": file_dist_format}]
    if file_arch_format is not None:
        archive["FileArchiveInformation"] = [{"Format": file_arch_format}]

    umm_inner: dict[str, Any] = {
        "ShortName": "FOO",
        "Version": "1",
        "DataCenters": [{"ShortName": provider}],
        "ArchiveAndDistributionInformation": archive,
    }
    if processing_level is not None:
        umm_inner["ProcessingLevel"] = {"Id": processing_level}
    if with_temporal:
        umm_inner["TemporalExtents"] = [
            {
                "RangeDateTimes": [
                    {
                        "BeginningDateTime": "2020-01-01T00:00:00Z",
                        "EndingDateTime": "2024-01-01T00:00:00Z",
                    }
                ]
            }
        ]

    return {
        "meta": {"concept-id": concept_id, "provider-id": provider},
        "umm": umm_inner,
    }


def test_collection_row_from_umm_extracts_basic_fields():
    """Top-level identity, format classification, and parsed temporal extent."""
    umm = _build_umm("C123-PODAAC", file_dist_format="NetCDF-4")
    row = collection_row_from_umm(umm)
    assert row.concept_id == "C123-PODAAC"
    assert row.short_name == "FOO"
    assert row.version == "1"
    assert row.daac == "PODAAC"
    assert row.format_family == "NetCDF4"
    assert row.skip_reason is None
    assert row.time_start is not None
    assert row.time_start.startswith("2020-01-01")


def test_collection_row_from_umm_includes_full_blob():
    umm = _build_umm("C-BLOB-PODAAC", file_dist_format="NetCDF-4")
    row = collection_row_from_umm(umm)
    assert row.umm_json == umm
    assert row.umm_json["meta"]["concept-id"] == "C-BLOB-PODAAC"
    assert row.umm_json["umm"]["ShortName"] == "FOO"


@pytest.mark.parametrize(
    "umm_kwargs, expected_format_family, expected_format_declared, expected_skip_reason",
    [
        (dict(file_dist_format="NetCDF-4"), "NetCDF4", "NetCDF-4", None),
        (dict(file_dist_format="PDF"), None, "PDF", "non_array_format"),
        (
            dict(file_dist_format=None, file_arch_format="NetCDF-4"),
            "NetCDF4",
            "NetCDF-4",
            None,
        ),
        (dict(file_dist_format=None), None, None, "format_unknown"),
        (
            dict(file_dist_format="NetCDF-4", processing_level="L1B"),
            "NetCDF4",
            "NetCDF-4",
            None,
        ),
        (
            dict(file_dist_format=None, processing_level="0"),
            None,
            None,
            "format_unknown",
        ),
        (
            dict(file_dist_format="PDF", processing_level=None),
            None,
            "PDF",
            "non_array_format",
        ),
    ],
)
def test_collection_row_from_umm_classification(
    umm_kwargs: dict[str, Any],
    expected_format_family: str | None,
    expected_format_declared: str | None,
    expected_skip_reason: str | None,
):
    row = collection_row_from_umm(_build_umm(**umm_kwargs))
    assert row.format_family == expected_format_family
    assert row.format_declared == expected_format_declared
    assert row.skip_reason == expected_skip_reason


def test_build_collection_rows_applies_score_map():
    rows = build_collection_rows(
        [
            _build_umm("C1-PODAAC", file_dist_format="NetCDF-4"),
            _build_umm("C2-PODAAC", file_dist_format="NetCDF-4"),
        ],
        score_map={"C1-PODAAC": (1, 999), "C2-PODAAC": (2, 500)},
    )
    pairs = sorted(((r.concept_id, r.popularity_rank, r.usage_score) for r in rows))
    assert pairs == [("C1-PODAAC", 1, 999), ("C2-PODAAC", 2, 500)]


def test_build_collection_rows_without_score_map_leaves_rank_null():
    rows = build_collection_rows([_build_umm("C-X", file_dist_format="NetCDF-4")])
    assert rows[0].popularity_rank is None


def test_discover_uses_earthaccess(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake_results = [
        _build_umm("C1-PODAAC", file_dist_format="NetCDF-4"),
        _build_umm("C2-PODAAC", file_dist_format="PDF"),
    ]

    class FakeColl:
        def __init__(self, d):
            self.render_dict = d

    fake_search = MagicMock(return_value=[FakeColl(d) for d in fake_results])
    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake_search)
    discover(limit=100)

    state = load_state(tmp_path / "output" / "state.json")
    pairs = sorted(
        (c.concept_id, c.format_family, c.skip_reason) for c in state.collections
    )
    assert pairs == [
        ("C1-PODAAC", "NetCDF4", None),
        ("C2-PODAAC", None, "non_array_format"),
    ]
    fake_search.assert_called_once()
    kwargs = fake_search.call_args.kwargs
    assert kwargs["cloud_hosted"] is True
    assert "provider" in kwargs


def test_discover_top_per_provider_hydrates_ids(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(
        "vzc.cmr._popularity.all_top_collection_ids",
        lambda providers, num_per_provider=100: [
            ("C1-PODAAC", 100),
            ("C2-PODAAC", 50),
        ],
    )

    class FakeColl:
        def __init__(self, concept_id):
            self.concept_id = concept_id
            self.render_dict = _build_umm(concept_id, file_dist_format="NetCDF-4")

    captured: list = []

    def fake_search(**kwargs):
        captured.append(kwargs)
        return [FakeColl(cid) for cid in kwargs["concept_id"]]

    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake_search)
    discover(top_per_provider=2)

    state = load_state(tmp_path / "output" / "state.json")
    ids = sorted(c.concept_id for c in state.collections)
    assert ids == ["C1-PODAAC", "C2-PODAAC"]
    assert captured[0]["concept_id"] == ["C1-PODAAC", "C2-PODAAC"]
    assert "cloud_hosted" not in captured[0]


def _with_service_associations(umm: dict[str, Any], service_ids: list[str]) -> dict:
    umm = {**umm, "meta": {**umm["meta"]}}
    umm["meta"]["associations"] = {"services": service_ids}
    return umm


def test_collection_row_from_umm_sets_has_cloud_opendap_when_associated():
    umm = _with_service_associations(_build_umm("C-OD-PODAAC"), ["S-OPENDAP"])
    row = collection_row_from_umm(umm)
    assert row.has_cloud_opendap is True


def test_collection_row_from_umm_clears_has_cloud_opendap_when_unassociated():
    umm = _with_service_associations(_build_umm("C-NO-PODAAC"), ["S-OTHER"])
    assert collection_row_from_umm(umm).has_cloud_opendap is False
    assert (
        collection_row_from_umm(_build_umm("C-NONE-PODAAC")).has_cloud_opendap is False
    )


def test_discover_round_trips_has_cloud_opendap(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake_results = [
        _with_service_associations(_build_umm("C-OD-PODAAC"), ["S-OPENDAP"]),
        _build_umm("C-NO-PODAAC"),
    ]

    class FakeColl:
        def __init__(self, d):
            self.render_dict = d

    monkeypatch.setattr(
        "vzc.cmr._discover.earthaccess.search_datasets",
        MagicMock(return_value=[FakeColl(d) for d in fake_results]),
    )
    discover(limit=100)
    state = load_state(tmp_path / "output" / "state.json")
    pairs = sorted((c.concept_id, c.has_cloud_opendap) for c in state.collections)
    assert pairs == [("C-NO-PODAAC", False), ("C-OD-PODAAC", True)]


# ---------------------------------------------------------------------------
# --short-names: explicit collection list from a CSV
# ---------------------------------------------------------------------------


def _named_umm(concept_id: str, short_name: str, version: str) -> dict[str, Any]:
    umm = _build_umm(concept_id)
    umm["umm"]["ShortName"] = short_name
    umm["umm"]["Version"] = version
    return umm


def _fake_short_name_search(catalog: list[dict[str, Any]]):
    """Build a ``search_datasets`` stand-in that filters ``catalog`` like CMR.

    Returns ``(fake, calls)``; ``calls`` collects each call's kwargs.
    """
    calls: list[dict[str, Any]] = []

    class FakeColl:
        def __init__(self, d):
            self.render_dict = d

    def fake(**kwargs):
        calls.append(kwargs)
        return [
            FakeColl(d)
            for d in catalog
            if d["umm"]["ShortName"] == kwargs["short_name"]
            and kwargs.get("version") in (None, d["umm"]["Version"])
        ]

    return fake, calls


def test_read_short_names_csv_minimal_header(tmp_path: Path):
    csv_path = tmp_path / "names.csv"
    csv_path.write_text("short_name\nATL03\nATL06\n")
    assert read_short_names_csv(csv_path) == [("ATL03", None), ("ATL06", None)]


def test_read_short_names_csv_optional_version_and_extra_columns(tmp_path: Path):
    """Extra columns are ignored in any position; an empty version means any."""
    csv_path = tmp_path / "inventory.csv"
    csv_path.write_text(
        "sensor,short_name,version,level,entry_title\n"
        'ICESat-2/ATLAS,ATL03,007,L2A,"Photon Data, V007"\n'
        "MODIS,MOD09GA,,L2G,Surface Reflectance\n"
    )
    assert read_short_names_csv(csv_path) == [("ATL03", "007"), ("MOD09GA", None)]


def test_read_short_names_csv_strips_skips_blanks_and_dedupes(tmp_path: Path):
    csv_path = tmp_path / "names.csv"
    csv_path.write_text(
        "﻿ short_name , version \n"
        "  ATL03 , 007 \n"
        "\n"
        " , 007\n"
        ",,\n"
        "ATL06\n"  # short row: no version cell
        "ATL03,007\n"  # duplicate pair
        "ATL03,006\n"  # same short_name, different version: kept
        "ATL06,\n"  # duplicate of the short row
        "ATL08,061\n",
        encoding="utf-8",
    )
    assert read_short_names_csv(csv_path) == [
        ("ATL03", "007"),
        ("ATL06", None),
        ("ATL03", "006"),
        ("ATL08", "061"),
    ]


@pytest.mark.parametrize(
    "text, message",
    [
        ("name,version\nATL03,007\n", "no 'short_name' column"),
        ("", "no 'short_name' column"),
        ("short_name,version\n\n ,007\n", "no rows"),
    ],
)
def test_read_short_names_csv_rejects_unusable_files(
    tmp_path: Path, text: str, message: str
):
    csv_path = tmp_path / "bad.csv"
    csv_path.write_text(text)
    with pytest.raises(ShortNamesCSVError, match=message):
        read_short_names_csv(csv_path)


def test_fetch_short_name_dicts_one_query_per_row(monkeypatch):
    fake, calls = _fake_short_name_search(
        [
            _named_umm("C1-NSIDC_CPRD", "ATL03", "007"),
            _named_umm("C2-NSIDC_CPRD", "ATL06", "007"),
            _named_umm("C3-LPCLOUD", "MOD09GA", "061"),
        ]
    )
    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake)

    dicts, matches = fetch_short_name_dicts(
        [("ATL03", "007"), ("ATL06", "007"), ("MOD09GA", None)]
    )

    assert [d["meta"]["concept-id"] for d in dicts] == [
        "C1-NSIDC_CPRD",
        "C2-NSIDC_CPRD",
        "C3-LPCLOUD",
    ]
    assert [m.status for m in matches] == ["resolved"] * 3
    assert len(calls) == 3
    assert [(c["short_name"], c.get("version")) for c in calls] == [
        ("ATL03", "007"),
        ("ATL06", "007"),
        ("MOD09GA", None),
    ]
    # A row without a version sends no version filter at all.
    assert "version" not in calls[2]
    # Same scope as the default mode, and no cap on matches per row.
    for c in calls:
        assert c["cloud_hosted"] is True
        assert c["provider"]
        assert c["count"] == -1


def test_fetch_short_name_dicts_reports_unmatched_without_raising(monkeypatch, caplog):
    fake, calls = _fake_short_name_search([_named_umm("C1-POCLOUD", "REAL", "1")])
    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake)

    with caplog.at_level("WARNING", logger="vzc.cmr._discover"):
        dicts, matches = fetch_short_name_dicts(
            [("MISSING", "9"), ("REAL", "1"), ("REAL", "2")]
        )

    assert [d["meta"]["concept-id"] for d in dicts] == ["C1-POCLOUD"]
    assert [(m.label, m.status) for m in matches] == [
        ("MISSING v9", "unmatched"),
        ("REAL v1", "resolved"),
        ("REAL v2", "unmatched"),
    ]
    assert len(calls) == 3  # the miss did not stop later rows
    assert "MISSING v9: no cloud-hosted EOSDIS collection matched" in caplog.text


def test_fetch_short_name_dicts_keeps_all_versions_when_ambiguous(monkeypatch, caplog):
    fake, _ = _fake_short_name_search(
        [
            _named_umm("C1-POCLOUD", "MULTI", "1"),
            _named_umm("C2-POCLOUD", "MULTI", "2"),
        ]
    )
    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake)

    with caplog.at_level("WARNING", logger="vzc.cmr._discover"):
        # The second pair re-matches C2; it must not be duplicated in dicts.
        dicts, matches = fetch_short_name_dicts([("MULTI", None), ("MULTI", "2")])

    assert [d["meta"]["concept-id"] for d in dicts] == ["C1-POCLOUD", "C2-POCLOUD"]
    assert matches[0].status == "ambiguous"
    assert matches[0].found == [("C1-POCLOUD", "1"), ("C2-POCLOUD", "2")]
    assert matches[1].status == "resolved"
    assert "MULTI: matched 2 collections" in caplog.text


def test_discover_short_names_writes_state_like_other_modes(
    tmp_path: Path, monkeypatch
):
    monkeypatch.chdir(tmp_path)
    fake, calls = _fake_short_name_search(
        [
            _named_umm("C1-NSIDC_CPRD", "ATL03", "007"),
            _named_umm("C2-NSIDC_CPRD", "ATL06", "007"),
        ]
    )
    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake)
    csv_path = tmp_path / "inventory.csv"
    csv_path.write_text("short_name,version\nATL03,007\nATL06,007\nNOPE,1\n")

    assert discover(short_names=csv_path) == 2

    state = load_state(tmp_path / "output" / "state.json")
    assert [(c.concept_id, c.short_name, c.version) for c in state.collections] == [
        ("C1-NSIDC_CPRD", "ATL03", "007"),
        ("C2-NSIDC_CPRD", "ATL06", "007"),
    ]
    # Same row shape the other modes write, so sample/prefetch/run need nothing new.
    assert state.collections[0].format_family == "NetCDF4"
    assert state.collections[0].umm_json["meta"]["concept-id"] == "C1-NSIDC_CPRD"
    assert state.collections[0].popularity_rank is None
    assert state.run_meta["sampling_mode"] == "short-names=inventory.csv"
    assert len(calls) == 3


def test_discover_short_names_dry_run_writes_nothing(tmp_path: Path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    fake, _ = _fake_short_name_search([_named_umm("C1-POCLOUD", "FOO", "1")])
    monkeypatch.setattr("vzc.cmr._discover.earthaccess.search_datasets", fake)
    csv_path = tmp_path / "names.csv"
    csv_path.write_text("short_name\nFOO\n")

    rows, matches = discover_short_names(csv_path, dry_run=True)

    assert [r.concept_id for r in rows] == ["C1-POCLOUD"]
    assert [m.status for m in matches] == ["resolved"]
    assert not (tmp_path / "output").exists()


def test_discover_short_names_rejects_other_scope_arguments(tmp_path: Path):
    csv_path = tmp_path / "names.csv"
    csv_path.write_text("short_name\nFOO\n")
    with pytest.raises(ValueError, match="mutually exclusive"):
        discover(short_names=csv_path, top=5)


def test_discover_keeps_the_collections_s3_credentials_endpoint():
    from vzc.cmr._discover import collection_row_from_umm

    row = collection_row_from_umm(
        {
            "meta": {"concept-id": "C1-POCLOUD", "provider-id": "POCLOUD"},
            "umm": {
                "ShortName": "SWOT_X",
                "DirectDistributionInformation": {
                    "S3CredentialsAPIEndpoint": (
                        "https://archive.swot.podaac.earthdata.nasa.gov/s3credentials"
                    )
                },
            },
        }
    )
    assert row.s3_credentials_endpoint == (
        "https://archive.swot.podaac.earthdata.nasa.gov/s3credentials"
    )


def test_discover_leaves_the_endpoint_empty_when_cmr_has_none():
    from vzc.cmr._discover import collection_row_from_umm

    row = collection_row_from_umm(
        {"meta": {"concept-id": "C1-X", "provider-id": "X"}, "umm": {"ShortName": "A"}}
    )
    assert row.s3_credentials_endpoint is None
