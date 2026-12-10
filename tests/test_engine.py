"""Checks for the scoring engine. Run with: python -m pytest tests"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import pytest  # noqa: E402

import engine as E  # noqa: E402

T = E.load_tables()
REGIONS = E.region_dicts(T)
ZONES = E.zones_dict(T["zones"])
CI = E.baseline_ci(T["carbon"])
SITES = {r["site_id"]: r for r in T["sites"].to_dict("records")}


def run(site_id, bucket, pue=1.3, util=0.7):
    s = SITES[site_id]
    return E.assess(s, REGIONS[int(s["region_id"])], E.BUCKETS[bucket], CI, ZONES, pue, util)


def test_every_site_and_size_scores_between_0_and_100():
    for sid in SITES:
        for b in E.BUCKETS:
            a = run(sid, b)
            assert 0 <= a.score <= 100
            assert a.verdict in E.VERDICT_LABEL
            assert a.constraints, "every assessment lists constraints"


@pytest.mark.parametrize("site,bucket,verdict", [
    ("blyth", "hyper", "go"),
    ("glasgow", "hyper", "go"),
    ("slough", "hyper", "caution"),
    ("docklands", "ai", "stop"),
    ("culham", "ai", "stop"),
])
def test_reference_verdicts(site, bucket, verdict):
    assert run(site, bucket).verdict == verdict


def test_energy_and_emissions_arithmetic():
    a = run("slough", "hyper", pue=1.3, util=0.7)
    assert a.grid_mw == pytest.approx(130)
    assert a.annual_gwh == pytest.approx(130 * 0.7 * 8760 / 1000)
    assert a.annual_kt == pytest.approx(130 * 0.7 * 8760 * CI[12] / 1e6)


def test_zone_bonus_is_withheld_when_zone_capacity_is_too_small():
    # Culham offers about 100 MW today, so a 130 MW build gets no AI Growth Zone uplift
    a = run("culham", "hyper")
    assert a.effective_index == int(REGIONS[12]["grid_index"])
    assert any(c.topic == "AI Growth Zone" and c.severity == "high" for c in a.constraints)


def test_latency_anchor():
    assert E.round_trip_ms(*E.LONDON_IX) == pytest.approx(0, abs=1e-9)
    assert 7 < run("edinburgh", "colo").rtt_ms < 9


def test_parse_live():
    payload = {"data": [{"from": "2026-12-09T14:00Z", "to": "2026-12-09T14:30Z", "regions": [
        {"regionid": i, "intensity": {"forecast": 10 * i, "index": "low"},
         "generationmix": [{"fuel": "wind", "perc": 50.0}, {"fuel": "gas", "perc": 50.0}]} for i in range(1, 19)]}]}
    live = E.parse_live(payload)
    assert live["regions"][7]["forecast"] == 70
    assert live["regions"][7]["mix"]["gas"] == 50


def test_trailing_year_rejects_short_windows():
    rec = {"n": 96, "first_ts": "", "last_ts": "", **{c: 100 for c in E.NESO_COLUMNS}}
    with pytest.raises(ValueError):
        E.parse_trailing_year({"success": True, "result": {"records": [rec]}})


@pytest.mark.parametrize("props,expected", [
    ({"ID": 19, "Name": "_J", "Area": "South East England"}, 14),
    ({"ID": 10, "Name": "_A", "Area": "East England"}, 10),
    ({"Name": "_K"}, 7),
    ({"OBJECTID": 12, "PES_ID": 22}, 11),
    ({"DNO_Full": "Scottish Hydro Electric Power Distribution"}, 1),
])
def test_dno_feature_matching(props, expected):
    assert E.match_region(props) == expected


@pytest.mark.parametrize("word,art", [("8.5 MW", "an"), ("130 MW", "a"), ("11 MW", "an"), ("AI campus", "an"), ("hyperscale", "a")])
def test_article(word, art):
    assert E.article(word) == art
