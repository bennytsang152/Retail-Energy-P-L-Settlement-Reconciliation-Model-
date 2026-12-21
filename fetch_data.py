"""Pull real ERCOT data from the ERCOT Public API (api.ercot.com).

The old OASIS v5 API (oasis-api.ercot.com) has been retired. ERCOT's current
public data API is the "ERCOT Public API" served from
https://api.ercot.com/api/public-reports, with data back to 2023-12-11.

One-time setup (~5 minutes):
    1. Create a free account: https://apiexplorer.ercot.com
    2. Products page -> "Public API" -> Subscribe
       (NOT the ESR API -- that one is for energy-storage data)
    3. Profile page (top nav) -> Subscriptions -> Show -> copy the
       "Primary key". That is your subscription key.

Credentials (3 env vars):
    ERCOT_API_USERNAME      email of your ERCOT account
    ERCOT_API_PASSWORD      password of your ERCOT account
    ERCOT_SUBSCRIPTION_KEY  Primary key from the API Explorer Profile page

Usage:
    python fetch_data.py
    python fetch_data.py --start 2025-12-21 --end 2026-12-19
    python fetch_data.py --settlement-point HB_HOUSTON --point-type HU

Writes data/prices.csv and data/load.csv with the same schema as
synthetic_data.py, so build_pnl.py works with either source.

Data products used:
    NP6-905-CD  spp_node_zone_hub  -- settlement point prices at resource
        nodes, hubs and load zones, 15-minute intervals. Default: the
        HOUSTON load zone (settlementPoint=LZ_HOUSTON, type LZ), averaged
        to hourly (mean of the four 15-min settlement prices, the same
        convention ERCOT uses for hourly zone prices).
    GEN-55-CD   hrly_rt_load_fcast_actual -- hourly actual system load.
        Actuals lag ~1 day, so the default end date is 2 days ago. Rows
        are normalized so the average equals the portfolio size
        (--portfolio-mw, default 100 MW); the hourly/daily/seasonal shape
        is real, only the scale is adjusted.

Notes:
    * Every request needs two credentials: the subscription key (header
      Ocp-Apim-Subscription-Key) and a B2C id token (Authorization: Bearer).
      The id token is valid for 1 hour; this script fetches a fresh one on
      each run using your account email/password (the ROPC flow documented
      at developer.ercot.com).
    * The API returns rows as arrays aligned with the `fields` list in the
      response; rows are zipped into dicts before mapping.
"""
from __future__ import annotations

import argparse
import json
import os
import re
import sys
import time
from datetime import date, timedelta

import pandas as pd
import requests

BASE = "https://api.ercot.com/api/public-reports"
TOKEN_URL = ("https://ercotb2c.b2clogin.com/ercotb2c.onmicrosoft.com/"
             "B2C_1_PUBAPI-ROPC-FLOW/oauth2/v2.0/token")
CLIENT_ID = "fec253ea-0d06-4272-a5e6-b478baeecd70"
SCOPE = f"openid {CLIENT_ID} offline_access"
PAGE_SIZE = 2000

PRICE_ENDPOINT = "np6-905-cd/spp_node_zone_hub"
LOAD_ENDPOINT = "gen-55-cd/hrly_rt_load_fcast_actual"

ENV_VARS = ("ERCOT_API_USERNAME", "ERCOT_API_PASSWORD", "ERCOT_SUBSCRIPTION_KEY")

# Candidate field names (upper-cased) in the API response, in priority order.
DATE_KEYS = ("DELIVERYDATE", "DELIVERY_DATE", "DELIVERY_DATE_TIME", "PERIOD_START")
HOUR_KEYS = ("DELIVERYHOUR", "HOURENDING", "HOUR_ENDING", "HOUR_ENDING_NUM")
POINT_KEYS = ("SETTLEMENTPOINT", "SETTLEMENT_POINT", "SETTLEMENT_POINT_NAME",
              "ZONE_NAME")
PRICE_KEYS = ("SETTLEMENTPOINTPRICE", "SETTLEMENT_POINT_PRICE", "DAM_PRICE",
              "PRICE", "AVG_PRICE")
LOAD_KEYS = ("ACTUALLOAD", "ACTUAL_LOAD", "ACTUAL_LOAD_MW", "LOAD_MW")


def get_id_token(username: str, password: str) -> str:
    """Fetch a 1-hour B2C id token via the ROPC (resource owner) flow."""
    r = requests.post(TOKEN_URL, data={
        "username": username,
        "password": password,
        "grant_type": "password",
        "scope": SCOPE,
        "client_id": CLIENT_ID,
        "response_type": "id_token",
    }, timeout=30)
    if r.status_code != 200:
        sys.exit(f"Could not get an id token (HTTP {r.status_code}):\n"
                 f"{r.text[:500]}\n"
                 "Check ERCOT_API_USERNAME / ERCOT_API_PASSWORD.")
    body = r.json()
    token = body.get("id_token")
    if not token:
        sys.exit(f"Token response has no id_token (keys={list(body.keys())}).")
    return token


def _get(session: requests.Session, path: str, params: dict) -> dict:
    """GET a report endpoint with retries on transient errors.

    On 429 the API tells us how long to wait ("Try again in N seconds");
    we honor that instead of a fixed backoff.
    """
    for attempt in range(10):
        r = session.get(f"{BASE}/{path}", params=params, timeout=120)
        if r.status_code == 200:
            return r.json()
        if r.status_code in (429, 500, 502, 503, 504) and attempt < 9:
            wait = 2 ** (attempt + 1)
            if r.status_code == 429:
                m = re.search(r"try again in (\d+) seconds?", r.text, re.I)
                if m:
                    wait = int(m.group(1)) + 2
            print(f"  HTTP {r.status_code} from {path}; retrying in {wait}s ...")
            time.sleep(wait)
            continue
        hint = ""
        if r.status_code in (401, 403):
            hint = ("\nIf this persists: check ERCOT_SUBSCRIPTION_KEY, and that you "
                    "subscribed to 'Public API' (not the ESR API) in the "
                    "API Explorer Profile page.")
        sys.exit(f"API error HTTP {r.status_code} for {path}:\n{r.text[:800]}{hint}")


def _rows_from_data(data, fields=None) -> list:
    """Normalize the `data` object of a Report into row dicts.

    The API returns rows as arrays aligned with the `fields` list, but the
    spec types `data` as a plain object, so handle the likely shapes
    defensively and fail with a useful sample otherwise.
    """
    if data is None:
        return []
    names = [f["name"] for f in fields] if fields else None
    if isinstance(data, list):
        if not data:
            return []
        if isinstance(data[0], dict):
            return [dict(r) for r in data]
        if names:
            return [dict(zip(names, r)) for r in data
                    if isinstance(r, (list, tuple)) and len(r) == len(names)]
    if isinstance(data, dict):
        # (a) a key holding a list of rows, e.g. {"rows": [...]}
        for v in data.values():
            if isinstance(v, list) and v and isinstance(v[0], dict):
                return [dict(r) for r in v]
            if isinstance(v, list) and v and isinstance(v[0], (list, tuple)) and names:
                return [dict(zip(names, r)) for r in v
                        if isinstance(r, (list, tuple)) and len(r) == len(names)]
        # (b) columnar: {"FIELD": [values...], ...}
        cols = {k: v for k, v in data.items() if isinstance(v, list)}
        if cols:
            n = len(next(iter(cols.values())))
            if all(len(v) == n for v in cols.values()):
                return [dict(zip(cols.keys(), row)) for row in zip(*cols.values())]
    sys.exit(f"Unrecognized 'data' shape ({type(data).__name__}). "
             f"Sample: {json.dumps(data, default=str)[:800]}\n"
             "Adjust _rows_from_data() in fetch_data.py to match.")


def fetch_report(session: requests.Session, path: str, params: dict) -> list:
    """Fetch all pages of a report endpoint, returning a list of row dicts."""
    rows, page = [], 1
    while True:
        payload = _get(session, path, {**params, "page": page, "size": PAGE_SIZE})
        meta = payload.get("_meta") or {}
        batch = _rows_from_data(payload.get("data"), payload.get("fields"))
        rows.extend(batch)
        total_pages = meta.get("totalPages") or 0
        total = meta.get("totalRecords")
        if total_pages == 0 or page % 25 == 0 or page == total_pages:
            print(f"  page {page}/{total_pages}  ({len(rows)}/{total} rows)")
        if total_pages:
            if page >= total_pages:
                return rows
        elif len(batch) < PAGE_SIZE:
            return rows
        page += 1
        time.sleep(1.0)  # stay under the API rate limit


def _first(row: dict, keys: tuple):
    for k in keys:
        if k in row and row[k] not in (None, ""):
            return row[k]
    return None


def _hour_ending(v) -> int:
    """Accept 1, "1", or "01:00" (hour-ending convention: 1 = 00:00-01:00)."""
    if isinstance(v, (int, float)):
        return int(v)
    s = str(v).strip()
    if ":" in s:
        s = s.split(":")[0]
    return int(s)


def _period_start(d, hour) -> pd.Timestamp:
    return pd.Timestamp(d) + pd.Timedelta(hours=_hour_ending(hour) - 1)


def map_prices(rows: list, settlement_point: str) -> pd.DataFrame:
    """Map 15-min settlement point prices to hourly (mean of 4 intervals)."""
    recs = []
    for r in rows:
        up = {k.upper(): v for k, v in r.items()}
        d, h, iv = (_first(up, DATE_KEYS), _first(up, HOUR_KEYS),
                    up.get("DELIVERYINTERVAL"))
        pt, px = _first(up, POINT_KEYS), _first(up, PRICE_KEYS)
        if None in (d, h, pt, px):
            continue
        if str(pt).strip().upper() != settlement_point.upper():
            continue
        try:
            recs.append({"period_start": _period_start(d, h),
                         "interval": int(iv) if iv is not None else 1,
                         "price": float(px)})
        except (TypeError, ValueError):
            continue
    if not recs:
        sample = json.dumps(rows[0], default=str)[:400] if rows else "no rows"
        sys.exit(f"No price rows matched settlementPoint={settlement_point!r}. "
                 f"First raw row: {sample}")
    df = pd.DataFrame(recs)
    hourly = (df.groupby("period_start")["price"].mean()
              .round(2).reset_index())
    zone = settlement_point[3:] if settlement_point.upper().startswith("LZ_") \
        else settlement_point
    hourly["zone"] = zone.upper()
    return hourly.sort_values("period_start").reset_index(drop=True)


def map_load(rows: list, zone: str, portfolio_mw: float) -> pd.DataFrame:
    out = []
    seen = set()
    for r in rows:
        up = {k.upper(): v for k, v in r.items()}
        d, he, lw = (_first(up, DATE_KEYS), _first(up, HOUR_KEYS),
                     _first(up, LOAD_KEYS))
        if None in (d, he, lw):
            continue
        try:
            ps = _period_start(d, he)
        except (TypeError, ValueError):
            continue
        if ps in seen:
            continue  # duplicate forecast-version rows for the same hour
        seen.add(ps)
        out.append({"period_start": ps, "zone": zone, "load_mw": float(lw)})
    if not out:
        sample = json.dumps(rows[0], default=str)[:400] if rows else "no rows"
        sys.exit(f"No load rows with actual load found. First raw row: {sample}")
    df = pd.DataFrame(out).sort_values("period_start").reset_index(drop=True)
    # Scale real system load (thousands of MW) to the portfolio size.
    df["load_mw"] = (df["load_mw"] / df["load_mw"].mean() * portfolio_mw).round(2)
    return df


def main() -> None:
    today = date.today()
    ap = argparse.ArgumentParser(description="Fetch real ERCOT data (Public API).")
    ap.add_argument("--start", default=str(today - timedelta(days=365)),
                    help="First delivery date, yyyy-MM-dd (default: 365 days ago)")
    ap.add_argument("--end", default=str(today - timedelta(days=2)),
                    help="Last delivery date, yyyy-MM-dd (default: 2 days ago; "
                         "load actuals lag ~1 day)")
    ap.add_argument("--settlement-point", default="LZ_HOUSTON",
                    help="NP6-905-CD settlement point, e.g. LZ_HOUSTON "
                         "(load zone), HB_HOUSTON (hub), ERCOT_HUB")
    ap.add_argument("--point-type", default="LZ",
                    help="NP6-905-CD settlementPointType: LZ (load zone), "
                         "HU (hub), RN (resource node)")
    ap.add_argument("--portfolio-mw", type=float, default=100.0,
                    help="Average MW the load profile is normalized to (default 100)")
    args = ap.parse_args()

    missing = [v for v in ENV_VARS if not os.environ.get(v)]
    if missing:
        sys.exit(f"Missing env var(s): {', '.join(missing)}.\n"
                 "1. Create a free account at https://apiexplorer.ercot.com\n"
                 "2. Products page -> 'Public API' -> Subscribe\n"
                 "3. Profile page -> Subscriptions -> Show -> copy the Primary key\n"
                 "Then set the three env vars and re-run. "
                 "Or use the bundled calibration dataset: "
                 "python synthetic_data.py && python build_pnl.py")

    print("Requesting id token (valid 1 hour) ...")
    token = get_id_token(os.environ["ERCOT_API_USERNAME"],
                         os.environ["ERCOT_API_PASSWORD"])

    session = requests.Session()
    session.headers.update({
        "Authorization": f"Bearer {token}",
        "Ocp-Apim-Subscription-Key": os.environ["ERCOT_SUBSCRIPTION_KEY"],
    })

    zone = (args.settlement_point[3:]
            if args.settlement_point.upper().startswith("LZ_")
            else args.settlement_point)
    zone = zone.upper()

    print(f"Fetching settlement point prices: "
          f"{args.settlement_point} (type {args.point_type})  "
          f"{args.start} -> {args.end}")
    price_rows = fetch_report(
        session, PRICE_ENDPOINT,
        {"deliveryDateFrom": args.start, "deliveryDateTo": args.end,
         "settlementPoint": args.settlement_point,
         "settlementPointType": args.point_type})
    p = map_prices(price_rows, args.settlement_point)

    print(f"Fetching hourly actual system load: {args.start} -> {args.end}")
    load_rows = fetch_report(
        session, LOAD_ENDPOINT,
        {"deliveryDateFrom": args.start, "deliveryDateTo": args.end,
         "actualLoadFrom": 1})
    l = map_load(load_rows, zone, args.portfolio_mw)

    # GEN-55-CD retains only ~300 days of data; trim prices to the load
    # range so both files cover exactly the same hours.
    lo, hi = l["period_start"].min(), l["period_start"].max()
    trimmed = p[(p["period_start"] >= lo) & (p["period_start"] <= hi)]
    if len(trimmed) < len(p):
        print(f"Trimming prices to load range {lo.date()} -> {hi.date()} "
              f"({len(p)} -> {len(trimmed)} rows; GEN-55-CD retains ~300 days)")
        p = trimmed

    os.makedirs("data", exist_ok=True)
    p.to_csv("data/prices.csv", index=False)
    l.to_csv("data/load.csv", index=False)

    print(f"\nWrote data/prices.csv ({len(p)} rows), "
          f"data/load.csv ({len(l)} rows)")
    print(f"Price: min={p['price'].min():.2f}  median={p['price'].median():.2f}  "
          f"max={p['price'].max():.2f} $/MWh")
    print(f"Load:  min={l['load_mw'].min():.1f}  median={l['load_mw'].median():.1f}  "
          f"max={l['load_mw'].max():.1f} MW (normalized to ~{args.portfolio_mw:.0f} MW avg)")
    print(f"Range: {p['period_start'].min()} -> {p['period_start'].max()}")
    print("Run: python build_pnl.py")


if __name__ == "__main__":
    main()
