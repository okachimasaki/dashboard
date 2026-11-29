"""
Japan Economy Dashboard (Streamlit)

Question: Japan has escaped deflation - but are wages keeping up with prices,
and how are the yen, interest rates and growth responding?

Data are refreshed daily by GitHub Actions (fetch_data.py) and committed to
data/. Streamlit Cloud redeploys automatically on each commit.
"""

import json
from datetime import datetime
from pathlib import Path
from zoneinfo import ZoneInfo

import pandas as pd
import plotly.graph_objects as go
import streamlit as st

DATA = Path(__file__).parent / "data"
BLUE, ORANGE, GRAY = "#257de0", "#f47230", "#8a8a8a"

st.set_page_config(page_title="Japan Economy Dashboard", layout="wide")


# ----------------------------------------------------------------- loading
@st.cache_data(ttl=600)
def load(name):
    p = DATA / f"{name}.csv"
    if not p.exists():
        return pd.DataFrame()
    return pd.read_csv(p, index_col="date", parse_dates=True)


@st.cache_data(ttl=600)
def load_meta():
    p = DATA / "metadata.json"
    return json.loads(p.read_text()) if p.exists() else {}


meta = load_meta()
series_meta = meta.get("series", {})


def fmt_time(iso):
    if not iso:
        return "—"
    t = datetime.fromisoformat(iso)
    return (f"{t.astimezone(ZoneInfo('UTC')):%Y-%m-%d %H:%M} UTC "
            f"({t.astimezone(ZoneInfo('Asia/Tokyo')):%Y-%m-%d %H:%M} JST / "
            f"{t.astimezone(ZoneInfo('America/Chicago')):%H:%M} Chicago)")


# ----------------------------------------------------------------- header
st.title("Japan Economy Dashboard")
st.markdown(
    "**Question:** Japan has escaped deflation — but are wages keeping up with prices, "
    "and how are the yen, interest rates and growth responding?"
)

c1, c2 = st.columns(2)
c1.info(f"**Last successful refresh:** {fmt_time(meta.get('last_successful_refresh_utc'))}")
status = meta.get("last_run_status", "—")
c2.info(f"**Last refresh attempt:** {fmt_time(meta.get('last_run_utc'))} — status: **{status}**")
st.caption("Refresh time = when the pipeline last pulled data from the sources. "
           "Latest observation date (shown under each chart) = the most recent period the source has published.")

# ----------------------------------------------------------------- sample period
start_year = st.slider("Sample start year", 2000, 2023, 2005)
start = pd.Timestamp(f"{start_year}-01-01")


def clip(df):
    return df[df.index >= start] if not df.empty else df


def footer(key, units, freq, extra=""):
    m = series_meta.get(key, {})
    st.caption(
        f"**Units:** {units} · **Frequency:** {freq} · "
        f"**Latest observation:** {m.get('latest_observation', '—')} · "
        f"**Source:** {m.get('source', '—')}" + (f"  \n{extra}" if extra else "")
    )


def line_chart(traces, ytitle, hline=None, height=340):
    fig = go.Figure()
    for x, y, name, color in traces:
        fig.add_trace(go.Scatter(x=x, y=y, name=name, mode="lines",
                                 line=dict(color=color, width=2),
                                 hovertemplate="%{x|%Y-%m-%d}: %{y:.2f}<extra>" + name + "</extra>"))
    if hline is not None:
        fig.add_hline(y=hline, line=dict(color=GRAY, width=1, dash="dot"))
    fig.update_layout(height=height, margin=dict(l=10, r=10, t=10, b=10), hovermode="x unified",
                      yaxis_title=ytitle, legend=dict(orientation="h", y=1.08, x=0),
                      showlegend=len(traces) > 1)
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="rgba(128,128,128,0.15)", zeroline=False)
    return fig


rer, unemp, infl = load("rer"), load("unemployment"), load("inflation")
wage, jgb, gdp = load("real_wage"), load("jgb10y"), load("gdp")

# ----------------------------------------------------------------- KPI row
def last(df, col):
    d = df[col].dropna() if not df.empty and col in df else pd.Series(dtype=float)
    return (d.iloc[-1], d.index[-1]) if len(d) else (None, None)


k = st.columns(6)
for col, (label, df, c, fmt, when) in zip(k, [
    ("Real USD/JPY (2020=100)", rer, "rer_index_2020", "{:.1f}", "%b %Y"),
    ("Unemployment rate (SA)", unemp, "unemployment_rate_pct", "{:.1f}%", "%b %Y"),
    ("CPI inflation, y/y", infl, "cpi_yoy_pct", "{:.1f}%", "%b %Y"),
    ("Real wages, y/y", wage, "real_wage_yoy_pct", "{:.1f}%", "%b %Y"),
    ("10Y JGB yield", jgb, "jgb10y_pct", "{:.3f}%", "%d %b %Y"),
    ("Real GDP, y/y", gdp, "gdp_yoy_pct", "{:.1f}%", "Q%q %Y"),
]):
    v, d = last(df, c)
    if when == "Q%q %Y" and d is not None:
        dlabel = f"{d.year} Q{(d.month - 1) // 3 + 1}"
    else:
        dlabel = d.strftime(when) if d is not None else "—"
    col.metric(label, fmt.format(v) if v is not None else "—", help=f"Latest observation: {dlabel}")
    col.caption(dlabel)

st.divider()

# ----------------------------------------------------------------- charts
left, right = st.columns(2)

with left:
    st.subheader("1. Real USD/JPY exchange rate")
    d = clip(rer)
    if not d.empty:
        st.plotly_chart(line_chart([
            (d.index, d["rer_index_2020"], "Real (CPI-adjusted)", BLUE),
            (d.index, d["nominal_index_2020"], "Nominal", ORANGE),
        ], "Index, 2020 avg = 100", hline=100), use_container_width=True)
    footer("rer", "index, 2020 average = 100", "monthly",
           "**Quotation:** yen per US dollar → **higher = weaker yen**. "
           "**Transformation:** RER = S × P_US / P_JP, where S = yen per USD (monthly average) and P = CPI; "
           "both lines rebased so their 2020 average = 100. A real index above the nominal one means "
           "lower Japanese inflation has made the yen even cheaper in real terms.")

with right:
    st.subheader("2. Unemployment rate")
    d = clip(unemp)
    if not d.empty:
        st.plotly_chart(line_chart([(d.index, d["unemployment_rate_pct"], "Unemployment rate", BLUE)],
                                   "% of labour force"), use_container_width=True)
    footer("unemployment", "% of labour force", "monthly",
           "Seasonally adjusted, both sexes, ages 15+ (Labour Force Survey). No transformation. "
           "A tight labour market (low unemployment) is the main force that should push wages up.")

left, right = st.columns(2)
with left:
    st.subheader("3. CPI inflation")
    d = clip(infl)
    if not d.empty:
        st.plotly_chart(line_chart([(d.index, d["cpi_yoy_pct"], "CPI y/y", BLUE)],
                                   "% change from a year earlier", hline=2), use_container_width=True)
    footer("inflation", "% year-over-year", "monthly",
           "Headline all-items CPI, % change from the same month a year earlier, as published by the Statistics Bureau "
           "(no transformation by the dashboard). "
           "Dotted line = BOJ's 2% price-stability target.")

with right:
    st.subheader("4. Real wage growth")
    d = clip(wage)
    if not d.empty:
        fig = go.Figure(go.Bar(x=d.index, y=d["real_wage_yoy_pct"], name="Real wages y/y",
                               marker_color=[BLUE if v >= 0 else ORANGE for v in d["real_wage_yoy_pct"]],
                               hovertemplate="%{x|%Y-%m}: %{y:.1f}%<extra>real wages y/y</extra>"))
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), yaxis_title="% change from a year earlier",
                          bargap=0.1, showlegend=False)
        fig.update_xaxes(showgrid=False)
        fig.update_yaxes(gridcolor="rgba(128,128,128,0.15)", zeroline=True, zerolinecolor=GRAY)
        st.plotly_chart(fig, use_container_width=True)
    footer("real_wage", "% year-over-year", "monthly",
           "Real wage index = nominal total cash earnings ÷ CPI (excl. imputed rent), establishments with 5+ employees; "
           "MHLW publishes it as y/y %, so no transformation here. Blue = real wages rising, orange = falling. "
           "Bonus months (Jun/Jul, Dec) swing the series. Series break in Jan 2024 (sample rotation).")

left, right = st.columns(2)
with left:
    st.subheader("5. 10-year JGB yield")
    d = clip(jgb)
    if not d.empty:
        st.plotly_chart(line_chart([(d.index, d["jgb10y_pct"], "10Y JGB", BLUE)], "% per annum", hline=0),
                        use_container_width=True)
    footer("jgb10y", "% per annum", "daily (business days)",
           "Constant-maturity (par) yield. Capped by yield curve control 2016–2024. No transformation.")

with right:
    st.subheader("6. Real GDP growth")
    d = clip(gdp)
    if not d.empty:
        fig = go.Figure()
        fig.add_trace(go.Bar(x=d.index, y=d["gdp_qoq_pct"], name="q/q % (SA, not annualized)",
                             marker_color=BLUE, hovertemplate="%{x|%Y-%m}: %{y:.2f}%<extra>q/q</extra>"))
        fig.add_trace(go.Scatter(x=d.index, y=d["gdp_yoy_pct"], name="y/y %", mode="lines",
                                 line=dict(color=ORANGE, width=2),
                                 hovertemplate="%{x|%Y-%m}: %{y:.2f}%<extra>y/y</extra>"))
        fig.update_layout(height=340, margin=dict(l=10, r=10, t=10, b=10), hovermode="x unified",
                          yaxis_title="% change", legend=dict(orientation="h", y=1.08, x=0), bargap=0.15)
        fig.update_xaxes(showgrid=False)
        fig.update_yaxes(gridcolor="rgba(128,128,128,0.15)", zeroline=True, zerolinecolor=GRAY)
        st.plotly_chart(fig, use_container_width=True)
    footer("gdp", "% change", "quarterly (dated at first month of quarter)",
           "**Transformation:** q/q = change from the previous quarter, seasonally adjusted, not annualized; "
           "y/y = change from the same quarter a year earlier. Chain-linked volume (real) GDP.")

# ----------------------------------------------------------------- refresh log + data
st.divider()
with st.expander("Refresh log (last 20 runs)"):
    p = DATA / "refresh_log.csv"
    if p.exists():
        st.dataframe(pd.read_csv(p).tail(20).iloc[::-1], use_container_width=True, hide_index=True)

with st.expander("Data tables & download"):
    for name, df in [("rer", rer), ("unemployment", unemp), ("inflation", infl),
                     ("real_wage", wage), ("jgb10y", jgb), ("gdp", gdp)]:
        if not df.empty:
            st.markdown(f"**{name}** — last 5 rows")
            st.dataframe(df.tail(5), use_container_width=True)
            st.download_button(f"Download {name}.csv", df.to_csv().encode(), f"{name}.csv", key=name)
