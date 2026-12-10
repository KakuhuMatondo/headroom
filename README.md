# Headroom

Headroom tests where a new data centre could connect to Britain's grid. Pick one of 32 sites and one of four sizes. The app scores the site on regional carbon intensity, grid headroom, water stress and latency, shows a colour-coded verdict, and lists the constraints the build would face.

## Running the app

```bash
pip install -r requirements.txt
streamlit run app.py
```

Tested on Streamlit 1.40, 1.45, 1.50 and 1.68, with Plotly 5.24 and 7.2. Older Streamlit releases skip a few theme settings, so corners and borders look slightly different, but every feature works.

Two features need internet access, and both fall back quietly without it:

- **Live carbon intensity.** The NESO Carbon Intensity API feeds the "Live carbon" map layer and the status pill. It refreshes every 15 minutes.
- **Region boundaries.** On first run the app downloads NESO's DNO licence area boundaries, simplifies them and saves `data/dno_regions.geojson`. With that file the map shades each region. Without it the map shows one circle per region.

For an offline demo, save a response from `https://api.carbonintensity.org.uk/regional` and set `HEADROOM_LIVE_FILE` to its path.

## How a site is scored

| Size | IT load | Grid import at PUE 1.3 | Carbon | Grid | Latency | Water |
|---|---|---|---|---|---|---|
| Edge | 5 MW | 6.5 MW | 40% | 35% | 10% | 15% |
| Colocation | 30 MW | 39 MW | 30% | 35% | 25% | 10% |
| Hyperscale | 100 MW | 130 MW | 30% | 40% | 20% | 10% |
| AI campus | 500 MW | 650 MW | 35% | 50% | 5% | 10% |

- **Carbon:** 100 at 0 gCO2/kWh, falling to 0 at 300 g.
- **Grid:** each region has a headroom index from 1 to 5. Each size needs a minimum index (edge 1, colocation 2, hyperscale 3, AI campus 4). Sites in an AI Growth Zone gain a point for builds of 100 MW and up, unless the zone's known capacity is too small.
- **Latency:** 100 minus 7 points per millisecond of estimated round trip to London's internet exchanges.
- **Water:** low stress 100, mixed 65, serious 35.

A site is **suitable** at 70 or more with enough grid headroom, **suitable with constraints** from 50, and **not recommended** below 50 or when it is two or more headroom points short.

## Data

| File | Contents | Source |
|---|---|---|
| `data/carbon_baseline.csv` | Mean regional carbon intensity and generation mix over 6,956 half-hours, 16 July to 8 December 2026 | NESO Carbon Intensity API, from the public archive at github.com/nmpowell/carbon-intensity-forecast-tracking |
| `data/regions.csv` | Grid headroom index with the evidence and source for each region, network operators, water stress | GLA, CBRE, DSIT, NESO, Scottish Government, Modo Energy, Montel, Environment Agency |
| `data/sites.csv` | 32 candidate sites and their regions | Site coordinates at town level |
| `data/ai_growth_zones.csv` | The five AI Growth Zones | DSIT press releases, UKAEA |
| `data/landmarks.csv` | Operating and planned data centre sites shown on the map | DSIT, Savills, GLA |
| `data/dsit_capacity_2024.csv` | Colocation IT load by region, autumn 2024 (1.6 GW in total) | DSIT |

The "Refresh the baseline from NESO" button pulls a trailing 12-month average for each region from the NESO data portal and saves it to `data/carbon_trailing_year.json`, which later runs pick up automatically.

## Limits

- The grid headroom index is a judgement from public evidence, not DNO headroom data. Edit `data/regions.csv` to change it, and check the operator's network capacity map before relying on a site.
- NESO's regional model assigns local generation to local demand, so export regions such as North Scotland read close to zero.
- The bundled carbon window runs from July to December. In NESO's 2023 data the same window ran about 5% above the annual mean.
- Latency is a distance estimate and ignores equipment delay.
- The Environment Agency's water stress classification covers England only.

## Code

- `app.py`: the Streamlit interface and map.
- `engine.py`: scoring, constraints and data access, with no Streamlit dependency.
- `tests/test_engine.py`: run with `python -m pytest tests`.
- `static/`: the Inter typeface (SIL Open Font License) and the Natural Earth basemap used by Plotly.
