"""Headroom: test where Britain's grid can host a new data centre.

Run with:  streamlit run app.py
"""

from __future__ import annotations

import html
import inspect
import json
from datetime import datetime, timezone
from pathlib import Path

import plotly.graph_objects as go
import streamlit as st
from PIL import Image

import engine as E

APP_DIR = Path(__file__).parent
try:  # Windows needs the tzdata package for this; fall back to UTC without it
    from zoneinfo import ZoneInfo
    LONDON_TZ = ZoneInfo("Europe/London")
except Exception:
    LONDON_TZ = timezone.utc


# ------------------------------------------------------------------ Streamlit version compatibility
# Built on Streamlit 1.68 and tested on 1.40, 1.45 and 1.50 as well.
def _params(fn) -> dict:
    try:
        return dict(inspect.signature(fn).parameters)
    except (TypeError, ValueError):
        return {}


def call(fn, *args, **kwargs):
    """Call a Streamlit function, dropping keyword arguments this version does not support."""
    params = _params(fn)
    if params and not any(p.kind == p.VAR_KEYWORD for p in params.values()):
        kwargs = {k: v for k, v in kwargs.items() if k in params}
    return fn(*args, **kwargs)


def full_width(fn) -> dict:
    params = _params(fn)
    if "width" in params:
        return {"width": "stretch"}
    if "use_container_width" in params:
        return {"use_container_width": True}
    return {}


def _version(v: str) -> tuple:
    out = []
    for part in v.split(".")[:3]:
        digits = "".join(ch for ch in part if ch.isdigit())
        out.append(int(digits or 0))
    return tuple(out)


ST_VERSION = _version(st.__version__)
TERTIARY = "tertiary" if ST_VERSION >= (1, 41, 0) else "secondary"
# Before Streamlit's flexbox layout, children get fixed pixel widths, so padded cards need
# Streamlit's own bordered container instead of a padded keyed container.
LEGACY_LAYOUT = "width" not in _params(st.container)
CARD_KEYS = ["planner", "mapcard", "constraints", "profile", "compare", "shortlist"]


def card(key: str):
    if LEGACY_LAYOUT:
        return call(st.container, border=True, key=key)
    return call(st.container, key=key)


def html_block(markup: str) -> None:
    if hasattr(st, "html"):
        st.html(markup)
    else:  # markdown treats indented lines as code, so flatten first
        st.markdown("\n".join(line.strip() for line in markup.splitlines()), unsafe_allow_html=True)


def segmented(label: str, options: list, key: str, format_func=str, label_visibility: str = "visible"):
    """A single-choice segmented control that can never end up empty, on any Streamlit version."""
    ss_ = st.session_state
    fn = getattr(st, "segmented_control", None)
    if fn is None:  # before 1.40: horizontal radio buttons
        return call(st.radio, label, options, key=key, format_func=format_func,
                    horizontal=True, label_visibility=label_visibility)
    if "required" in _params(fn):
        return call(fn, label, options, key=key, required=True, format_func=format_func,
                    label_visibility=label_visibility)
    last = f"_{key}_last"
    if ss_.get(key) is not None:
        ss_[last] = ss_[key]

    def keep():  # clicking the selected segment would clear it; put the last choice back
        if ss_.get(key) is None:
            ss_[key] = ss_.get(last, options[0])
        else:
            ss_[last] = ss_[key]

    call(fn, label, options, key=key, on_change=keep, format_func=format_func,
         label_visibility=label_visibility)
    return ss_.get(key) or ss_.get(last, options[0])


try:  # bold map labels need plotly 5.23 or later
    go.scattergeo.Textfont(weight=600)
    BOLD = {"weight": 600}
except Exception:
    BOLD = {}

st.set_page_config(
    page_title="Headroom | UK data centre siting",
    page_icon=Image.open(APP_DIR / "static" / "favicon.png"),
    layout="wide",
    initial_sidebar_state="collapsed",
)

# ------------------------------------------------------------------ design tokens
INK, INK2, INK3 = "#1D1D1F", "#6E6E73", "#86868B"
LINE, LINE_SOFT, ACCENT = "#D2D2D7", "#E8E8ED", "#0071E3"
FONT = "-apple-system, BlinkMacSystemFont, 'SF Pro Text', Inter, 'Helvetica Neue', Arial, sans-serif"
VERDICT_COLOR = {"go": "#1E7B34", "caution": "#C93400", "stop": "#D70015"}
VERDICT_ICON = {"go": "&#10003;", "caution": "!", "stop": "&#10005;"}
SEVERITY = {
    "high": ("High", "#D70015"),
    "medium": ("Medium", "#C93400"),
    "low": ("Low", "#86868B"),
    "info": ("Note", "#0071E3"),
    "good": ("Strength", "#1E7B34"),
}
# One-hue sequential ramp (light = low, dark = high), validated with the dataviz palette tool.
CARBON_RAMP = ["#cce3fd", "#9dc8f7", "#6aabf1", "#338ced", "#2370cd", "#1757ac", "#0e3d7e"]
CARBON_MAX = 300.0
# Ordinal ramp for grid headroom: darker means less spare capacity.
GRID_RAMP = {5: "#84b9f3", 4: "#519ced", 3: "#257de0", 2: "#1b64be", 1: "#0f4a96"}
MAP_MODES = ["Carbon", "Live carbon", "Grid headroom", "Data centres"]


def esc(x) -> str:
    return html.escape(str(x), quote=True)


def hex_rgb(h: str) -> tuple:
    h = h.lstrip("#")
    return tuple(int(h[i:i + 2], 16) for i in (0, 2, 4))


def ramp_color(value: float, colors=CARBON_RAMP, vmax: float = CARBON_MAX) -> str:
    t = max(0.0, min(1.0, value / vmax)) * (len(colors) - 1)
    i = min(int(t), len(colors) - 2)
    f = t - i
    a, b = hex_rgb(colors[i]), hex_rgb(colors[i + 1])
    return "#%02x%02x%02x" % tuple(round(x + (y - x) * f) for x, y in zip(a, b))


def text_on(fill: str) -> str:
    def lin(c):
        c = c / 255
        return c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
    r, g, b = (lin(c) for c in hex_rgb(fill))
    return INK if 0.2126 * r + 0.7152 * g + 0.0722 * b > 0.36 else "#FFFFFF"


def london_time(iso: str) -> str:
    dt = datetime.strptime(iso, "%Y-%m-%dT%H:%MZ").replace(tzinfo=ZoneInfo("UTC"))
    return dt.astimezone(LONDON_TZ).strftime("%H:%M")


def words(n: int) -> str:
    names = ["No", "One", "Two", "Three", "Four", "Five", "Six", "Seven", "Eight"]
    return names[n] if n < len(names) else str(n)


# ------------------------------------------------------------------ data
@st.cache_data(show_spinner=False)
def load_tables() -> dict:
    return E.load_tables()


@st.cache_data(ttl=900, show_spinner=False)
def get_live() -> dict:
    try:
        return E.fetch_live()
    except Exception as exc:  # network, schema or timeout problems all fall back to the baseline
        return {"error": str(exc)}


@st.cache_data(ttl=3600, show_spinner="Loading DNO licence area boundaries from NESO. This happens once.")
def get_boundaries():
    try:
        return E.load_or_fetch_boundaries()
    except Exception:
        return None


TRAILING_FILE = E.DATA / "carbon_trailing_year.json"


def load_trailing() -> dict | None:
    if "trailing" in st.session_state:
        return st.session_state["trailing"]
    if TRAILING_FILE.exists():
        try:
            data = json.loads(TRAILING_FILE.read_text())
            data["ci"] = {int(k): float(v) for k, v in data["ci"].items()}
            return data
        except Exception:
            return None
    return None


tables = load_tables()
regions = E.region_dicts(tables)
zones = E.zones_dict(tables["zones"])
sites_df = tables["sites"]
sites = {r["site_id"]: r for r in sites_df.to_dict("records")}
carbon = tables["carbon"]

base_ci = E.baseline_ci(carbon)
trailing = load_trailing()
if trailing:
    ci_map = {**base_ci, **trailing["ci"]}
    gb_ci = sum(trailing["ci"].values()) / len(trailing["ci"])
    gb_label = "the average of the 14 regions"
    first, last = str(trailing["first"])[:10], str(trailing["last"])[:10]
    baseline_label = f"12-month regional averages from the NESO data portal, {first} to {last}"
else:
    ci_map = base_ci
    gb_ci = base_ci[E.GB_ID]
    gb_label = "the GB average"
    row = carbon.iloc[0]
    start = datetime.strptime(row.window_start_utc, "%Y-%m-%dT%H:%MZ")
    end = datetime.strptime(row.window_end_utc, "%Y-%m-%dT%H:%MZ")
    baseline_label = (f"NESO regional averages over {int(row.n_halfhours):,} half-hours, "
                      f"{start.day} {start:%B} to {end.day} {end:%B %Y}")

live = get_live()
live_ok = "regions" in live
boundaries = get_boundaries()

# ------------------------------------------------------------------ state
ss = st.session_state
ss.setdefault("site_id", "slough")
ss.setdefault("bucket", "hyper")
ss.setdefault("pue", 1.30)
ss.setdefault("util", 70)
ss.setdefault("shortlist", [])
ss.setdefault("map_mode", "Carbon")


def choose_site(site_id: str) -> None:
    ss["site_id"] = site_id


def add_current() -> None:
    item = (ss["site_id"], ss["bucket"])
    name = sites[ss["site_id"]]["site"]
    if item in ss["shortlist"]:
        st.toast(f"{name} at this size is already on the map.")
    else:
        ss["shortlist"].append(item)
        st.toast(f"Added {name} to the map.")


def remove_item(idx: int) -> None:
    if 0 <= idx < len(ss["shortlist"]):
        ss["shortlist"].pop(idx)


# ------------------------------------------------------------------ styles
st.markdown(
    """
<style>
:root{--hr-canvas:#F5F5F7;--hr-surface:#FFFFFF;--hr-ink:#1D1D1F;--hr-ink-2:#6E6E73;--hr-ink-3:#86868B;
--hr-line:#D2D2D7;--hr-line-soft:#E8E8ED;--hr-accent:#0071E3;}
@font-face{font-family:"Inter";src:url("app/static/fonts/inter-latin-wght-normal.woff2") format("woff2");font-weight:100 900;font-style:normal;font-display:swap;}
.stApp{background:var(--hr-canvas);-webkit-font-smoothing:antialiased;-moz-osx-font-smoothing:grayscale;}
html,body,.stApp,.stApp :is(p,div,label,button,input,textarea,li,a,h1,h2,h3,h4,td,th,summary):not([data-testid="stIconMaterial"]){font-family:-apple-system,BlinkMacSystemFont,"SF Pro Text",Inter,"Helvetica Neue",Arial,sans-serif;}
[data-testid="stBaseButton-primary"],[data-testid="stBaseButton-secondary"]{border-radius:980px !important;}
header[data-testid="stHeader"],[data-testid="stToolbar"],[data-testid="stDecoration"],#MainMenu,footer{display:none !important;}
[data-testid="stMainBlockContainer"],.block-container{max-width:1240px;padding-top:0 !important;padding-bottom:4rem;}
.hr-nav{display:flex;align-items:center;justify-content:space-between;height:56px;border-bottom:1px solid rgba(0,0,0,.08);}
.hr-brand{display:flex;align-items:center;gap:10px;font-size:20px;font-weight:600;letter-spacing:-0.015em;color:var(--hr-ink);}
.hr-mark{display:inline-flex;align-items:flex-end;gap:2px;width:22px;height:22px;border-radius:6px;background:var(--hr-accent);padding:5px 4px;box-sizing:border-box;}
.hr-mark i{display:block;width:3.5px;border-radius:1.5px;background:#fff;}
.hr-pill{display:inline-flex;align-items:center;gap:8px;font-size:13px;color:var(--hr-ink-2);background:#fff;border:1px solid var(--hr-line-soft);border-radius:980px;padding:5px 12px;}
.hr-dot{width:8px;height:8px;border-radius:50%;display:inline-block;}
.hr-hero{padding:40px 0 28px;}
.hr-hero h1{font-size:clamp(36px,4.6vw,60px);line-height:1.05;letter-spacing:-0.035em;font-weight:650;margin:0;color:var(--hr-ink);max-width:21ch;}
.hr-hero p{font-size:21px;line-height:1.4;letter-spacing:-0.012em;color:var(--hr-ink-2);margin:16px 0 0;max-width:58ch;}
.hr-h2{font-size:28px;line-height:1.14;letter-spacing:-0.022em;font-weight:650;color:var(--hr-ink);margin:0 0 6px;}
.hr-h3{font-size:21px;line-height:1.2;letter-spacing:-0.016em;font-weight:600;color:var(--hr-ink);margin:0 0 4px;}
.hr-sub{font-size:15px;line-height:1.45;color:var(--hr-ink-2);margin:0;max-width:72ch;}
.hr-help{font-size:14px;line-height:1.45;color:var(--hr-ink-2);margin:-4px 0 6px;}
.hr-section{padding-top:56px;}
.st-key-planner,.st-key-mapcard,.st-key-constraints,.st-key-profile,.st-key-compare,.st-key-shortlist{background:var(--hr-surface);border-radius:24px;padding:26px 28px 24px;}
.st-key-mapcard{padding:22px 22px 14px;}
.st-key-planner [data-testid="stWidgetLabel"] p{font-size:14px;font-weight:600;color:var(--hr-ink);}
.st-key-planner [data-testid="stExpander"] details{border:1px solid var(--hr-line-soft);border-radius:14px;}
[data-testid="stExpander"] summary p{font-size:15px;}
[data-testid="stExpander"] details{background:#fff;border:1px solid var(--hr-line-soft);border-radius:16px;}
[data-testid="stExpander"] details summary:hover{background:transparent;}

/* segmented controls */
[data-testid="stButtonGroup"] [role="radiogroup"]{display:grid !important;grid-auto-flow:column;grid-auto-columns:minmax(0,1fr);gap:2px;background:#E8E8ED;padding:3px;border-radius:11px;width:100%;max-width:none !important;box-sizing:border-box;}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"]{border:none !important;background:transparent !important;border-radius:8px !important;min-height:38px;padding:5px 8px !important;margin:0 !important;box-shadow:none !important;color:var(--hr-ink) !important;}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"]:hover{background:rgba(255,255,255,.55) !important;}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"][aria-checked="true"]{background:#FFFFFF !important;box-shadow:0 1px 3px rgba(0,0,0,.12),0 1px 1px rgba(0,0,0,.04) !important;}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"] p{font-size:13.5px;line-height:1.25;white-space:normal;text-align:center;color:var(--hr-ink);}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"][aria-checked="true"] p{font-weight:600;}
button:focus-visible{outline:2px solid var(--hr-accent) !important;outline-offset:2px;}
/* the same control in Streamlit releases before the react-aria rewrite */
[data-testid="stButtonGroup"] button[kind^="segmented_control"]{flex:1 1 0;min-width:0;max-width:none !important;border:none !important;background:transparent !important;border-radius:8px !important;min-height:38px;padding:5px 8px !important;margin:0 !important;box-shadow:none !important;color:var(--hr-ink) !important;}
[data-testid="stButtonGroup"] button[kind="segmented_controlActive"]{background:#FFFFFF !important;box-shadow:0 1px 3px rgba(0,0,0,.12),0 1px 1px rgba(0,0,0,.04) !important;}
[data-testid="stButtonGroup"] button[kind^="segmented_control"] p{font-size:13.5px;line-height:1.25;white-space:normal !important;overflow:visible !important;text-overflow:clip !important;text-align:center;color:var(--hr-ink);}
[data-testid="stButtonGroup"] button[kind="segmented_controlActive"] p{font-weight:600;}
[data-testid="stButtonGroup"] button[kind^="segmented_control"]{height:auto !important;}
[data-testid="stButtonGroup"] button p{word-break:normal !important;overflow-wrap:normal !important;}
.st-key-planner [data-testid="stButtonGroup"] [role="radiogroup"]{grid-auto-flow:row;grid-template-columns:repeat(2,minmax(0,1fr));width:100% !important;}
.st-key-planner [data-testid="stButtonGroup"],.st-key-planner [data-testid="stElementContainer"]:has([data-testid="stButtonGroup"]),.st-key-planner .element-container:has([data-testid="stButtonGroup"]){width:100% !important;}

/* verdict */
@keyframes hr-rise{from{opacity:0;transform:translateY(10px) scale(.995);}to{opacity:1;transform:none;}}
.hr-verdict{border-radius:28px;padding:26px 28px 24px;color:#fff;animation:hr-rise .5s cubic-bezier(.2,.8,.2,1);}
.hr-verdict.go{background:radial-gradient(130% 150% at 0% 0%,#24873D 0%,#1E7B34 50%,#176A2B 100%);}
.hr-verdict.caution{background:radial-gradient(130% 150% at 0% 0%,#D2420A 0%,#C93400 50%,#AE2D00 100%);}
.hr-verdict.stop{background:radial-gradient(130% 150% at 0% 0%,#E0122A 0%,#D70015 50%,#B90012 100%);}
.hr-v-top{display:flex;justify-content:space-between;gap:16px;align-items:flex-start;}
.hr-v-word{display:flex;align-items:center;gap:12px;font-size:34px;font-weight:650;letter-spacing:-0.025em;line-height:1.08;}
.hr-v-icon{flex:none;width:38px;height:38px;border-radius:50%;background:rgba(255,255,255,.2);display:inline-flex;align-items:center;justify-content:center;font-size:20px;font-weight:700;}
.hr-v-score{text-align:right;flex:none;}
.hr-v-score .n{font-size:60px;font-weight:650;letter-spacing:-0.045em;line-height:.9;}
.hr-v-score .c{font-size:13px;color:rgba(255,255,255,.88);margin-top:6px;}
.hr-v-line{font-size:19px;line-height:1.36;letter-spacing:-0.01em;margin:16px 0 0;color:#fff;max-width:44ch;}
.hr-v-ctx{font-size:14px;color:rgba(255,255,255,.88);margin:8px 0 0;}
.hr-v-stats{display:grid;grid-template-columns:repeat(2,minmax(0,1fr));gap:14px 16px;margin-top:22px;padding-top:16px;border-top:1px solid rgba(255,255,255,.28);}
.hr-v-stats .v{font-size:24px;font-weight:600;letter-spacing:-0.015em;}
.hr-v-stats .l{font-size:12.5px;color:rgba(255,255,255,.88);margin-top:2px;}
.hr-v-bars{display:grid;grid-template-columns:repeat(4,minmax(0,1fr));gap:12px 14px;margin-top:20px;}
.hr-v-bar .t{display:flex;justify-content:space-between;font-size:12.5px;color:rgba(255,255,255,.92);}
.hr-v-bar .track{height:6px;border-radius:3px;background:rgba(255,255,255,.26);margin-top:6px;}
.hr-v-bar .fill{height:6px;border-radius:3px;background:#fff;}
@media (prefers-reduced-motion:reduce){.hr-verdict{animation:none;}}

/* rows */
.hr-rows{margin-top:14px;}
.hr-row{display:grid;grid-template-columns:132px 1fr;gap:16px;padding:16px 0;border-top:1px solid var(--hr-line-soft);}
.hr-row:first-child{border-top:none;}
.hr-sev{display:flex;align-items:center;gap:8px;font-size:13px;font-weight:600;color:var(--hr-ink);}
.hr-topic{font-size:13px;color:var(--hr-ink-2);margin-top:4px;}
.hr-row-title{font-size:16px;font-weight:600;line-height:1.35;color:var(--hr-ink);letter-spacing:-0.01em;}
.hr-row-detail{font-size:14.5px;line-height:1.5;color:var(--hr-ink-2);margin-top:4px;}
.hr-row-src{font-size:12px;color:var(--hr-ink-3);margin-top:6px;}

/* meters */
.hr-meter{display:grid;grid-template-columns:150px 1fr 44px;align-items:center;gap:12px;padding:7px 0;font-size:14px;color:var(--hr-ink);}
.hr-meter .track{height:8px;border-radius:4px;background:#EEF4FD;}
.hr-meter .fill{height:8px;border-radius:4px;background:var(--hr-accent);}
.hr-meter .num{text-align:right;font-variant-numeric:tabular-nums;color:var(--hr-ink);}
.hr-facts{display:grid;grid-template-columns:repeat(2,1fr);gap:18px 16px;margin-top:20px;padding-top:18px;border-top:1px solid var(--hr-line-soft);}
.hr-facts .v{font-size:24px;font-weight:600;letter-spacing:-0.02em;color:var(--hr-ink);}
.hr-facts .l{font-size:12.5px;color:var(--hr-ink-2);margin-top:2px;line-height:1.35;}

/* alternatives */
[class*="st-key-alt_"]{background:var(--hr-surface);border-radius:22px;padding:22px 22px 20px;}
.hr-alt{padding:0;}
.hr-alt .r{font-size:13px;color:var(--hr-ink-2);}
.hr-alt .s{font-size:21px;font-weight:600;letter-spacing:-0.018em;color:var(--hr-ink);margin-top:2px;}
.hr-alt .sc{display:flex;align-items:baseline;gap:8px;margin-top:14px;}
.hr-alt .sc .n{font-size:40px;font-weight:650;letter-spacing:-0.04em;color:var(--hr-ink);line-height:1;}
.hr-alt .sc .c{font-size:13px;color:var(--hr-ink-2);}
.hr-alt .why{font-size:14px;line-height:1.45;color:var(--hr-ink-2);margin:10px 0 4px;min-height:42px;}
.hr-chip{display:inline-flex;align-items:center;gap:7px;font-size:13px;font-weight:600;color:var(--hr-ink);}
.hr-chip .ic{width:18px;height:18px;border-radius:50%;display:inline-flex;align-items:center;justify-content:center;color:#fff;font-size:11px;font-weight:700;}

/* comparison table */
.hr-table{width:100%;margin-top:16px;}
.hr-tr{display:grid;grid-template-columns:minmax(180px,1.4fr) minmax(150px,1.5fr) 90px 110px 100px 205px;align-items:center;gap:14px;padding:11px 0;border-top:1px solid var(--hr-line-soft);font-size:14px;color:var(--hr-ink);}
.hr-tr.head{border-top:none;font-size:12.5px;color:var(--hr-ink-2);padding-bottom:6px;}
.hr-tr .rg{font-weight:600;letter-spacing:-0.01em;}
.hr-tr .st{font-size:12.5px;color:var(--hr-ink-2);font-weight:400;margin-top:1px;}
.hr-tr .num{font-variant-numeric:tabular-nums;text-align:right;}
.hr-tr.sel{background:linear-gradient(90deg,rgba(0,113,227,.06),rgba(0,113,227,0));border-radius:10px;}
.hr-bar{position:relative;height:8px;border-radius:4px;background:#EDEDF0;}
.hr-bar .fill{position:absolute;left:0;top:0;height:8px;border-radius:4px;background:#AEAEB2;}
.hr-bar .fill.sel{background:var(--hr-accent);}
.hr-bar .tick{position:absolute;top:-3px;width:1px;height:14px;background:#C7C7CC;}
.hr-scoretext{display:flex;align-items:center;gap:10px;}
.hr-scoretext b{font-variant-numeric:tabular-nums;font-weight:600;min-width:24px;text-align:right;}

/* legend */
.hr-legend{display:flex;flex-wrap:wrap;align-items:center;gap:8px 18px;font-size:12.5px;color:var(--hr-ink-2);margin:2px 0 4px;}
.hr-grad{display:inline-flex;align-items:center;gap:8px;}
.hr-grad .bar{width:150px;height:8px;border-radius:4px;}
.hr-sw{display:inline-block;width:12px;height:12px;border-radius:3px;margin-right:2px;vertical-align:-2px;}
.hr-key{display:inline-flex;align-items:center;gap:6px;}
.hr-key .o{width:9px;height:9px;border-radius:50%;display:inline-block;}
.hr-empty{font-size:15px;color:var(--hr-ink-2);margin:6px 0 0;}
.hr-foot{font-size:12.5px;color:var(--hr-ink-3);margin-top:48px;padding-top:18px;border-top:1px solid rgba(0,0,0,.08);line-height:1.6;}
[data-testid="stButtonGroup"] button[data-variant="segmented_control"] p{word-break:normal;overflow-wrap:normal;hyphens:none;}
@media (max-width: 640px){
  [data-testid="stButtonGroup"] [role="radiogroup"]{grid-auto-flow:row;grid-template-columns:repeat(2,minmax(0,1fr));}
  .hr-v-word{font-size:27px;}
  .hr-v-score .n{font-size:48px;}
  .hr-pill{font-size:12px;padding:4px 10px;}
  .hr-hero h1{font-size:34px;}
  .hr-hero p{font-size:18px;}
  .hr-h2{font-size:24px;}
}
@media (max-width: 900px){
  .hr-tr{grid-template-columns:1.4fr 1.6fr 80px;}
  .hr-tr .hide-sm{display:none;}
  .hr-row{grid-template-columns:1fr;gap:6px;}
  .hr-meter{grid-template-columns:110px 1fr 40px;}
}
</style>
""",
    unsafe_allow_html=True,
)

if LEGACY_LAYOUT:
    _sel = []
    for k in CARD_KEYS:
        _sel += [f'[data-testid="stVerticalBlockBorderWrapper"]:has(> div > .st-key-{k})',
                 f'[data-testid="stVerticalBlockBorderWrapper"]:has(> .st-key-{k})']
    _sel += ['[data-testid="stVerticalBlockBorderWrapper"]:has(> div > [class*="st-key-alt_"])',
             '[data-testid="stVerticalBlockBorderWrapper"]:has(> [class*="st-key-alt_"])']
    st.markdown(
        "<style>" + ",".join(_sel) + "{background:#FFFFFF;border:none !important;border-radius:24px;padding:22px 24px;}"
        + ".st-key-planner,.st-key-mapcard,.st-key-constraints,.st-key-profile,.st-key-compare,.st-key-shortlist,"
        + '[class*="st-key-alt_"]{background:transparent !important;padding:0 !important;border-radius:0 !important;}</style>',
        unsafe_allow_html=True,
    )

# ------------------------------------------------------------------ nav + hero
if live_ok:
    pill = (f'<span class="hr-pill"><span class="hr-dot" style="background:#30A14E"></span>'
            f'Live NESO data, {london_time(live["from"])} to {london_time(live["to"])}</span>')
else:
    pill = ('<span class="hr-pill"><span class="hr-dot" style="background:#AEAEB2"></span>'
            'Live data offline</span>')
html_block("""
<div style="display:flex;flex-wrap:wrap;align-items:center;gap:56px;padding:36px 0 20px">
  <img src="app/static/front_row_logo.png" alt="Front Row Data Crew logo" style="width:250px;height:auto;flex:none">
  <div style="flex:1;min-width:320px">
    <div style="font-size:64px;font-weight:700;letter-spacing:-0.03em;line-height:1.05;color:#1D2B3A">UK data centre siting</div>
    <div style="font-size:20px;color:#6E6E73;margin-top:26px">Front Row Data Crew · Front row seats, back-end servers.</div>
    <div style="font-size:23px;color:#1D1D1F;margin-top:26px">Where can Britain's grid power a new data centre, and what constraints would it face?</div>
    <div style="font-size:20px;color:#6E6E73;margin-top:26px">Spatial Analysis of Energy Systems</div>
</div>
  </div>
</div>
""")
html_block(
    f"""<div class="hr-nav"><div class="hr-brand"><span class="hr-mark"><i style="height:5px"></i><i style="height:8px"></i><i style="height:11px"></i></span>Headroom</div>{pill}</div>
<div class="hr-hero"><h1>Find where Britain's grid can power your next data centre.</h1>
<p>Pick a site and a size. Headroom weighs regional carbon intensity, grid capacity, water stress and latency, then says whether to build.</p></div>"""
)

# ------------------------------------------------------------------ planner + map
left, right = st.columns([0.92, 1.08], gap="large")

with left:
    with card("planner"):
        html_block('<h2 class="hr-h2">Where would you build, and how big?</h2>')
        order = sorted(sites, key=lambda s: (sites[s]["region_id"], sites[s]["site"]))
        st.selectbox(
            "Site",
            options=order,
            key="site_id",
            format_func=lambda s: f"{sites[s]['site']}  ({regions[int(sites[s]['region_id'])]['region']})",
        )
        segmented(
            "Size of the data centre",
            list(E.BUCKETS),
            key="bucket",
            format_func=lambda k: f"{E.BUCKETS[k].label} {E.BUCKETS[k].it_mw:g}{chr(160)}MW",
        )
        bucket = E.BUCKETS[ss["bucket"]]
        pue = float(ss["pue"])
        util = float(ss["util"]) / 100
        html_block(
            f'<p class="hr-help">{esc(bucket.blurb)} {bucket.it_mw:g} MW of IT load draws about '
            f'{E.fmt_mw(bucket.it_mw * pue)} from the grid at a PUE of {pue:.2f}.</p>'
        )
        with st.expander("Change the assumptions"):
            st.slider("Power usage effectiveness (PUE)", 1.10, 1.80, step=0.05, key="pue", format="%.2f",
                      help="Total facility power divided by IT power. New UK builds typically target 1.2 to 1.4.")
            st.slider("Average utilisation", 30, 100, step=5, key="util", format="%d%%",
                      help="Average load as a share of capacity across a year. Used for energy and emissions.")
        call(st.button, "Add this site to the map", type="primary", on_click=add_current, **full_width(st.button))

    site = sites[ss["site_id"]]
    region = regions[int(site["region_id"])]
    a = E.assess(site, region, bucket, ci_map, zones, pue, util, gb_ci, gb_label)

    comps = a.components
    bars = "".join(
        f'<div class="hr-v-bar"><div class="t"><span>{label}</span><span>{comps[k]:.0f}</span></div>'
        f'<div class="track"><div class="fill" style="width:{max(2, comps[k]):.0f}%"></div></div></div>'
        for k, label in [("carbon", "Carbon"), ("grid", "Grid"), ("water", "Water"), ("latency", "Latency")]
    )
    html_block(
        f"""<div class="hr-verdict {a.verdict}" role="status" aria-live="polite">
  <div class="hr-v-top">
    <div><div class="hr-v-word"><span class="hr-v-icon" aria-hidden="true">{VERDICT_ICON[a.verdict]}</span>{E.VERDICT_LABEL[a.verdict]}</div>
    <p class="hr-v-ctx">{esc(site['site']) if region['region'] in site['site'] else esc(site['site'] + ', ' + region['region'])}</p></div>
    <div class="hr-v-score"><div class="n">{a.score:.0f}</div><div class="c">out of 100</div></div>
  </div>
  <p class="hr-v-line">{esc(a.headline)}</p>
  <div class="hr-v-stats">
    <div><div class="v">{E.fmt_mw(a.grid_mw)}</div><div class="l">Drawn from the grid</div></div>
    <div><div class="v">{a.annual_gwh:,.0f} GWh</div><div class="l">Electricity a year</div></div>
    <div><div class="v">{E.fmt_kt(a.annual_kt)}</div><div class="l">CO&#8322; a year</div></div>
    <div><div class="v">{E.fmt_ms(a.rtt_ms)}</div><div class="l">Round trip to London</div></div>
  </div>
  <div class="hr-v-bars">{bars}</div>
</div>"""
    )


def build_map(mode: str) -> go.Figure:
    fig = go.Figure()
    ids = list(range(1, 15))
    lat = [regions[i]["lat"] for i in ids]
    lon = [regions[i]["lon"] for i in ids]

    # Quiet basemap: Great Britain in mid grey, neighbours lighter.
    fig.add_trace(go.Choropleth(
        locations=["IRL", "FRA", "BEL", "NLD", "IMN"], locationmode="ISO-3", z=[0] * 5,
        colorscale=[[0, "#F0F0F3"], [1, "#F0F0F3"]], showscale=False, marker_line_width=0, hoverinfo="skip"))

    if mode in ("Carbon", "Live carbon", "Grid headroom"):
        if mode == "Grid headroom":
            vals = {i: int(regions[i]["grid_index"]) for i in ids}
            fills = [GRID_RAMP[vals[i]] for i in ids]
            labels = [f"{vals[i]}" for i in ids]
            z = [6 - vals[i] for i in ids]
            scale = [[k / 4, GRID_RAMP[5 - k]] for k in range(5)]
            zmin, zmax = 1, 5
            detail = [f"Grid headroom {vals[i]} of 5, {regions[i]['grid_position'].lower()}" for i in ids]
        else:
            if mode == "Live carbon" and live_ok:
                vals = {i: live["regions"][i]["forecast"] for i in ids}
                detail = [f"{vals[i]:.0f} gCO\u2082/kWh now ({live['regions'][i]['index']})" for i in ids]
            else:
                vals = {i: ci_map[i] for i in ids}
                detail = [f"{vals[i]:.0f} gCO\u2082/kWh average" for i in ids]
            fills = [ramp_color(vals[i]) for i in ids]
            labels = [f"{vals[i]:.0f}" for i in ids]
            z = [min(vals[i], CARBON_MAX) for i in ids]
            scale = [[k / (len(CARBON_RAMP) - 1), c] for k, c in enumerate(CARBON_RAMP)]
            zmin, zmax = 0, CARBON_MAX
        custom = [[regions[i]["region"], detail[k], regions[i]["water_stress"]] for k, i in enumerate(ids)]
        hover = "<b>%{customdata[0]}</b><br>%{customdata[1]}<br>Water stress: %{customdata[2]}<extra></extra>"
        if boundaries:
            fig.add_trace(go.Choropleth(
                geojson=boundaries, locations=ids, z=z, featureidkey="properties.region_id",
                colorscale=scale, zmin=zmin, zmax=zmax, showscale=False,
                marker_line_color="#FFFFFF", marker_line_width=1.2, customdata=custom, hovertemplate=hover))
            fig.add_trace(go.Scattergeo(
                lat=lat, lon=lon, mode="text", text=labels, hoverinfo="skip",
                textfont=dict(family=FONT, size=12, color=[text_on(f) for f in fills])))
        else:
            fig.add_trace(go.Scattergeo(
                lat=lat, lon=lon, mode="markers+text", text=labels, textposition="middle center",
                marker=dict(size=[26 if i == 13 else 38 for i in ids], color=fills, opacity=1,
                            line=dict(width=2, color="#FFFFFF")),
                textfont=dict(family=FONT, size=12, color=[text_on(f) for f in fills]),
                customdata=custom, hovertemplate=hover))
    else:
        d = tables["dsit"]
        sizes = [max(12.0, min(84.0, 2.6 * (mw ** 0.5))) for mw in d.it_mw]
        fig.add_trace(go.Scattergeo(
            lat=d.lat, lon=d.lon, mode="markers+text",
            text=[f"{mw:,.0f} MW" if mw >= 100 else "" for mw in d.it_mw],
            textposition=["bottom center" if mw > 500 else "middle left" for mw in d.it_mw],
            textfont=dict(family=FONT, size=12, color=INK),
            marker=dict(size=sizes, color="rgba(0,113,227,0.16)", line=dict(width=1.5, color=ACCENT)),
            customdata=list(zip(d.itl1_region, d.it_mw)),
            hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]:,.0f} MW of colocation IT load (DSIT, autumn 2024)<extra></extra>"))

    lm = tables["landmarks"]
    for status, sym, size, color, line in [("Operating", "circle", 9, INK, "#FFFFFF"), ("Planned", "circle", 9, "#FFFFFF", INK)]:
        part = lm[lm.status == status]
        fig.add_trace(go.Scattergeo(
            lat=part.lat, lon=part.lon, mode="markers",
            marker=dict(size=size, symbol=sym, color=color, line=dict(width=1.6, color=line)),
            customdata=list(zip(part.name, part.status, part.note)),
            hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]}<br>%{customdata[2]}<extra></extra>"))

    if ss["shortlist"]:
        pts = []
        for sid, bk in ss["shortlist"]:
            s = sites[sid]
            r = regions[int(s["region_id"])]
            x = E.assess(s, r, E.BUCKETS[bk], ci_map, zones, pue, util, gb_ci, gb_label)
            pts.append((s["lat"], s["lon"], VERDICT_COLOR[x.verdict],
                        f"{s['site']}", f"{E.BUCKETS[bk].label}, {E.fmt_mw(x.grid_mw)}", f"{x.score:.0f}", E.VERDICT_LABEL[x.verdict]))
        fig.add_trace(go.Scattergeo(
            lat=[p[0] for p in pts], lon=[p[1] for p in pts], mode="markers",
            marker=dict(size=15, color=[p[2] for p in pts], line=dict(width=2.5, color="#FFFFFF")),
            customdata=[p[3:] for p in pts],
            hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]}<br>%{customdata[3]}, score %{customdata[2]}<extra></extra>"))

    fig.add_trace(go.Scattergeo(
        lat=[site["lat"]], lon=[site["lon"]], mode="markers" if mode == "Data centres" else "markers+text",
        text=[site["site"].split(",")[0]],
        textposition="top center", textfont=dict(family=FONT, size=13, color=INK, **BOLD),
        marker=dict(size=23, symbol="star", color=VERDICT_COLOR[a.verdict], line=dict(width=2, color="#FFFFFF")),
        customdata=[[site["site"], E.VERDICT_LABEL[a.verdict], f"{a.score:.0f}"]],
        hovertemplate="<b>%{customdata[0]}</b><br>%{customdata[1]}, score %{customdata[2]}<extra></extra>"))

    fig.update_geos(
        scope="europe", resolution=50, projection_type="mercator",
        lataxis_range=[49.85, 59.05], lonaxis_range=[-8.1, 2.2],
        showland=True, landcolor="#E3E3E8", showocean=False, showlakes=False, showrivers=False,
        showcountries=True, countrycolor="#FFFFFF", countrywidth=1.2, showcoastlines=False,
        showframe=False, bgcolor="rgba(0,0,0,0)")
    fig.update_layout(
        height=780, margin=dict(l=0, r=0, t=0, b=0), paper_bgcolor="rgba(0,0,0,0)", showlegend=False,
        dragmode=False, font=dict(family=FONT, color=INK),
        hoverlabel=dict(bgcolor="#FFFFFF", bordercolor=LINE, font=dict(family=FONT, size=13, color=INK), align="left"))
    return fig


with right:
    with card("mapcard"):
        modes = MAP_MODES if live_ok else [m for m in MAP_MODES if m != "Live carbon"]
        if ss["map_mode"] not in modes:
            ss["map_mode"] = "Carbon"
        segmented("Map layer", modes, key="map_mode", label_visibility="collapsed")
        mode = ss["map_mode"]
        grad = "linear-gradient(90deg," + ",".join(CARBON_RAMP) + ")"
        keys = ('<span class="hr-key"><span class="o" style="background:#1D1D1F"></span>Operating data centre</span>'
                '<span class="hr-key"><span class="o" style="background:#fff;border:1.6px solid #1D1D1F;box-sizing:border-box"></span>Planned or AI Growth Zone site</span>'
                '<span class="hr-key"><span style="font-size:14px;line-height:1">&#9733;</span>Your site</span>')
        if mode == "Carbon":
            head = "Darker regions emit more carbon for every unit of electricity."
            sub = f"Average gCO&#8322;/kWh. {esc(baseline_label)}."
            legend = f'<span class="hr-grad">0<span class="bar" style="background:{grad}"></span>300 g</span>'
        elif mode == "Live carbon":
            head = f"This is the grid between {london_time(live['from'])} and {london_time(live['to'])} today."
            sub = "Forecast gCO&#8322;/kWh for the current half-hour from the NESO Carbon Intensity API. Scores still use the averages."
            legend = f'<span class="hr-grad">0<span class="bar" style="background:{grad}"></span>300 g</span>'
        elif mode == "Grid headroom":
            head = "Darker regions have less spare grid capacity for large loads."
            sub = "Headroom index from 1 (least) to 5 (most), judged from the evidence listed under each region."
            legend = "".join(f'<span><span class="hr-sw" style="background:{GRID_RAMP[k]}"></span>{k}</span>' for k in range(1, 6))
        else:
            head = "London holds two thirds of Britain's colocation capacity."
            sub = "Circles show colocation IT load by region. DSIT estimate, autumn 2024, 1.6 GW in total."
            legend = ""
        html_block(f'<h3 class="hr-h3">{head}</h3><p class="hr-sub">{sub}</p>'
                f'<div class="hr-legend" style="margin-top:10px">{legend}{keys}</div>')
        call(
            st.plotly_chart, build_map(mode), theme=None, key="map", **full_width(st.plotly_chart),
            config={"displayModeBar": False, "scrollZoom": False, "doubleClick": False,
                    "topojsonURL": "app/static/", "responsive": True})

# ------------------------------------------------------------------ constraints + region profile
html_block('<div class="hr-section"></div>')
c_left, c_right = st.columns([1.25, 0.75], gap="large")
with c_left:
    with card("constraints"):
        issues = sum(1 for c in a.constraints if c.severity in ("high", "medium"))
        strengths = sum(1 for c in a.constraints if c.severity == "good")
        if issues:
            head = (f"This build has {words(issues).lower()} issue{'s' if issues != 1 else ''} to plan for "
                    f"and {words(strengths).lower()} strength{'s' if strengths != 1 else ''}.")
        else:
            head = f"Nothing serious stands in the way, and the site has {words(strengths).lower()} clear strengths."
        rows = []
        for c in a.constraints:
            label, color = SEVERITY[c.severity]
            src = f'<div class="hr-row-src">Source: {esc(c.source)}</div>' if c.source else ""
            rows.append(
                f'<div class="hr-row"><div><div class="hr-sev"><span class="hr-dot" style="background:{color}"></span>{label}</div>'
                f'<div class="hr-topic">{esc(c.topic)}</div></div>'
                f'<div><div class="hr-row-title">{esc(c.title)}</div><div class="hr-row-detail">{esc(c.detail)}</div>{src}</div></div>'
            )
        html_block(f'<h2 class="hr-h2">{head}</h2><div class="hr-rows">{"".join(rows)}</div>')

with c_right:
    with card("profile"):
        shares = E.mix_shares(region)
        shown = [(k, v) for k, v in sorted(shares.items(), key=lambda kv: -kv[1]) if v >= 0.5]
        top = [E.FUEL_NAMES[k] for k, _ in shown[:2]]
        head = f"{region['region']} runs mostly on {' and '.join(top)}." if top else f"{region['region']} at a glance."
        meters = "".join(
            f'<div class="hr-meter"><span>{esc(E.SHORT_FUEL[k])}</span>'
            f'<div class="track"><div class="fill" style="width:{max(1.5, v):.1f}%"></div></div>'
            f'<span class="num">{v:.0f}%</span></div>'
            for k, v in shown
        )
        live_val = f'{live["regions"][int(region["region_id"])]["forecast"]:.0f} g' if live_ok else "Offline"
        live_lbl = f"Live, {london_time(live['from'])} to {london_time(live['to'])}" if live_ok else "Live value unavailable"
        below = float(region.get("share_halfhours_below_50g", 0) or 0)
        facts = (
            f'<div><div class="v">{a.ci:.0f} g</div><div class="l">Average gCO&#8322;/kWh</div></div>'
            f'<div><div class="v">{live_val}</div><div class="l">{live_lbl}</div></div>'
            f'<div><div class="v">{below:.0%}</div><div class="l">Half-hours below 50 g</div></div>'
            f'<div><div class="v">{int(region["grid_index"])} of 5</div><div class="l">Grid headroom index</div></div>'
        )
        html_block(
            f'<h2 class="hr-h2" style="font-size:24px">{esc(head)}</h2>'
            f'<p class="hr-sub">Share of modelled supply, NESO Carbon Intensity API. Network operator: {esc(region["dno"])}.</p>'
            f'<div style="margin-top:14px">{meters}</div><div class="hr-facts">{facts}</div>'
        )

# ------------------------------------------------------------------ alternatives
rows_all = E.region_rows(tables, bucket, ci_map, zones, pue, util, gb_ci, gb_label)
better = [r for r in rows_all if int(r.region["region_id"]) != int(region["region_id"]) and r.score > a.score + 0.5][:3]
html_block('<div class="hr-section"></div>')
if better:
    html_block(f'<h2 class="hr-h2">{"These regions suit" if len(better) > 1 else "This region suits"} the same build better.</h2>'
            f'<p class="hr-sub">Best candidate site in each region for {E.article(E.fmt_mw(a.grid_mw))} {E.fmt_mw(a.grid_mw)} {esc(bucket.noun)} build, with your assumptions.</p>')
    cols = st.columns(3, gap="medium")
    for col, alt in zip(cols, better):
        saving = a.annual_kt - alt.annual_kt
        here = esc(site['site'].split(',')[0])
        if a.annual_kt > 0.05 and saving > 0 and saving / a.annual_kt >= 0.995:
            why = f"Cuts emissions by {E.fmt_kt(saving)} a year, almost all of what {here} would emit."
        elif a.annual_kt > 0.05 and saving > 0:
            why = f"Cuts emissions by {E.fmt_kt(saving)} a year, {saving / a.annual_kt:.0%} less than {here}."
        elif saving < -0.05:
            why = f"Adds {E.fmt_kt(-saving)} of CO&#8322; a year, but scores higher on grid and other factors."
        else:
            why = "Similar emissions, with a stronger grid and siting case."
        with col:
            with card(f"alt_{alt.site['site_id']}"):
                html_block(
                    f'<div class="hr-alt"><div class="r">{esc(alt.region["region"])}</div><div class="s">{esc(alt.site["site"])}</div>'
                    f'<div class="sc"><span class="n">{alt.score:.0f}</span><span class="c">out of 100</span></div>'
                    f'<div style="margin-top:8px"><span class="hr-chip"><span class="ic" style="background:{VERDICT_COLOR[alt.verdict]}">{VERDICT_ICON[alt.verdict]}</span>{E.VERDICT_LABEL[alt.verdict]}</span></div>'
                    f'<p class="why">{why}</p></div>'
                )
                call(st.button, f"Try {alt.site['site'].split(',')[0]}", key=f"try_{alt.site['site_id']}",
                     on_click=choose_site, args=(alt.site["site_id"],), type="secondary", **full_width(st.button))
else:
    html_block(f'<h2 class="hr-h2">No other region beats {esc(site["site"].split(",")[0])} for this build.</h2>'
            f'<p class="hr-sub">It is already the strongest candidate on the list for {E.article(E.fmt_mw(a.grid_mw))} {E.fmt_mw(a.grid_mw)} {esc(bucket.noun)} build.</p>')

# ------------------------------------------------------------------ comparison table
html_block('<div class="hr-section"></div>')
with card("compare"):
    head = (f'<div class="hr-tr head"><div>Region and best site</div><div>Score</div><div class="num hide-sm">gCO&#8322;/kWh</div>'
            f'<div class="num hide-sm">kt CO&#8322; a year</div><div class="num hide-sm">Grid headroom</div><div class="hide-sm">Verdict</div></div>')
    body = []
    for r in rows_all:
        sel = int(r.region["region_id"]) == int(region["region_id"])
        body.append(
            f'<div class="hr-tr{" sel" if sel else ""}"><div><div class="rg">{esc(r.region["region"])}</div><div class="st">{esc(r.site["site"])}</div></div>'
            f'<div class="hr-scoretext"><b>{r.score:.0f}</b><div class="hr-bar" style="flex:1"><div class="fill{" sel" if sel else ""}" style="width:{r.score:.1f}%"></div>'
            f'<span class="tick" style="left:50%"></span><span class="tick" style="left:70%"></span></div></div>'
            f'<div class="num hide-sm">{r.ci:.0f}</div><div class="num hide-sm">{E.fmt_kt(r.annual_kt).replace(" kt", "")}</div>'
            f'<div class="num hide-sm">{int(r.region["grid_index"])} of 5</div>'
            f'<div class="hide-sm"><span class="hr-chip"><span class="ic" style="background:{VERDICT_COLOR[r.verdict]}">{VERDICT_ICON[r.verdict]}</span>{E.VERDICT_LABEL[r.verdict]}</span></div></div>'
        )
    html_block(
        f'<h2 class="hr-h2">Here is how every region scores for {E.article(E.fmt_mw(a.grid_mw))} {E.fmt_mw(a.grid_mw)} {esc(bucket.noun)} build.</h2>'
        f'<p class="hr-sub">Each region is represented by its best candidate site. Tick marks show the thresholds at 50 and 70.</p>'
        f'<div class="hr-table">{head}{"".join(body)}</div>'
    )

# ------------------------------------------------------------------ shortlist
html_block('<div class="hr-section"></div>')
with card("shortlist"):
    items = ss["shortlist"]
    if not items:
        html_block('<h2 class="hr-h2">Sites you add will appear here and on the map.</h2>'
                '<p class="hr-empty">Use "Add this site to the map" to build a shortlist and compare options side by side.</p>')
    else:
        n = len(items)
        html_block(f'<h2 class="hr-h2">You have added {words(n).lower()} site{"s" if n != 1 else ""} to the map.</h2>')
        for idx, (sid, bk) in enumerate(list(items)):
            s = sites[sid]
            r = regions[int(s["region_id"])]
            x = E.assess(s, r, E.BUCKETS[bk], ci_map, zones, pue, util, gb_ci, gb_label)
            c1, c2 = call(st.columns, [12, 2], vertical_alignment="center")
            with c1:
                html_block(
                    f'<div class="hr-tr" style="grid-template-columns:minmax(170px,1.6fr) 150px 120px minmax(150px,1fr);border-top:{"none" if idx == 0 else "1px solid #E8E8ED"}">'
                    f'<div><div class="rg">{esc(s["site"])}</div><div class="st">{esc(r["region"])}</div></div>'
                    f'<div>{esc(E.BUCKETS[bk].label)}, {E.fmt_mw(x.grid_mw)}</div>'
                    f'<div class="num">{x.score:.0f} of 100</div>'
                    f'<div><span class="hr-chip"><span class="ic" style="background:{VERDICT_COLOR[x.verdict]}">{VERDICT_ICON[x.verdict]}</span>{E.VERDICT_LABEL[x.verdict]}</span></div></div>'
                )
            with c2:
                st.button("Remove", key=f"rm_{idx}_{sid}_{bk}", on_click=remove_item, args=(idx,), type=TERTIARY)

# ------------------------------------------------------------------ method and sources
html_block('<div class="hr-section"></div>')
with st.expander("See how the score works and where the data comes from"):
    w = bucket.weights
    st.markdown(
        f"""
**Score.** Each site gets four scores out of 100, weighted by size. For {E.article(bucket.noun)} {bucket.noun} build the weights are
carbon {w['carbon']:.0%}, grid {w['grid']:.0%}, latency {w['latency']:.0%} and water {w['water']:.0%}.
Larger builds weight the grid more and latency less.

| Factor | How it is scored |
|---|---|
| Carbon | 100 at 0 gCO₂/kWh, falling to 0 at 300 g. Uses {baseline_label}. |
| Grid | Regional headroom index from 1 to 5 against the index each size needs (edge 1, colocation 2, hyperscale 3, AI campus 4). Sites inside an AI Growth Zone gain one point for 100 MW and larger builds, unless the zone's known capacity is too small. |
| Latency | 100 minus 7 points per millisecond of estimated round trip to London's internet exchanges (straight-line distance, 1.5 route factor, 200 km per ms in fibre). |
| Water | Low stress 100, mixed 65, serious 35, from the Environment Agency's 2021 classification (England only). |

**Verdict.** Suitable needs a score of 70 or more and enough grid headroom for the size. Scores from 50 are
suitable with constraints. Below 50, or two or more headroom points short, the site is not recommended.

**Energy and emissions.** Grid import is IT load times PUE. Annual energy is grid import times utilisation
times 8,760 hours. Emissions use the regional average intensity, and household comparisons use Ofgem's
2,500 kWh typical medium household from July 2026.

**Limits.** The grid headroom index is a judgement from public evidence, not a DNO headroom figure.
Check the operator's network capacity map and request a budget estimate before committing to a site.
NESO's regional model assigns local generation to local demand, so export regions such as North
Scotland can read close to zero. The July to December window runs a few per cent above an annual mean.

**Sources**

- [NESO Carbon Intensity API](https://carbonintensity.org.uk): regional intensity, generation mix and live data
- [DSIT estimate of data centre capacity, 2024](https://www.gov.uk/government/publications/estimate-of-data-centre-capacity-great-britain-2024): existing colocation capacity by region
- [DSIT AI Growth Zones](https://www.gov.uk/government/collections/ai-growth-zones): zone locations and power ambitions
- [Environment Agency water stressed areas, 2021](https://www.gov.uk/government/publications/water-stressed-areas-2021-classification): water stress
- [Ofgem data centre connection reforms, 2026](https://www.ofgem.gov.uk/consultation/proposed-data-centre-connection-reforms): connection queue
- [GLA on West London grid capacity](https://www.london.gov.uk/who-we-are/what-london-assembly-does/london-assembly-press-releases/data-centres-delay-housing-delivery): West London constraints
- [Scottish Government energy statistics](https://www.gov.scot/publications/energy-statistics-for-scotland-q4-2024/pages/electricity-exports/): Scottish exports
- [NESO DNO licence area boundaries](https://www.neso.energy/data-portal/gis-boundaries-gb-dno-license-areas): map regions, downloaded on first run
"""
    )
    refresh_col, note_col = call(st.columns, [1, 2], vertical_alignment="center")
    with refresh_col:
        if st.button("Refresh the baseline from NESO", type="secondary"):
            try:
                data = E.fetch_trailing_year()
                ss["trailing"] = data
                TRAILING_FILE.write_text(json.dumps({**data, "ci": {str(k): v for k, v in data["ci"].items()}}))
                st.rerun()
            except Exception as exc:
                st.warning(f"The NESO data portal did not return a usable 12-month average ({exc}). "
                           "Headroom is still using the bundled baseline. Check your connection and try again.")
    with note_col:
        st.caption("Pulls a trailing 12-month average for each region from the NESO data portal and saves it for future runs.")

html_block(
    '<div class="hr-foot">Headroom is a screening tool for early site selection. Carbon data: NESO Carbon Intensity API. '
    'Capacity: DSIT. Water: Environment Agency. Policy: DSIT, Ofgem, GLA. Map boundaries: Natural Earth'
    f'{", NESO DNO licence areas" if boundaries else ""}.</div>'
)

TEAM = ["Valerio Teducci", "Kakuhu Matondo", "Alessia Beli"]
html_block(f'<div class="hr-foot" style="border-top:none;margin-top:0;padding-top:0">Built by {", ".join(TEAM)}.</div>')