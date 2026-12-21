"""Build the retail energy P&L, mark-to-market, variance vs. budget, and
settlement reconciliation from hourly price and load data.

Usage:
    python build_pnl.py

Reads data/prices.csv + data/load.csv if present (real ERCOT data from
fetch_data.py), otherwise falls back to data/synthetic_*.csv (bundled
calibration data). Writes outputs/*.csv and outputs/pnl_dashboard.png.
"""
from __future__ import annotations

import os

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
import numpy as np
import pandas as pd

import config as C


def load_data() -> tuple[pd.DataFrame, pd.DataFrame, str]:
    if os.path.exists("data/prices.csv") and os.path.exists("data/load.csv"):
        src = "real (data/prices.csv, data/load.csv)"
        p = pd.read_csv("data/prices.csv", parse_dates=["period_start"])
        l = pd.read_csv("data/load.csv", parse_dates=["period_start"])
    elif os.path.exists("data/synthetic_prices.csv") and os.path.exists("data/synthetic_load.csv"):
        src = "synthetic calibration (data/synthetic_*.csv)"
        p = pd.read_csv("data/synthetic_prices.csv", parse_dates=["period_start"])
        l = pd.read_csv("data/synthetic_load.csv", parse_dates=["period_start"])
    else:
        raise SystemExit("No data found. Run: python synthetic_data.py  (or fetch_data.py)")
    return p, l, src


def main() -> None:
    prices, load, src = load_data()
    print(f"Data source: {src}")

    df = prices.merge(load, on=["period_start", "zone"], how="inner")
    df = df.sort_values("period_start").reset_index(drop=True)
    df["day"] = df["period_start"].dt.normalize()
    df["month"] = df["period_start"].dt.to_period("M")

    # --- Hourly economics -----------------------------------------------------
    df["metered_mwh"] = df["load_mw"]                      # 1-hour intervals
    df["supply_mwh"] = df["metered_mwh"] * (1 + C.TND_LOSS_PCT)
    df["hedge_mwh"] = df["supply_mwh"] * C.HEDGE_PCT
    df["spot_mwh"] = df["supply_mwh"] * (1 - C.HEDGE_PCT)
    df["revenue"] = df["metered_mwh"] * C.RETAIL_RATE_USD_PER_MWH
    df["supply_cost"] = (df["hedge_mwh"] * C.HEDGE_PRICE_USD_PER_MWH
                         + df["spot_mwh"] * df["price"])
    df["pnl"] = df["revenue"] - df["supply_cost"]
    # Mark-to-market of the open (unhedged) exposure vs. budgeted cost.
    df["mtm"] = df["spot_mwh"] * (df["price"] - C.BUDGET_SUPPLY_COST_USD_PER_MWH)
    df["cum_mtm"] = df["mtm"].cumsum()

    # --- Simulated ERCOT settlement statement ---------------------------------
    # In a real cycle you would reconcile your calculation against the actual
    # ERCOT invoice. Here the invoice is simulated: it matches our calculation
    # except for small metering discrepancies on ~0.5% of intervals, as
    # happens in real settlement.
    rng = np.random.default_rng(7)
    err = np.zeros(len(df))
    bad = rng.choice(len(df), size=int(0.005 * len(df)), replace=False)
    err[bad] = rng.uniform(-0.01, 0.01, size=bad.size)
    df["ercot_settlement_calc"] = df["spot_mwh"] * df["price"]
    df["ercot_settlement_inv"] = df["ercot_settlement_calc"] * (1 + err)

    # --- Daily ------------------------------------------------------------------
    daily = (df.groupby("day")
             .agg(price=("price", "mean"),
                  metered_mwh=("metered_mwh", "sum"),
                  revenue=("revenue", "sum"),
                  supply_cost=("supply_cost", "sum"),
                  pnl=("pnl", "sum"),
                  cum_mtm=("cum_mtm", "last"))
             .reset_index())

    # --- Monthly actuals ---------------------------------------------------------
    monthly = (df.groupby("month")
               .agg(metered_mwh=("metered_mwh", "sum"),
                    revenue=("revenue", "sum"),
                    supply_cost=("supply_cost", "sum"),
                    pnl=("pnl", "sum"))
               .reset_index())
    spot_cost = (df["spot_mwh"] * df["price"]).groupby(df["month"]).sum()
    spot_vol = df["spot_mwh"].groupby(df["month"]).sum()
    monthly["realized_spot"] = spot_cost.values / spot_vol.values

    # --- Budget -------------------------------------------------------------------
    hours_per_month = df.groupby("month").size()
    budget = hours_per_month.rename("budget_hours").to_frame().reset_index()
    budget["budget_metered_mwh"] = budget["budget_hours"] * C.BUDGET_AVG_LOAD_MW
    budget["budget_revenue"] = budget["budget_metered_mwh"] * C.BUDGET_RETAIL_RATE_USD_PER_MWH
    budget["budget_supply_cost"] = (budget["budget_metered_mwh"]
                                    * (1 + C.TND_LOSS_PCT)
                                    * C.BUDGET_SUPPLY_COST_USD_PER_MWH)
    budget["budget_pnl"] = budget["budget_revenue"] - budget["budget_supply_cost"]

    monthly = monthly.merge(budget, on="month", how="left")
    budget_margin_mwh = (C.BUDGET_RETAIL_RATE_USD_PER_MWH
                         - C.BUDGET_SUPPLY_COST_USD_PER_MWH * (1 + C.TND_LOSS_PCT))
    actual_margin_mwh = monthly["pnl"] / monthly["metered_mwh"]
    monthly["variance_vs_budget"] = monthly["pnl"] - monthly["budget_pnl"]
    monthly["volume_variance"] = ((monthly["metered_mwh"] - monthly["budget_metered_mwh"])
                                  * budget_margin_mwh)
    monthly["price_variance"] = (monthly["metered_mwh"]
                                 * (actual_margin_mwh - budget_margin_mwh))

    # --- Settlement reconciliation --------------------------------------------------
    recon = (df.groupby("month")
             .agg(invoice_to_customers=("revenue", "sum"),
                  ercot_settlement_calc=("ercot_settlement_calc", "sum"),
                  ercot_settlement_inv=("ercot_settlement_inv", "sum"))
             .reset_index())
    recon["settlement_discrepancy"] = (recon["ercot_settlement_inv"]
                                       - recon["ercot_settlement_calc"])
    recon = recon.merge(monthly[["month", "pnl", "variance_vs_budget"]], on="month")
    recon["flag"] = ((recon["settlement_discrepancy"].abs() > C.RECON_FLAG_USD)
                     | (recon["variance_vs_budget"].abs()
                        > recon["invoice_to_customers"] * C.PVL_FLAG_PCT))

    # Top driver days for each month (largest |daily P&L - budgeted daily P&L|).
    daily = daily.merge(budget[["month", "budget_pnl"]],
                        left_on=daily["day"].dt.to_period("M"), right_on="month")
    days_in_month = daily.groupby("month")["day"].transform("count")
    daily["day_variance"] = daily["pnl"] - daily["budget_pnl"] / days_in_month
    drivers: dict = {}
    for mth, g in daily.groupby("month"):
        t = g.assign(absvar=g["day_variance"].abs()).nlargest(3, "absvar")
        drivers[mth] = "; ".join(f"{d:%b %d} {v:+,.0f}"
                                 for d, v in zip(t["day"], t["day_variance"]))
    recon["top_driver_days"] = recon["month"].map(drivers)

    # --- Write outputs ----------------------------------------------------------------
    os.makedirs("outputs", exist_ok=True)
    daily.to_csv("outputs/daily_pnl.csv", index=False)
    monthly.to_csv("outputs/monthly_pnl.csv", index=False)
    recon.to_csv("outputs/settlement_reconciliation.csv", index=False)

    # --- Dashboard ----------------------------------------------------------------------
    fig, axes = plt.subplots(2, 2, figsize=(13, 9))
    fig.suptitle("Retail Energy Portfolio - P&L, Mark-to-Market, and Settlement Reconciliation",
                 fontsize=13, fontweight="bold")
    x = np.arange(len(monthly))
    labels = [str(m) for m in monthly["month"]]

    ax = axes[0, 0]
    ax.bar(x, monthly["pnl"] / 1000, color="#2b6cb0", alpha=0.85, label="Actual P&L")
    ax.plot(x, monthly["budget_pnl"] / 1000, "o-", color="#e53e3e", lw=1.5, label="Budget P&L")
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, fontsize=8)
    ax.set_ylabel("USD (thousands)")
    ax.set_title("Monthly P&L vs. Budget")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)

    ax = axes[0, 1]
    ax.plot(df["period_start"], df["price"], lw=0.4, color="#718096", label="DAM zone price")
    ax.set_ylim(0, 220)
    ax.axhline(C.HEDGE_PRICE_USD_PER_MWH, color="#2b6cb0", lw=1.2, ls="--",
               label=f"Hedge @ ${C.HEDGE_PRICE_USD_PER_MWH:.0f}")
    ax.axhline(C.BUDGET_SUPPLY_COST_USD_PER_MWH, color="#e53e3e", lw=1.2, ls=":",
               label=f"Budget @ ${C.BUDGET_SUPPLY_COST_USD_PER_MWH:.0f}")
    ax.annotate(f"scarcity spikes clipped (max ${df['price'].max():,.0f}/MWh)",
                xy=(0.98, 0.04), xycoords="axes fraction", ha="right",
                fontsize=8, color="#4a5568")
    ax.set_ylabel("USD/MWh")
    ax.set_title("Hourly Spot Price vs. Hedge & Budget")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)

    ax = axes[1, 0]
    ax.plot(df["period_start"], df["cum_mtm"] / 1000, lw=0.8, color="#2f855a")
    ax.axhline(0, color="k", lw=0.6)
    ax.set_ylabel("USD (thousands)")
    ax.set_title("Cumulative Mark-to-Market (Open Exposure vs. Budget)")
    ax.grid(alpha=0.3)

    ax = axes[1, 1]
    ax.bar(x - 0.2, monthly["volume_variance"] / 1000, width=0.4,
           color="#3182ce", label="Volume variance")
    ax.bar(x + 0.2, monthly["price_variance"] / 1000, width=0.4,
           color="#d69e2e", label="Price variance")
    ax.axhline(0, color="k", lw=0.6)
    ax.set_xticks(x)
    ax.set_xticklabels(labels, rotation=45, fontsize=8)
    ax.set_ylabel("USD (thousands)")
    ax.set_title("P&L Variance vs. Budget: Volume vs. Price")
    ax.legend(fontsize=8)
    ax.grid(alpha=0.3)

    plt.tight_layout(rect=[0, 0, 1, 0.97])
    fig.savefig("outputs/pnl_dashboard.png", dpi=150)
    plt.close(fig)

    # --- Console summary -----------------------------------------------------------------
    usd = lambda v: f"{v:,.0f}"
    print("\n=== Monthly P&L (USD) ===")
    print(monthly[["month", "revenue", "supply_cost", "pnl",
                   "budget_pnl", "variance_vs_budget"]]
          .to_string(index=False, float_format=usd))
    print("\n=== Settlement reconciliation (USD) ===")
    print(recon[["month", "invoice_to_customers", "ercot_settlement_calc",
                 "settlement_discrepancy", "flag"]]
          .to_string(index=False, float_format=usd))
    print("\nWrote outputs/daily_pnl.csv, outputs/monthly_pnl.csv, "
          "outputs/settlement_reconciliation.csv, outputs/pnl_dashboard.png")


if __name__ == "__main__":
    main()
