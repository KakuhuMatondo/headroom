"""Scoring engine and data access for Headroom.

Everything here is plain Python so it can be tested without Streamlit.
"""

from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass, field
from pathlib import Path

import pandas as pd
import requests

DATA = Path(__file__).parent / "data"

# Docklands hosts the main London internet exchange sites, so it is the latency anchor.
LONDON_IX = (51.5107, -0.0039)
FIBRE_KM_PER_MS = 200.0  # light in glass covers about 200 km per millisecond, one way
ROUTE_FACTOR = 1.5  # fibre routes run longer than the straight line
HOME_KWH = 2500  # Ofgem medium typical domestic electricity use from July 2026
GB_ID = 18  # NESO Carbon Intensity API id for Great Britain

LIVE_URL = "https://api.carbonintensity.org.uk/regional"
NESO_SQL_URL = "https://api.neso.energy/api/3/action/datastore_search_sql"
NESO_RESOURCE = "c16b0e19-c02a-44a8-ba05-4db2c0545a2a"  # Regional Carbon Intensity Forecast
NESO_COLUMNS = {  # NESO data portal column name -> API region id
    "North Scotland": 1, "South Scotland": 2, "North West England": 3,
    "North East England": 4, "Yorkshire": 5, "North Wales and Merseyside": 6,
    "South Wales": 7, "West Midlands": 8, "East Midlands": 9, "East England": 10,
    "South West England": 11, "South England": 12, "London": 13,
    "South East England": 14,
}


@dataclass(frozen=True)
class Bucket:
    key: str
    label: str
    it_mw: float
    need: int  # grid headroom index (1 to 5) a region needs to host this size comfortably
    weights: dict
    blurb: str
    noun: str = ""


BUCKETS = {
    "edge": Bucket("edge", "Edge", 5, 1,
                   {"carbon": 0.40, "grid": 0.35, "latency": 0.10, "water": 0.15},
                   "Small sites close to the people they serve.", "edge"),
    "colo": Bucket("colo", "Colocation", 30, 2,
                   {"carbon": 0.30, "grid": 0.35, "latency": 0.25, "water": 0.10},
                   "Shared halls renting space to many tenants.", "colocation"),
    "hyper": Bucket("hyper", "Hyperscale", 100, 3,
                    {"carbon": 0.30, "grid": 0.40, "latency": 0.20, "water": 0.10},
                    "A single cloud building for one large operator.", "hyperscale"),
    "ai": Bucket("ai", "AI campus", 500, 4,
                 {"carbon": 0.35, "grid": 0.50, "latency": 0.05, "water": 0.10},
                 "Large training clusters where latency barely matters.", "AI campus"),
}

GRID_FIT = {2: 100.0, 1: 90.0, 0: 70.0, -1: 40.0, -2: 15.0}
WATER_SCORE = {"Low": 100.0, "Mixed": 65.0, "Serious": 35.0}
VERDICT_LABEL = {
    "go": "Suitable",
    "caution": "Suitable with constraints",
    "stop": "Not recommended",
}


@dataclass
class Constraint:
    severity: str  # high, medium, low, good, info
    topic: str
    title: str
    detail: str
    source: str = ""


@dataclass
class Assessment:
    site: dict
    region: dict
    bucket: Bucket
    pue: float
    utilisation: float
    grid_mw: float
    annual_gwh: float
    annual_kt: float
    homes: float
    rtt_ms: float
    ci: float
    components: dict
    score: float
    gap: int
    effective_index: int
    verdict: str
    headline: str = ""
    constraints: list = field(default_factory=list)


# ---------------------------------------------------------------- data loading

def load_tables() -> dict:
    regions = pd.read_csv(DATA / "regions.csv")
    sites = pd.read_csv(DATA / "sites.csv").fillna({"ai_growth_zone": ""})
    zones = pd.read_csv(DATA / "ai_growth_zones.csv")
    landmarks = pd.read_csv(DATA / "landmarks.csv")
    dsit = pd.read_csv(DATA / "dsit_capacity_2024.csv")
    carbon = pd.read_csv(DATA / "carbon_baseline.csv")
    return {
        "regions": regions,
        "sites": sites,
        "zones": zones,
        "landmarks": landmarks,
        "dsit": dsit,
        "carbon": carbon,
    }


def region_dicts(tables: dict) -> dict:
    merged = tables["regions"].merge(tables["carbon"], on="region_id", how="left")
    return {int(r["region_id"]): r for r in merged.to_dict("records")}


def baseline_ci(carbon: pd.DataFrame) -> dict:
    return {int(r.region_id): float(r.ci_mean_g_per_kwh) for r in carbon.itertuples()}


# ---------------------------------------------------------------- live data

def parse_live(payload: dict) -> dict:
    """Turn a /regional response into {region_id: {...}} plus the half-hour it covers."""
    window = payload["data"][0]
    regions = {}
    for reg in window["regions"]:
        regions[int(reg["regionid"])] = {
            "forecast": float(reg["intensity"]["forecast"]),
            "index": reg["intensity"].get("index", ""),
            "mix": {g["fuel"]: float(g["perc"]) for g in reg.get("generationmix", [])},
        }
    if not all(i in regions for i in range(1, 15)):
        raise ValueError("live response is missing regions")
    return {"from": window["from"], "to": window["to"], "regions": regions}


def fetch_live(timeout: float = 8.0) -> dict:
    local = os.environ.get("HEADROOM_LIVE_FILE")
    if local:
        return parse_live(json.loads(Path(local).read_text()))
    resp = requests.get(LIVE_URL, headers={"Accept": "application/json"}, timeout=timeout)
    resp.raise_for_status()
    return parse_live(resp.json())


def trailing_year_sql() -> str:
    res = f'"{NESO_RESOURCE}"'
    ts = '"datetime"::timestamp'
    avgs = ", ".join(f'AVG("{c}"::numeric) AS "{c}"' for c in NESO_COLUMNS)
    return (
        f"SELECT COUNT(*) AS n, MIN({ts}) AS first_ts, MAX({ts}) AS last_ts, {avgs} "
        f"FROM {res} WHERE {ts} >= (SELECT MAX({ts}) FROM {res}) - INTERVAL '365 days'"
    )


def parse_trailing_year(payload: dict, min_rows: int = 12000) -> dict:
    if not payload.get("success"):
        raise ValueError("NESO data portal returned an error")
    rec = payload["result"]["records"][0]
    n = int(float(rec["n"]))
    if n < min_rows:
        raise ValueError(f"only {n} half-hours returned, too few for a yearly average")
    values = {}
    for col, rid in NESO_COLUMNS.items():
        v = float(rec[col])
        if not 0 <= v <= 800:
            raise ValueError(f"implausible value for {col}: {v}")
        values[rid] = v
    return {"ci": values, "n": n, "first": str(rec["first_ts"]), "last": str(rec["last_ts"])}


def fetch_trailing_year(timeout: float = 25.0) -> dict:
    resp = requests.get(NESO_SQL_URL, params={"sql": trailing_year_sql()}, timeout=timeout)
    resp.raise_for_status()
    return parse_trailing_year(resp.json())


# ---------------------------------------------------------------- geometry

def haversine_km(a: tuple, b: tuple) -> float:
    lat1, lon1, lat2, lon2 = map(math.radians, (a[0], a[1], b[0], b[1]))
    h = math.sin((lat2 - lat1) / 2) ** 2 + math.cos(lat1) * math.cos(lat2) * math.sin((lon2 - lon1) / 2) ** 2
    return 2 * 6371.0 * math.asin(math.sqrt(h))


def round_trip_ms(lat: float, lon: float) -> float:
    route_km = haversine_km((lat, lon), LONDON_IX) * ROUTE_FACTOR
    return 2 * route_km / FIBRE_KM_PER_MS


# ---------------------------------------------------------------- scoring

def article(word: str) -> str:
    """'a' or 'an' by sound, including numbers such as 8, 11, 18 and 80."""
    w = word.strip().lower()
    if w[:1].isdigit():
        lead = w.split()[0].split(".")[0].replace(",", "")
        return "an" if lead.startswith("8") or lead in ("11", "18") or (len(lead) in (2, 5) and lead[:2] in ("11", "18")) else "a"
    return "an" if w[:1] in "aeiou" else "a"


def fmt_mw(mw: float) -> str:
    return f"{mw:,.1f} MW" if mw < 10 else f"{mw:,.0f} MW"


def fmt_ms(ms: float) -> str:
    return "under 0.1 ms" if ms < 0.1 else f"{ms:.1f} ms"


def carbon_score(ci: float) -> float:
    return max(0.0, min(100.0, 100.0 * (1 - ci / 300.0)))


def grid_score(gap: int) -> float:
    if gap >= 2:
        return GRID_FIT[2]
    if gap <= -3:
        return 5.0
    return GRID_FIT[gap]


def latency_score(rtt: float) -> float:
    return max(0.0, min(100.0, 100.0 - 7.0 * rtt))


def connection_route(grid_mw: float, region: dict) -> tuple:
    """Typical voltage and who leads the offer. Thresholds are typical, not rules."""
    scotland = region["nation"] == "Scotland"
    dno, to = region["dno"], region["transmission_owner"]
    if grid_mw <= 10:
        return ("11 kV or 33 kV", f"{dno} handles this as a distribution connection.")
    if grid_mw <= 60:
        return ("33 kV or 132 kV", f"{dno} leads the offer, with NESO involved if the local grid supply point needs work.")
    if grid_mw <= 200:
        if scotland:
            return ("132 kV", f"In Scotland 132 kV is transmission, so NESO and {to} run the application.")
        return ("132 kV", f"In England and Wales 132 kV is still distribution, so {dno} leads, but NESO must assess the grid supply point.")
    return ("275 kV or 400 kV", f"This is a transmission connection: apply to NESO, with {to} building the works.")


def assess(site: dict, region: dict, bucket: Bucket, ci_map: dict, zones: dict,
           pue: float = 1.3, utilisation: float = 0.7, gb_ci: float | None = None,
           gb_label: str = "the GB average") -> Assessment:
    ci = float(ci_map[int(region["region_id"])])
    gb_ci = gb_ci if gb_ci is not None else ci_map.get(GB_ID, 132.0)
    grid_mw = bucket.it_mw * pue
    annual_mwh = grid_mw * utilisation * 8760
    annual_kt = annual_mwh * ci / 1e6  # MWh x kg/MWh = kg, then to kilotonnes
    rtt = round_trip_ms(site["lat"], site["lon"])

    zone = zones.get(site.get("ai_growth_zone") or "")
    effective = int(region["grid_index"])
    zone_capacity_short = False
    if zone is not None and bucket.it_mw >= 100:
        cap = zone.get("available_mw")
        if cap and not pd.isna(cap) and grid_mw > float(cap):
            zone_capacity_short = True
        else:
            effective = min(5, effective + 1)
    gap = effective - bucket.need

    comps = {
        "carbon": carbon_score(ci),
        "grid": grid_score(gap),
        "latency": latency_score(rtt),
        "water": WATER_SCORE[region["water_stress"]],
    }
    score = sum(bucket.weights[k] * v for k, v in comps.items())

    if gap <= -2:
        verdict = "stop"
    elif score >= 70 and gap >= 0:
        verdict = "go"
    elif score >= 50:
        verdict = "caution"
    else:
        verdict = "stop"

    a = Assessment(site=site, region=region, bucket=bucket, pue=pue, utilisation=utilisation,
                   grid_mw=grid_mw, annual_gwh=annual_mwh / 1000, annual_kt=annual_kt,
                   homes=annual_mwh * 1000 / HOME_KWH, rtt_ms=rtt, ci=ci, components=comps,
                   score=score, gap=gap, effective_index=effective, verdict=verdict)
    a.headline = headline(a, gb_ci)
    a.constraints = constraints(a, zone, zone_capacity_short, gb_ci, gb_label)
    return a


FUEL_NAMES = {"wind": "wind", "solar": "solar", "nuclear": "nuclear", "biomass": "biomass",
              "gas": "gas", "imports": "interconnector imports", "hydro": "hydro", "other": "other sources"}


SHORT_FUEL = {"wind": "Wind", "solar": "Solar", "nuclear": "Nuclear", "biomass": "Biomass",
              "gas": "Gas", "imports": "Imports", "hydro": "Hydro", "other": "Other"}


def mix_shares(region: dict) -> dict:
    keys = ["wind", "solar", "nuclear", "biomass", "gas", "imports", "hydro", "other"]
    return {k: float(region.get(f"{k}_pct", 0) or 0) for k in keys}


def mix_sentence(region: dict) -> str:
    shares = mix_shares(region)
    top = sorted(shares.items(), key=lambda kv: -kv[1])[:2]
    if not top or top[0][1] <= 0:
        return ""
    parts = [f"{FUEL_NAMES[k]} {v:.0f}%" for k, v in top if v > 0]
    return "NESO's modelled supply here was " + " and ".join(parts) + "."


def approx(n: float) -> str:
    """Round to two significant figures for prose, e.g. 318,864 -> 320,000."""
    if n <= 0:
        return "0"
    digits = int(math.floor(math.log10(n)))
    step = 10 ** max(0, digits - 1)
    return f"{round(n / step) * step:,.0f}"


def fmt_kt(kt: float) -> str:
    if kt < 0.05:
        return "under 0.1 kt"
    return f"{kt:,.1f} kt" if kt < 100 else f"{kt:,.0f} kt"


STRENGTH = {
    "carbon": "low-carbon power",
    "grid": "spare grid capacity",
    "water": "low water stress",
    "latency": "fast links to London",
}


def weakness(a: Assessment, key: str, gb_ci: float) -> str:
    if key == "carbon":
        if a.ci > gb_ci:
            return "the regional grid is more carbon intensive than the national average"
        return "the regional grid is not as clean as the best regions"
    if key == "grid":
        if a.gap <= -1:
            return "the local network is already short of capacity at this size"
        return "the connection will need network studies and reinforcement"
    if key == "water":
        return "serious water stress will limit cooling choices"
    return "distance from London adds latency"


def headline(a: Assessment, gb_ci: float) -> str:
    size = f"{fmt_mw(a.grid_mw)} {a.bucket.noun} build"
    art = article(size)
    place = a.site["site"]
    w = a.bucket.weights
    # weakest factor weighted by how much it costs the score
    loss = {k: w[k] * (100 - v) for k, v in a.components.items()}
    weakest = max(loss, key=loss.get)
    if a.verdict == "go":
        strong = [k for k, v in sorted(a.components.items(), key=lambda kv: -w[kv[0]] * kv[1]) if v >= 80][:2]
        if len(strong) == 2:
            lead = f"{STRENGTH[strong[0]].capitalize()} and {STRENGTH[strong[1]]}"
            return f"{lead} make {place} a strong fit for {art} {size}."
        if strong:
            return f"{STRENGTH[strong[0]].capitalize()} makes {place} a strong fit for {art} {size}."
        return f"{place} is a sound fit for {art} {size}."
    if a.verdict == "caution":
        return f"{place} can work for {art} {size}, but {weakness(a, weakest, gb_ci)}."
    if a.gap <= -2:
        weakest = "grid"
    return f"{art.capitalize()} {size} in {place} would struggle because {weakness(a, weakest, gb_ci)}."


def constraints(a: Assessment, zone: dict | None, zone_short: bool, gb_ci: float, gb_label: str = "the GB average") -> list:
    out = []
    r, b = a.region, a.bucket

    # Grid capacity
    if a.gap <= -1:
        out.append(Constraint("high", "Grid capacity",
                              f"The local grid is unlikely to host {fmt_mw(a.grid_mw)} without major reinforcement.",
                              r["grid_evidence"], r["grid_source"]))
    elif a.gap == 0:
        out.append(Constraint("medium", "Grid capacity",
                              f"{article(fmt_mw(a.grid_mw)).capitalize()} {fmt_mw(a.grid_mw)} connection is possible but will need studies and reinforcement.",
                              r["grid_evidence"], r["grid_source"]))
    else:
        out.append(Constraint("good", "Grid capacity",
                              f"The region has room for {article(fmt_mw(a.grid_mw))} {fmt_mw(a.grid_mw)} load.",
                              r["grid_evidence"], r["grid_source"]))

    # Connection route
    voltage, who = connection_route(a.grid_mw, r)
    out.append(Constraint("info", "Connection",
                          f"{article(fmt_mw(a.grid_mw)).capitalize()} {fmt_mw(a.grid_mw)} load would typically connect at {voltage}.",
                          f"{who} Grid import is {b.it_mw:g} MW of IT load multiplied by a PUE of {a.pue:.2f}.",
                          "Typical GB connection voltages"))

    # Queue
    if b.it_mw >= 100:
        out.append(Constraint("medium", "Connection queue",
                              "Around 73 GW of data centres are already queuing for grid connections.",
                              "That is more than the 45 GW peak demand of the whole GB system in 2025. Ofgem's 2026 reforms add progression milestones, so projects must show evidence of progress at set stages to keep their place.",
                              "Ofgem data centre connection reforms consultation (July 2026)"))

    # Zone
    if zone is not None:
        if zone_short:
            out.append(Constraint("high", "AI Growth Zone",
                                  f"This build needs {fmt_mw(a.grid_mw)}, more than the roughly {float(zone['available_mw']):,.0f} MW the site offers today.",
                                  zone["detail"], zone["source"]))
        else:
            extra = ""
            if a.grid_mw > 500:
                extra = f" At {fmt_mw(a.grid_mw)} this build is larger than the 500 MW each zone is being scaled to."
            out.append(Constraint("good" if not extra else "medium", "AI Growth Zone",
                                  f"Inside the {zone['zone']} AI Growth Zone, announced {zone['announced']}.",
                                  zone["detail"] + " Zones get planning support and help securing power." + extra,
                                  zone["source"]))

    # Carbon
    diff = (a.ci - gb_ci) / gb_ci * 100 if gb_ci else 0
    rel = f"{abs(diff):.0f}% {'below' if diff < 0 else 'above'} {gb_label} of {gb_ci:.0f} g"
    mix = mix_sentence(r)
    if a.ci <= 50:
        sev = "good"
    elif a.ci <= gb_ci:
        sev = "low"
    elif a.ci <= 200:
        sev = "medium"
    else:
        sev = "high"
    title = (f"The regional grid averaged {a.ci:.0f} gCO₂/kWh, effectively zero carbon." if a.ci < 5
             else f"The regional grid averaged {a.ci:.0f} gCO₂/kWh, {rel}.")
    out.append(Constraint(sev, "Carbon", title,
                          f"{mix} At {a.utilisation:.0%} utilisation this build would use {a.annual_gwh:,.0f} GWh a year, "
                          f"as much as {approx(a.homes)} homes, and emit about {fmt_kt(a.annual_kt)} of CO₂.".strip(),
                          "NESO Carbon Intensity API, regional values"))

    # Curtailed wind
    if r["region_id"] in (1, 2) and b.it_mw >= 30:
        out.append(Constraint("good", "Curtailed wind",
                              "New demand here would soak up wind that is currently paid to switch off.",
                              "Northern Scotland curtailed 8.8 TWh of wind in 2025, and replacing curtailed wind with other generation cost over 1 billion pounds. Flexible loads that ramp up when wind is curtailed add the most value.",
                              "Montel EnAppSys (2026); Modo Energy (2026)"))

    # Water
    if r["water_stress"] == "Serious":
        sev = "high" if b.it_mw >= 100 else "medium"
        out.append(Constraint(sev, "Water",
                              "The site is in an area of serious water stress.",
                              r["water_note"] + " Evaporative cooling will face scrutiny, so plan for closed-loop or dry cooling.",
                              "Environment Agency water stressed areas, 2021 classification"))
    elif r["water_stress"] == "Mixed":
        out.append(Constraint("low", "Water", "Water stress depends on the exact site.", r["water_note"],
                              "Environment Agency water stressed areas, 2021 classification"))
    else:
        out.append(Constraint("good", "Water", "Water stress is low.", r["water_note"],
                              "Environment Agency water stressed areas, 2021 classification"))

    # Latency
    rtt = a.rtt_ms
    lat_text = f"Round trips to London's internet exchanges take about {fmt_ms(rtt)}." if rtt >= 0.1 else "The site sits next to London's internet exchanges."
    lat_detail = "Estimated from straight-line distance, a 1.5 route factor and light travelling 200 km per millisecond in fibre. Equipment delay is extra."
    if b.key == "ai":
        out.append(Constraint("info", "Latency", lat_text, "Training clusters rarely need to sit near users, so distance from London barely matters. " + lat_detail))
    elif b.key == "edge":
        out.append(Constraint("info", "Latency", lat_text, "Edge sites should sit near their own users, wherever they are. " + lat_detail))
    else:
        if b.key == "colo":
            sev = "good" if rtt < 2 else ("low" if rtt < 5 else ("medium" if rtt < 8 else "high"))
        else:
            sev = "good" if rtt < 3 else ("low" if rtt < 6 else "medium")
        need = "Cloud and colocation tenants often want under 2 ms to London." if b.key == "colo" else "Cloud regions want their buildings within a few milliseconds of each other and of London."
        out.append(Constraint(sev, "Latency", lat_text, need + " " + lat_detail))

    order = {"high": 0, "medium": 1, "low": 2, "info": 3, "good": 4}
    out.sort(key=lambda c: order[c.severity])
    return out


# ---------------------------------------------------------------- comparisons

def region_rows(tables: dict, bucket: Bucket, ci_map: dict, zones: dict, pue: float, util: float,
                gb_ci: float | None = None, gb_label: str = "the GB average") -> list:
    """Best candidate site per region for this build, highest score first."""
    regions = region_dicts(tables)
    best = {}
    for s in tables["sites"].itertuples(index=False):
        site = s._asdict()
        reg = regions[int(site["region_id"])]
        a = assess(site, reg, bucket, ci_map, zones, pue, util, gb_ci, gb_label)
        cur = best.get(reg["region_id"])
        if cur is None or a.score > cur.score:
            best[reg["region_id"]] = a
    return sorted(best.values(), key=lambda x: -x.score)


def zones_dict(zones_df: pd.DataFrame) -> dict:
    out = {}
    for z in zones_df.itertuples(index=False):
        d = z._asdict()
        cap = d.get("available_mw")
        d["available_mw"] = None if cap is None or (isinstance(cap, float) and math.isnan(cap)) or cap == "" else float(cap)
        out[d["zone"]] = d
    return out


# ---------------------------------------------------------------- DNO boundaries (optional)

DNO_URL = ("https://api.neso.energy/dataset/0e377f16-95e9-4c15-a1fc-49e06a39cfa0/resource/"
           "1c6a7dc0-1b6c-443a-bc67-5f7125649434/download/gb-dno-license-areas-20240503-as-geojson.geojson")
PES_TO_REGION = {17: 1, 18: 2, 16: 3, 15: 4, 23: 5, 13: 6, 21: 7, 14: 8, 11: 9, 10: 10, 22: 11, 20: 12, 12: 13, 19: 14}
GSP_GROUP_TO_REGION = {"_P": 1, "_N": 2, "_G": 3, "_F": 4, "_M": 5, "_D": 6, "_K": 7, "_E": 8, "_B": 9,
                       "_A": 10, "_L": 11, "_H": 12, "_C": 13, "_J": 14}
NAME_KEYS = [  # most specific first: "south east england" also contains "east england"
    ("north scotland", 1), ("south scotland", 2), ("north east", 4), ("north west", 3),
    ("yorkshire", 5), ("merseyside", 6), ("manweb", 6), ("south wales", 7), ("west midlands", 8),
    ("east midlands", 9), ("south east", 14), ("south west", 11), ("southern", 12),
    ("south england", 12), ("eastern", 10), ("east england", 10), ("london", 13),
    ("hydro", 1), ("sp distribution", 2),
]


def match_region(props: dict) -> int | None:
    """Map a NESO DNO feature to an API region id using names, GSP group codes or PES ids."""
    text = " ".join(str(v).lower() for v in props.values() if isinstance(v, str))
    for key, rid in NAME_KEYS:
        if key in text:
            return rid
    for v in props.values():
        if isinstance(v, str) and v.strip().upper() in GSP_GROUP_TO_REGION:
            return GSP_GROUP_TO_REGION[v.strip().upper()]
    for k, v in props.items():
        key = str(k).lower()
        if "id" not in key or key in ("objectid", "fid", "ogc_fid"):
            continue
        try:
            n = int(float(v))
        except (TypeError, ValueError):
            continue
        if n in PES_TO_REGION:
            return PES_TO_REGION[n]
    return None


def prepare_boundaries(raw: dict, tolerance_m: float = 400.0) -> dict:
    """Reproject (if needed), simplify and tag NESO DNO polygons with API region ids."""
    from pyproj import Transformer
    from shapely.geometry import mapping, shape
    from shapely.ops import transform

    feats = raw["features"]
    first = shape(feats[0]["geometry"])
    projected = abs(first.bounds[0]) > 180 or abs(first.bounds[1]) > 90
    to_wgs = Transformer.from_crs(27700, 4326, always_xy=True).transform if projected else None
    out = []
    for f in feats:
        rid = match_region(f.get("properties") or {})
        if rid is None:
            continue
        geom = shape(f["geometry"])
        if projected:
            geom = geom.simplify(tolerance_m, preserve_topology=True)
            geom = transform(to_wgs, geom)
        else:
            geom = geom.simplify(tolerance_m / 111_000, preserve_topology=True)
        gj = mapping(_clockwise(geom))
        out.append({"type": "Feature", "properties": {"region_id": rid}, "geometry": _round(gj)})
    if len({f["properties"]["region_id"] for f in out}) < 14:
        raise ValueError("could not match all 14 DNO licence areas")
    return {"type": "FeatureCollection", "features": out}


def _clockwise(geom):
    """Plotly's geo maps (d3-geo) need clockwise exterior rings, the reverse of RFC 7946."""
    from shapely.geometry import MultiPolygon, Polygon
    from shapely.geometry.polygon import orient

    if isinstance(geom, Polygon):
        return orient(geom, sign=-1.0)
    if isinstance(geom, MultiPolygon):
        return MultiPolygon([orient(p, sign=-1.0) for p in geom.geoms])
    return geom


def _round(obj, nd: int = 4):
    if isinstance(obj, dict):
        return {k: _round(v, nd) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_round(v, nd) for v in obj]
    if isinstance(obj, float):
        return round(obj, nd)
    return obj


def load_or_fetch_boundaries(timeout: float = 15.0) -> dict | None:
    path = DATA / "dno_regions.geojson"
    if path.exists():
        return json.loads(path.read_text())
    resp = requests.get(DNO_URL, timeout=timeout)
    resp.raise_for_status()
    gj = prepare_boundaries(resp.json())
    path.write_text(json.dumps(gj))
    return gj
