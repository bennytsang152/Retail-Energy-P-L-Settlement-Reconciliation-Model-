"""Generate a clearly-labeled synthetic ERCOT-style dataset.

The series is calibrated to published ERCOT characteristics -- DAM zone
prices typically in the $25-$45/MWh range with a summer uplift, an evening
peak, and occasional multi-hour scarcity spikes -- but it is NOT real market
data. It exists so the model runs end-to-end out of the box.

Use fetch_data.py to pull real ERCOT data from the Public API (free account);
it writes
the same schema, so build_pnl.py works with either source.

Usage:
    python synthetic_data.py

Writes:
    data/synthetic_prices.csv   (period_start, zone, price)
    data/synthetic_load.csv     (period_start, zone, load_mw)
"""
from __future__ import annotations

import os

import numpy as np
import pandas as pd

SEED = 42
ZONE = "HOUSTON"
START = "2025-01-01"
HOURS = 24 * 365  # 8760 hourly intervals

BASE_PRICE = 40.0      # $/MWh
BASE_LOAD_MW = 100.0   # MW
PRICE_CAP = 9999.99    # ERCOT DAM price cap

# Monthly price multipliers (summer scarcity premium, winter heating).
MONTHLY_PRICE_MULT = {1: 1.12, 2: 1.08, 3: 1.00, 4: 0.96, 5: 1.00,
                      6: 1.18, 7: 1.28, 8: 1.22, 9: 1.04, 10: 0.96,
                      11: 0.98, 12: 1.12}
# Hourly price shape: overnight trough, midday plateau, evening peak.
HOUR_PRICE_MULT = [0.85] * 6 + [1.00, 1.02, 1.04] + [1.05] * 8 + [1.35, 1.40, 1.30, 1.18, 1.05, 0.95, 0.90]
# Hourly load shape: residential/commercial mix, evening peak.
HOUR_LOAD_MULT = [0.78] * 6 + [0.95, 1.00, 1.02] + [1.04] * 8 + [1.28, 1.32, 1.22, 1.08, 0.95, 0.88, 0.82]
# Monthly load multipliers (summer cooling, winter heating).
MONTHLY_LOAD_MULT = {1: 1.05, 2: 1.00, 3: 0.95, 4: 0.92, 5: 0.98, 6: 1.10,
                     7: 1.15, 8: 1.12, 9: 0.98, 10: 0.92, 11: 0.98, 12: 1.05}


def make_prices(rng: np.random.Generator) -> pd.DataFrame:
    idx = pd.date_range(START, periods=HOURS, freq="h")
    hour = idx.hour.to_numpy()
    month = idx.month.to_numpy()
    dow = idx.day_of_week.to_numpy()

    price = np.full(HOURS, BASE_PRICE)
    price *= np.array([MONTHLY_PRICE_MULT[m] for m in month])
    price *= np.array([HOUR_PRICE_MULT[h] for h in hour])
    price *= np.where(dow >= 5, 0.95, 1.0)
    price *= rng.lognormal(mean=0.0, sigma=0.12, size=HOURS)

    # Scarcity spikes: a few days with multi-hour extreme prices.
    for d in rng.choice(HOURS // 24, size=5, replace=False):
        start = d * 24 + int(rng.integers(14, 21))
        stop = min(start + int(rng.integers(2, 8)), HOURS)
        price[start:stop] = rng.uniform(800, 3500, size=stop - start)

    price = np.clip(price, 10.0, PRICE_CAP)
    return pd.DataFrame({"period_start": idx, "zone": ZONE, "price": np.round(price, 2)})


def make_load(rng: np.random.Generator) -> pd.DataFrame:
    idx = pd.date_range(START, periods=HOURS, freq="h")
    hour = idx.hour.to_numpy()
    month = idx.month.to_numpy()

    load = np.full(HOURS, BASE_LOAD_MW)
    load *= np.array([HOUR_LOAD_MULT[h] for h in hour])
    load *= np.array([MONTHLY_LOAD_MULT[m] for m in month])
    load *= rng.normal(1.0, 0.03, size=HOURS)
    load = np.clip(load, 55.0, 160.0)
    return pd.DataFrame({"period_start": idx, "zone": ZONE, "load_mw": np.round(load, 2)})


def main() -> None:
    rng = np.random.default_rng(SEED)
    os.makedirs("data", exist_ok=True)
    prices = make_prices(rng)
    load = make_load(rng)
    prices.to_csv("data/synthetic_prices.csv", index=False)
    load.to_csv("data/synthetic_load.csv", index=False)
    print(f"Wrote data/synthetic_prices.csv ({len(prices)} rows) "
          f"and data/synthetic_load.csv ({len(load)} rows)")
    print(f"Price: min={prices['price'].min():.2f}  median={prices['price'].median():.2f}  "
          f"max={prices['price'].max():.2f} $/MWh")
    print(f"Load:  min={load['load_mw'].min():.1f}  median={load['load_mw'].median():.1f}  "
          f"max={load['load_mw'].max():.1f} MW")


if __name__ == "__main__":
    main()
