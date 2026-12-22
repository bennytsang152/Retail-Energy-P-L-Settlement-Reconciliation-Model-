# Retail Energy P&L, Mark-to-Market & Settlement Reconciliation

An end-to-end Python model of a **100 MW retail electricity portfolio** in ERCOT,
built to reproduce the monthly cycle a retail energy portfolio analyst runs:
daily P&L, mark-to-market, variance vs. budget, and settlement reconciliation.

**Headline results (real ERCOT market data, 298 days, Feb–Dec 2026):**

- P&L **+$7.6M on $32.9M revenue (~23% margin)** — spot ran well below the
  $38/MWh budgeted supply cost
- **9 of 11 months** flagged on the 5% P&L-variance branch; each flagged month
  lists its top driver days
- Settlement discrepancies **< $50** (well inside the $1,000 flag threshold)
- Spot price range: median **$29.2/MWh**, min **-$18.1/MWh**, max **$903/MWh**
  (Mar 23, 2026)

![P&L dashboard](docs/pnl_dashboard.png)

## What it produces

The model takes hourly market prices and load, and produces the four artifacts a retail
energy analyst produces every month:

1. **Daily and monthly P&L** — fixed retail revenue vs. supply cost (hedged + spot).
2. **Mark-to-market** — cumulative MTM of the open (unhedged) exposure vs. budget.
3. **Variance vs. budget** — P&L variance decomposed exactly into volume vs. price.
4. **Settlement reconciliation** — your calculation vs. the (simulated) ERCOT
   settlement statement, with flag-and-explain on discrepancies.

## Data: synthetic vs. real (read this)

Two data sources write the **same schema**, so the model is source-agnostic:

| Source | File | How to get it |
|---|---|---|
| Synthetic calibration (bundled, runs out of the box) | `data/synthetic_*.csv` | `python synthetic_data.py` |
| **Real ERCOT market data** | `data/prices.csv`, `data/load.csv` | Free account at [apiexplorer.ercot.com](https://apiexplorer.ercot.com), then `python fetch_data.py` |

The bundled dataset is **not real market data**. It is generated with a fixed
seed and calibrated to published ERCOT characteristics: DAM zone prices in the
$25–45/MWh range with a summer uplift and evening peak, plus 5 multi-hour
scarcity spikes at $800–3,500/MWh (ERCOT's price cap is $9,999.99/MWh). It
exists so the model runs end-to-end with zero setup.

For real data, create a free account at the
[ERCOT API Explorer](https://apiexplorer.ercot.com) (~5 minutes):

1. **APIs** page → **ERCOT Public API** → **Subscribe** (not the ESR API —
   that one is for energy-storage data).
2. **Profile** page (top nav) → Subscriptions → **Show** → copy the
   **Primary key**.
3. Set three env vars and run the fetcher:

```powershell
# Windows (PowerShell)
$env:ERCOT_API_USERNAME = "you@example.com"   # your ERCOT account email
$env:ERCOT_API_PASSWORD = "your_password"
$env:ERCOT_SUBSCRIPTION_KEY = "your_primary_key"
python fetch_data.py                            # trailing ~10 months, HOUSTON
```

The fetcher pulls real **settlement point prices** (product NP6-905-CD,
`spp_node_zone_hub`, default point `LZ_HOUSTON` — the HOUSTON load zone) and
real **hourly actual system load** (product GEN-55-CD,
`hrly_rt_load_fcast_actual`) from `https://api.ercot.com/api/public-reports`,
and writes `data/prices.csv` / `data/load.csv`. When those files exist,
`build_pnl.py` uses them automatically.

Implementation notes:

- **Auth is two-part**: every request sends the subscription key
  (`Ocp-Apim-Subscription-Key`) plus a B2C id token (`Authorization: Bearer`)
  fetched from your account email/password. The id token is valid 1 hour;
  the script fetches a fresh one each run.
- **Prices are 15-minute**: NP6-905-CD reports four settlement prices per
  hour; the fetcher averages them to hourly (the same convention ERCOT uses
  for hourly zone prices).
- **Load actuals lag ~1 day**: the default end date is 2 days ago so the
  window ends on a date where actuals are complete. The report also returns
  many forecast-version rows per hour; the fetcher keeps the first row with
  an actual load for each hour.
- **GEN-55-CD retains ~300 days** of data, so the fetcher trims prices to
  the load date range — both files always cover the same hours.
- **Load is normalized**: real system load runs in thousands of MW, so the
  fetcher rescales it to a ~100 MW average (the portfolio size) while
  preserving the real hourly/daily/seasonal shape. Prices are used as-is.

## Quick start

```powershell
pip install -r requirements.txt
python synthetic_data.py   # or: python fetch_data.py  (needs free ERCOT API Explorer account)
python build_pnl.py
```

Outputs land in `outputs/`:

| File | Contents |
|---|---|
| `daily_pnl.csv` | Daily revenue, supply cost, P&L, cumulative MTM |
| `monthly_pnl.csv` | Monthly P&L, budget, variance vs. budget, volume/price split |
| `settlement_reconciliation.csv` | Invoice vs. ERCOT settlement calc, discrepancy, flag, top driver days |
| `pnl_dashboard.png` | 2×2 dashboard (P&L vs. budget, spot price, cumulative MTM, variance split) |

## The model

All assumptions live in [`config.py`](config.py) — edit them to stress-test
the portfolio; nothing else changes.

- **Revenue:** 100 MW portfolio, fixed retail rate **$46/MWh** (C&I-style).
- **Supply:** **60% hedged forward at $33/MWh**, 40% bought at the hourly
  spot (DAM zone) price. **4% T&D losses** on metered volume.
- **Budget:** annual budget assumes 96 MW average load and **$38/MWh all-in**
  supply cost. Variance vs. budget decomposes exactly:
  `variance = volume_variance + price_variance`.
- **Reconciliation:** the ERCOT settlement statement is simulated to match the
  model's own spot settlement calculation, with small metering discrepancies
  (±1%) on ~0.5% of intervals — as happens in real settlement. Months are
  flagged when the settlement discrepancy exceeds **$1,000** or the P&L
  variance exceeds **5% of the invoice**; flagged months list their top
  driver days.

## Sample run (real ERCOT data, fetched 2026-12-21)

Window **2026-02-25 → 2026-12-19** (298 days; GEN-55-CD load retention
limits the start), HOUSTON load zone:

- Median spot price **$29.2/MWh**; min **-$18.1/MWh** (negative prices are a
  real ERCOT characteristic); max **$903/MWh** on Mar 23, 2026. Four days
  peaked above $500 (Mar 23, Apr 24, Apr 27, Aug 26).
- P&L ≈ **+$7.6M on ≈$32.9M revenue (~23% margin)** — 2026 spot was well
  below the $38/MWh budgeted supply cost, so every month beat budget and
  9 of 11 months trip the 5% P&L-variance flag (all upside).
- Settlement discrepancies stay under $50 (well inside the $1,000
  threshold); the flags come from the variance branch, not settlement.

## Sample run (bundled synthetic data, 2025)

- Median spot price $42.8/MWh; 5 spike days (May 23, Jun 21, Nov 7, Nov 10,
  Dec 18) at $800–3,500/MWh.
- Annual P&L ≈ **+$2.9M on ≈$39.2M revenue (~7.5% margin)**.
- Spring months beat budget; the spike months (May, Jun, Nov, Dec) miss by
  $0.5–0.9M each — driven entirely by the 40% unhedged exposure on
  spike days.
- Reconciliation flags exactly those 4 months; settlement discrepancies
  themselves stay under $50 (well inside the $1,000 threshold).

## Files

```
config.py            all portfolio/model assumptions
synthetic_data.py    generates the bundled calibration dataset (fixed seed)
fetch_data.py        pulls real ERCOT data from the Public API (free account)
build_pnl.py         P&L, MTM, variance, reconciliation + dashboard
data/                input data (synthetic bundled; real data git-ignored)
outputs/             CSVs + dashboard (git-ignored)
docs/                dashboard image embedded in this README
```
