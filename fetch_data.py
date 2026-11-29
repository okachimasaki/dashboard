"""
Japan Economy Dashboard - data refresh script.

Downloads every indicator from its primary source, writes tidy CSVs to data/,
and appends one line per run to data/refresh_log.csv.

Run locally:   python fetch_data.py
Run on GitHub: .github/workflows/refresh.yml (daily cron + manual button)

Design rule: one failing source never wipes good data. If a fetch fails, the
previous CSV is kept, the failure is logged, and the run is marked PARTIAL.
"""

from __future__ import annotations

import io
import json
import re
import sys
import time
import traceback
from datetime import datetime, timezone
from pathlib import Path

import pandas as pd
import requests

DATA = Path(__file__).parent / "data"
DATA.mkdir(exist_ok=True)

START_YEAR = 2000
UA = {"User-Agent": "japan-economy-dashboard/1.0 (student project; github.com/okachimasaki/dashboard)"}
TIMEOUT = 90


# --------------------------------------------------------------------------
# Generic HTTP helper with retries
# --------------------------------------------------------------------------
def http_get(url, params=None, headers=None, tries=4):
    h = dict(UA)
    if headers:
        h.update(headers)
    last = None
    for i in range(tries):
        try:
            r = requests.get(url, params=params, headers=h, timeout=TIMEOUT)
            if r.status_code in (429, 500, 502, 503, 504):
                raise requests.HTTPError(f"HTTP {r.status_code}")
            r.raise_for_status()
            return r
        except Exception as e:  # noqa: BLE001
            last = e
            time.sleep(3 * (i + 1))
    raise RuntimeError(f"GET failed after {tries} tries: {url} ({last})")


# --------------------------------------------------------------------------
# Period parsing (handles 2025-M01, 2025-01, 2025M01, 2025-Q1, 20250131, 202501)
# --------------------------------------------------------------------------
def parse_period(p) -> pd.Timestamp | None:
    s = str(p).strip()
    m = re.fullmatch(r"(\d{4})-?M?(\d{1,2})", s)
    if m:
        return pd.Timestamp(int(m.group(1)), int(m.group(2)), 1)
    m = re.fullmatch(r"(\d{4})-?Q(\d)", s)
    if m:
        return pd.Timestamp(int(m.group(1)), 3 * int(m.group(2)) - 2, 1)
    m = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", s)
    if m:
        return pd.Timestamp(int(m.group(1)), int(m.group(2)), int(m.group(3)))
    try:
        return pd.Timestamp(s)
    except Exception:  # noqa: BLE001
        return None


# --------------------------------------------------------------------------
# Source 1: IMF SDMX 3.0 API (CPI for Japan & US, fallback USD/JPY)
# Same endpoints/keys as the earlier RER app (okachimasaki/real-exchange-rate-app)
# --------------------------------------------------------------------------
IMF_BASE = "https://api.imf.org/external/sdmx/3.0"


def imf_series(flow: str, key: str) -> pd.Series:
    url = f"{IMF_BASE}/data/dataflow/IMF.STA/{flow}/+/{key}"
    params = {"c[TIME_PERIOD]": f"ge:{START_YEAR - 1}-01"}  # 1999 so YoY starts in 2000
    accepts = [
        "application/vnd.sdmx.data+csv;version=2.0.0",
        "application/vnd.sdmx.data+json;version=2.0.0",
    ]
    errors = []
    for acc in accepts:
        try:
            r = http_get(url, params=params, headers={"Accept": acc})
            if "csv" in acc:
                df = pd.read_csv(io.StringIO(r.text))
                if not {"TIME_PERIOD", "OBS_VALUE"} <= set(df.columns):
                    raise ValueError("CSV lacks TIME_PERIOD/OBS_VALUE")
                s = pd.Series(
                    pd.to_numeric(df["OBS_VALUE"], errors="coerce").values,
                    index=[parse_period(p) for p in df["TIME_PERIOD"]],
                )
            else:
                s = _imf_parse_json(r.json())
            s = s[s.index.notna()].dropna().sort_index()
            s = s[~s.index.duplicated(keep="last")]
            if s.empty:
                raise ValueError("no observations")
            return s
        except Exception as e:  # noqa: BLE001
            errors.append(f"{acc}: {e}")
    raise RuntimeError("IMF " + flow + "/" + key + " -> " + " | ".join(errors))


def _imf_parse_json(js) -> pd.Series:
    data = js.get("data", js)
    struct = data["structures"][0]
    obs_dims = struct["dimensions"]["observation"]
    tdim = next(d for d in obs_dims if d["id"] == "TIME_PERIOD")
    periods = [v.get("value", v.get("id")) for v in tdim["values"]]
    out = {}
    for ser in data["dataSets"][0]["series"].values():
        for k, v in ser["observations"].items():
            out[parse_period(periods[int(k)])] = float(v[0]) if v[0] is not None else None
    return pd.Series(out)


# --------------------------------------------------------------------------
# Source 2: Bank of Japan Time-Series Data Search API (launched Feb 2026)
# --------------------------------------------------------------------------
BOJ_BASE = "https://www.stat-search.boj.or.jp/api/v1/getDataCode"


def boj_series(db: str, code: str, start: str) -> pd.Series:
    params = {"format": "json", "lang": "en", "db": db, "code": code, "startDate": start}
    out = {}
    seen = set()
    for _ in range(200):
        r = http_get(BOJ_BASE, params=params)
        js = r.json()
        status = int(js.get("STATUS", 0))
        if status != 200:
            raise RuntimeError(f"BOJ STATUS {status}: {js.get('MESSAGE')}")
        for item in js.get("RESULTSET", []) or []:
            vals = item.get("VALUES", {}) or {}
            for d, v in zip(vals.get("SURVEY_DATES", []), vals.get("VALUES", [])):
                if v is None or v == "":
                    continue
                ts = parse_period(d)
                if ts is not None:
                    out[ts] = float(v)
        nxt = js.get("NEXTPOSITION")
        if nxt in (None, "", 0, "0") or nxt in seen:
            break
        seen.add(nxt)
        params["startPosition"] = nxt
        time.sleep(1.0)  # BOJ asks users not to hammer the API
    s = pd.Series(out).sort_index()
    if s.empty:
        raise RuntimeError(f"BOJ {db}/{code}: no observations")
    return s


# --------------------------------------------------------------------------
# Source 3: Ministry of Finance JGB yields (constant maturity, daily CSV)
# historical file (to end of last month) + current-month file
# --------------------------------------------------------------------------
MOF_URLS = [
    "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/historical/jgbcme_all.csv",
    "https://www.mof.go.jp/english/policy/jgbs/reference/interest_rate/jgbcme.csv",
]
MOF_URLS_JP = [
    "https://www.mof.go.jp/jgbs/reference/interest_rate/data/jgbcm_all.csv",
    "https://www.mof.go.jp/jgbs/reference/interest_rate/jgbcm.csv",
]
ERA = {"S": 1925, "H": 1988, "R": 2018}  # Showa, Heisei, Reiwa offsets


def _mof_date(x: str):
    x = str(x).strip()
    m = re.fullmatch(r"([SHR])(\d{1,2})\.(\d{1,2})\.(\d{1,2})", x)
    if m:
        return pd.Timestamp(ERA[m.group(1)] + int(m.group(2)), int(m.group(3)), int(m.group(4)))
    try:
        return pd.Timestamp(x.replace("/", "-"))
    except Exception:  # noqa: BLE001
        return None


def _mof_parse(raw: bytes) -> pd.Series:
    for enc in ("utf-8-sig", "shift_jis", "cp932"):
        try:
            text = raw.decode(enc)
            break
        except UnicodeDecodeError:
            continue
    lines = text.splitlines()
    hdr = next(i for i, ln in enumerate(lines) if "10Y" in ln or "10年" in ln)
    df = pd.read_csv(io.StringIO("\n".join(lines[hdr:])), dtype=str)
    col10 = next(c for c in df.columns if c.strip() in ("10Y", "10年"))
    dates = df.iloc[:, 0].map(_mof_date)
    vals = pd.to_numeric(df[col10], errors="coerce")
    s = pd.Series(vals.values, index=dates.values)
    return s[s.index.notna()].dropna()


def mof_10y() -> pd.Series:
    parts, errs = [], []
    for urls in (MOF_URLS, MOF_URLS_JP):
        for u in urls:
            try:
                parts.append(_mof_parse(http_get(u).content))
            except Exception as e:  # noqa: BLE001
                errs.append(f"{u}: {e}")
        if parts:
            break
    if not parts:
        raise RuntimeError("MOF: " + " | ".join(errs))
    s = pd.concat(parts).sort_index()
    s = s[~s.index.duplicated(keep="last")]
    return s[s.index >= f"{START_YEAR}-01-01"]


# --------------------------------------------------------------------------
# Source 4: OECD SDMX API - Quarterly National Accounts, real GDP growth
# (OECD compiles from Cabinet Office ESRI data)
# --------------------------------------------------------------------------
OECD_FLOW = "OECD.SDD.NAD,DSD_NAMAIN1@DF_QNA_EXPENDITURE_GROWTH_OECD,"
OECD_KEYS = [
    "Q.Y.JPN.S1.S1.B1GQ._Z._Z._Z.PC.L.G1+GY.T0102",
    "Q.Y.JPN.S1.S1.B1GQ._Z._Z._Z.PC.L.G1+GY.",
    "Q.Y.JPN..........",
]


def oecd_gdp() -> pd.DataFrame:
    errs = []
    for key in OECD_KEYS:
        url = f"https://sdmx.oecd.org/public/rest/data/{OECD_FLOW}/{key}"
        try:
            r = http_get(url, params={"startPeriod": f"{START_YEAR}-Q1", "format": "csvfile"})
            df = pd.read_csv(io.StringIO(r.text))
            if "TRANSACTION" in df.columns:
                df = df[df["TRANSACTION"] == "B1GQ"]
            if "PRICE_BASE" in df.columns:
                df = df[df["PRICE_BASE"] == "L"]
            df = df[df["TRANSFORMATION"].isin(["G1", "GY"])]
            out = (
                df.assign(date=df["TIME_PERIOD"].map(parse_period),
                          value=pd.to_numeric(df["OBS_VALUE"], errors="coerce"))
                .pivot_table(index="date", columns="TRANSFORMATION", values="value", aggfunc="last")
                .rename(columns={"G1": "gdp_qoq_pct", "GY": "gdp_yoy_pct"})
                .sort_index()
            )
            if out.empty:
                raise ValueError("no rows after filtering")
            return out
        except Exception as e:  # noqa: BLE001
            errs.append(f"{key}: {e}")
            time.sleep(5)
    raise RuntimeError("OECD: " + " | ".join(errs))


# --------------------------------------------------------------------------
# Source 5: Statistics Bureau of Japan, Statistics Dashboard API (no key)
# Real wage index y/y % (cash earnings total) from MHLW Monthly Labour Survey
# --------------------------------------------------------------------------
DASH_URL = "https://dashboard.e-stat.go.jp/api/1.0/Json/getData"
REAL_WAGE_CODE = "0302030201010030010"  # (前年同月比) 実質賃金指数 (現金給与総額)


UNEMP_CODE = "0301010000020020010"      # 完全失業率（男女計）, Labour Force Survey
CPI_YOY_CODES = [("0703010601010030000", "2025"),   # （前年同月比）消費者物価指数（総合）2025年基準
                 ("0703010501010030000", "2020")]   # 2020年基準 (fallback)


def estat_dashboard(code: str, seasonal: str, label: str) -> pd.Series:
    """Monthly national series from the Statistics Dashboard API.
    seasonal: "1" = 原数値 (not seasonally adjusted), "2" = 季節調整値 (seasonally adjusted)."""
    r = http_get(DASH_URL, params={"Lang": "JP", "IndicatorCode": code, "RegionCode": "00000"})
    js = r.json()["GET_STATS"]
    if str(js["RESULT"]["status"]) != "0":
        raise RuntimeError(f"Dashboard API: {js['RESULT'].get('errorMsg')}")
    objs = js["STATISTICAL_DATA"]["DATA_INF"]["DATA_OBJ"]
    objs = objs if isinstance(objs, list) else [objs]
    rows = []
    for o in objs:
        v = o["VALUE"]
        t = str(v["@time"])  # monthly codes look like 20260900
        if str(v.get("@cycle")) != "1" or len(t) != 8 or t[4:6] == "00":
            continue
        rows.append((str(v.get("@isSeasonal")), pd.Timestamp(int(t[:4]), int(t[4:6]), 1), float(v["$"])))
    df = pd.DataFrame(rows, columns=["seas", "date", "value"])
    for seas in sorted(df["seas"].unique()):
        tail = df[df.seas == seas].sort_values("date").tail(3)
        print(f"  [{label}] isSeasonal={seas}: n={len(df[df.seas == seas])} "
              f"last={[(d.strftime('%Y-%m'), v) for d, v in tail[['date', 'value']].values]}", flush=True)
    pick = df[df.seas == seasonal] if (df.seas == seasonal).any() else df
    s = pick.set_index("date")["value"].sort_index()
    s = s[~s.index.duplicated(keep="last")]
    if s.empty:
        raise RuntimeError(f"Dashboard API {code}: no monthly observations")
    return s[s.index >= f"{START_YEAR}-01-01"]


def estat_real_wage() -> pd.Series:
    return estat_dashboard(REAL_WAGE_CODE, "1", "real wage")


def estat_unemployment() -> pd.Series:
    return estat_dashboard(UNEMP_CODE, "2", "unemployment")


# --------------------------------------------------------------------------
# Build each indicator
# --------------------------------------------------------------------------
def build_usdjpy():
    """Nominal USD/JPY, yen per dollar, monthly average (BOJ; IMF fallback)."""
    try:
        s = boj_series("FM08", "FXERM07", f"{START_YEAR - 1}01")
        src = "Bank of Japan, Time-Series Data Search, FM08 / FXERM07 (Tokyo market, 17:00 JST, monthly average)"
    except Exception as e:  # noqa: BLE001
        print(f"  BOJ FX failed ({e}); falling back to IMF ER", flush=True)
        s = imf_series("ER", "JPN.XDC_USD.PA_RT.M")
        src = "IMF, Exchange Rates (ER) JPN.XDC_USD.PA_RT.M (period average)"
    return s.rename("usdjpy"), src


def run():
    started = datetime.now(timezone.utc)
    status, latest, sources, notes = {}, {}, {}, {}

    def save(name, df_or_s, src, latest_label=None):
        df = df_or_s.to_frame() if isinstance(df_or_s, pd.Series) else df_or_s
        df.index.name = "date"
        df.to_csv(DATA / f"{name}.csv", float_format="%.6g")
        last = df.dropna(how="all").index.max()
        latest[name] = latest_label or last.strftime("%Y-%m-%d")
        sources[name] = src
        status[name] = "OK"
        print(f"  OK   {name:<12} rows={len(df):>5}  latest={latest[name]}  last values={df.dropna(how='all').iloc[-1].round(4).to_dict()}", flush=True)

    def attempt(name, fn):
        print(f"- {name}", flush=True)
        try:
            fn()
        except Exception as e:  # noqa: BLE001
            status[name] = "FAILED"
            notes[name] = str(e)[:500]
            print(f"  FAIL {name}: {e}", flush=True)
            traceback.print_exc()

    # 1+2. Nominal USD/JPY and bilateral real exchange rate -------------------
    def fx_and_rer():
        fx, fx_src = build_usdjpy()
        cpi_jp = imf_series("CPI", "JPN.CPI._T.IX.M").rename("cpi_jp")
        cpi_us = imf_series("CPI", "USA.CPI._T.IX.M").rename("cpi_us")
        # save CPIs (used for inflation + RER)
        cpi = pd.concat([cpi_jp, cpi_us], axis=1)
        save("cpi", cpi, "IMF, Consumer Price Index (CPI) dataflow: JPN.CPI._T.IX.M, USA.CPI._T.IX.M (all items, index)")
        save("usdjpy", fx[fx.index >= f"{START_YEAR}-01-01"], fx_src)
        df = pd.concat([fx, cpi_jp, cpi_us], axis=1).dropna()
        df["rer_level"] = df["usdjpy"] * df["cpi_us"] / df["cpi_jp"]
        base = df.loc["2020-01-01":"2020-12-01", "rer_level"].mean()
        nbase = df.loc["2020-01-01":"2020-12-01", "usdjpy"].mean()
        df["rer_index_2020"] = 100 * df["rer_level"] / base
        df["nominal_index_2020"] = 100 * df["usdjpy"] / nbase
        df = df[df.index >= f"{START_YEAR}-01-01"]
        save("rer", df[["usdjpy", "cpi_us", "cpi_jp", "rer_level", "rer_index_2020", "nominal_index_2020"]],
             "Computed: RER = S x P_US / P_JP, rebased 2020 average = 100. S (yen per USD): " + fx_src + ". P: IMF CPI, JPN.CPI._T.IX.M and USA.CPI._T.IX.M")

    attempt("fx_rer", fx_and_rer)

    # 3. CPI inflation (YoY %) - official Statistics Bureau figure -----------
    def inflation():
        for code, base in CPI_YOY_CODES:
            try:
                inf = estat_dashboard(code, "1", f"cpi y/y {base} base").rename("cpi_yoy_pct")
                save("inflation", inf,
                     f"Statistics Bureau of Japan, Consumer Price Index (all items, national), y/y %, {base} base, "
                     f"via Statistics Dashboard API (indicator {code})")
                return
            except Exception as e:  # noqa: BLE001
                print(f"  CPI y/y {base} base failed: {e}", flush=True)
        cpi = pd.read_csv(DATA / "cpi.csv", index_col=0, parse_dates=True)
        inf = (100 * (cpi["cpi_jp"] / cpi["cpi_jp"].shift(12) - 1)).rename("cpi_yoy_pct").dropna()
        save("inflation", inf[inf.index >= f"{START_YEAR}-01-01"],
             "Fallback - computed from IMF CPI (JPN.CPI._T.IX.M): 100 x (CPI_t / CPI_t-12 - 1)")

    attempt("inflation", inflation)

    # 4. Real wage growth (y/y %) -------------------------------------------
    attempt("real_wage", lambda: save(
        "real_wage", estat_real_wage().rename("real_wage_yoy_pct"),
        "MHLW Monthly Labour Survey via Statistics Bureau of Japan Statistics Dashboard API, "
        "indicator 0302030201010030010: real wage index (total cash earnings), y/y %, establishments with 5+ employees"))

    # 2b. Unemployment rate (seasonally adjusted) ----------------------------
    attempt("unemployment", lambda: save(
        "unemployment", estat_unemployment().rename("unemployment_rate_pct"),
        "Statistics Bureau of Japan, Labour Force Survey, via Statistics Dashboard API, "
        "indicator 0301010000020020010: unemployment rate (both sexes), seasonally adjusted"))

    # 5. 10-year JGB yield (daily) -------------------------------------------
    attempt("jgb10y", lambda: save(
        "jgb10y", mof_10y().rename("jgb10y_pct"),
        "Ministry of Finance Japan, JGB Interest Rate (constant maturity), 10Y, daily CSV"))

    # 6. Real GDP growth (quarterly) -----------------------------------------
    attempt("gdp", lambda: save(
        "gdp", oecd_gdp(),
        "OECD Quarterly National Accounts (DF_QNA_EXPENDITURE_GROWTH_OECD), Japan real GDP (chain-linked volume, SA); "
        "G1 = q/q % (not annualized), GY = y/y %. Underlying source: Cabinet Office (ESRI)"))

    # ---- metadata + log ----------------------------------------------------
    finished = datetime.now(timezone.utc)
    overall = "SUCCESS" if all(v == "OK" for v in status.values()) else (
        "PARTIAL" if any(v == "OK" for v in status.values()) else "FAILED")

    meta_path = DATA / "metadata.json"
    meta = json.loads(meta_path.read_text()) if meta_path.exists() else {}
    meta.setdefault("series", {})
    for k in latest:
        meta["series"][k] = {"latest_observation": latest[k], "source": sources[k],
                             "last_success_utc": finished.isoformat(timespec="seconds")}
    for k in notes:
        meta["series"].setdefault(k, {})["last_error"] = notes[k]
    for k in latest:
        meta["series"][k].pop("last_error", None)
    meta["last_run_utc"] = finished.isoformat(timespec="seconds")
    meta["last_run_status"] = overall
    if overall == "SUCCESS":
        meta["last_successful_refresh_utc"] = finished.isoformat(timespec="seconds")
    meta_path.write_text(json.dumps(meta, indent=2, ensure_ascii=False))

    log_path = DATA / "refresh_log.csv"
    row = pd.DataFrame([{
        "run_started_utc": started.isoformat(timespec="seconds"),
        "run_finished_utc": finished.isoformat(timespec="seconds"),
        "status": overall,
        **{f"{k}_latest_obs": latest.get(k, "") for k in ["rer", "unemployment", "inflation", "real_wage", "jgb10y", "gdp"]},
        "errors": "; ".join(f"{k}: {v[:120]}" for k, v in notes.items()),
    }])
    if log_path.exists():  # rewrite so the header stays aligned if columns change
        row = pd.concat([pd.read_csv(log_path), row], ignore_index=True)
    row.to_csv(log_path, index=False)

    print(f"\nRUN {overall} at {finished.isoformat(timespec='seconds')} UTC", flush=True)
    return overall


if __name__ == "__main__":
    result = run()
    # Fail the GitHub Action only if nothing worked, so partial data still gets committed
    sys.exit(1 if result == "FAILED" else 0)
