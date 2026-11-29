# Japan Economy Dashboard

**Question:** Japan has escaped deflation — but are wages keeping up with prices, and how are the yen, interest rates and growth responding?

Streamlit app (`app.py`) + daily automated refresh (`fetch_data.py`, run by GitHub Actions).

## Indicators

| # | Indicator | Units | Frequency | Source (primary) | Transformation |
|---|---|---|---|---|---|
| 1 | Real USD/JPY exchange rate (with nominal for comparison) | Index, 2020 avg = 100 | Monthly | Computed: S = Bank of Japan FM08 / FXERM07 (yen per USD, monthly average of 17:00 JST rates); P = IMF CPI (Japan, US) | RER = S × P_US / P_JP; rebased to 2020 average = 100 (nominal rate rebased the same way for comparison) |
| 2 | Unemployment rate | % of labour force, seasonally adjusted | Monthly | Statistics Bureau of Japan, Labour Force Survey, via Statistics Dashboard API (indicator 0301010000020020010) | None |
| 3 | CPI inflation | % y/y | Monthly | Statistics Bureau of Japan, CPI (all items, national, 2025 base), via Statistics Dashboard API (indicator 0703010601010030000) | None (published as y/y %) |
| 4 | Real wage growth | % y/y | Monthly | MHLW Monthly Labour Survey, via Statistics Bureau of Japan Statistics Dashboard API (indicator 0302030201010030010) | None (published as y/y %) |
| 5 | 10-year JGB yield | % per annum | Daily | Ministry of Finance Japan, JGB interest rate (constant maturity) CSV | None |
| 6 | Real GDP growth | % q/q (SA, not annualized) and % y/y | Quarterly | OECD Quarterly National Accounts (compiled from Cabinet Office ESRI) | None (OECD G1 and GY growth rates) |

**Exchange-rate quotation:** USD/JPY is quoted as **yen per US dollar**. A higher number means a **weaker yen**.
For the real rate, S is in yen per dollar, so RER = S × P_US / P_JP. A rise means the yen has depreciated in real terms.

**Sample period:** 2000 to the latest data (the slider in the app changes the start year; the default is 2005).
This window covers the 2008 crisis, Abenomics and QQE (2013), negative rates and yield curve control (2016), the 2022–24 yen slide, and the end of negative rates (March 2024).

**Latest observation date** (the last period a source has published) is shown under every chart.
**Last successful refresh** (when the pipeline last pulled all series) is shown separately at the top of the page.

## How the automatic refresh works

1. `.github/workflows/refresh.yml` runs every day at 23:00 UTC (08:00 JST). It can also be started manually from the Actions tab.
2. `fetch_data.py` downloads each series from its source, writes `data/*.csv`, updates `data/metadata.json`, and appends one row to `data/refresh_log.csv`.
3. If one source fails, that series keeps its previous data. The run is logged as `PARTIAL`, and "last successful refresh" is not advanced.
4. The workflow commits `data/` back to the repository. Streamlit Community Cloud redeploys the app on each commit.

## Verification (one observation per series against the original source)

| Series | Period checked | Dashboard value | Value at source | Source page |
|---|---|---|---|---|
| USD/JPY | | | | BOJ Time-Series Data Search, FM08 FXERM07 |
| Unemployment rate | | | | Statistics Bureau, Labour Force Survey release |
| CPI (Japan, index) / inflation | | | | IMF data portal (CPI) / Statistics Bureau CPI release |
| Real wages y/y | | | | MHLW Monthly Labour Survey release |
| 10Y JGB | | | | MOF "Interest Rate" page |
| Real GDP y/y | | | | OECD Data Explorer, Quarterly GDP growth |
| RER (hand calculation) | | | S × P_US / P_JP from the rer.csv row | — |
