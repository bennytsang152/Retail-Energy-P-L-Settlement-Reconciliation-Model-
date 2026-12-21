"""Portfolio and model assumptions.

Every number in the model is either market data (prices, load -- see data/)
or an assumption defined here. Edit this file to stress-test the portfolio;
nothing else needs to change.
"""

# --- Portfolio -------------------------------------------------------------
TND_LOSS_PCT = 0.04        # transmission & distribution losses (4% of metered)

# --- Retail contract (revenue side) ----------------------------------------
RETAIL_RATE_USD_PER_MWH = 46.0   # fixed retail rate (0.046 $/kWh), C&I-style

# --- Supply strategy (cost side) -------------------------------------------
HEDGE_PCT = 0.60                   # share of supply volume hedged forward
HEDGE_PRICE_USD_PER_MWH = 33.0     # fixed forward price for the hedged share
# The remaining (1 - HEDGE_PCT) is bought at the hourly spot (DAM zone) price.

# --- Budget (variance analysis baseline) -----------------------------------
BUDGET_AVG_LOAD_MW = 96.0              # load assumed in the annual budget
BUDGET_SUPPLY_COST_USD_PER_MWH = 38.0  # all-in budgeted supply cost
BUDGET_RETAIL_RATE_USD_PER_MWH = 46.0  # budgeted retail rate

# --- Settlement reconciliation ---------------------------------------------
RECON_FLAG_USD = 1000.0  # flag settlement discrepancies above this (USD)
PVL_FLAG_PCT = 0.05      # flag P&L variance vs. budget above 5% of invoice
