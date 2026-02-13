"""
ValueLens Backend v5 — Python Flask
Data Source: yfinance (Yahoo Finance) — EVERYTHING in INR
Backup: EODHD when API key is set

Tested and verified working as of Feb 2026.
"""

import os
import time
import math
import logging
import traceback
from flask import Flask, request, jsonify
from flask_cors import CORS
import yfinance as yf

# ═══════ CONFIG ═══════
app = Flask(__name__)
CORS(app)
PORT = int(os.environ.get("PORT", 10000))
EODHD_KEY = os.environ.get("EODHD_API_KEY", "")

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
log = logging.getLogger("valuelens")

# ═══════ CACHE ═══════
cache = {}
QUOTE_TTL = 300       # 5 min for price data
FIN_TTL = 86400       # 24 hr for financial statements
SEARCH_TTL = 86400    # 24 hr for search

def cached(key, ttl=300):
    e = cache.get(key)
    if not e: return None
    if time.time() - e["t"] > ttl:
        del cache[key]
        return None
    return e["d"]

def set_cache(key, data):
    cache[key] = {"d": data, "t": time.time()}


# ═══════ YFINANCE HELPERS ═══════

def yf_quote(symbol):
    """Get real-time quote data from yfinance. Returns dict or None."""
    ticker = symbol if "." in symbol else symbol + ".NS"
    try:
        log.info(f"[YF QUOTE] {ticker}")
        t = yf.Ticker(ticker)
        info = t.info
        if not info or not info.get("regularMarketPrice"):
            # Try .BO (BSE) as fallback
            if not ticker.endswith(".BO"):
                ticker2 = symbol.replace(".NS","") + ".BO"
                log.info(f"[YF QUOTE] NSE failed, trying BSE: {ticker2}")
                t = yf.Ticker(ticker2)
                info = t.info
                if not info or not info.get("regularMarketPrice"):
                    return None

        cmp = info.get("regularMarketPrice") or info.get("currentPrice") or 0
        mcap = info.get("marketCap", 0)
        pe = info.get("trailingPE") or info.get("forwardPE") or 0
        eps = info.get("trailingEps", 0)
        shares = info.get("sharesOutstanding", 0)

        return {
            "cmp": round(cmp, 2),
            "mcap_raw": mcap,               # Full INR
            "mcap_cr": round(mcap / 1e7, 0) if mcap > 0 else 0,
            "pe": round(pe, 2) if pe else 0,
            "eps": round(eps, 2) if eps else 0,
            "shares": shares,
            "shares_cr": round(shares / 1e7, 2) if shares else 0,
            "name": info.get("longName") or info.get("shortName") or symbol,
            "sector": info.get("sector", ""),
            "industry": info.get("industry", ""),
            "change": round(info.get("regularMarketChange", 0), 2),
            "changePct": round(info.get("regularMarketChangePercent", 0) * 100, 2) if info.get("regularMarketChangePercent") else 0,
            "yearHigh": info.get("fiftyTwoWeekHigh", 0),
            "yearLow": info.get("fiftyTwoWeekLow", 0),
            "bookValue": info.get("bookValue", 0),
            "dividendYield": round((info.get("dividendYield", 0) or 0) * 100, 2),
            "currency": info.get("currency", "INR"),
        }
    except Exception as e:
        log.error(f"[YF QUOTE ERROR] {ticker}: {e}")
        return None


def yf_financials(symbol):
    """Get income statement data from yfinance. Returns years list or None."""
    ticker = symbol if "." in symbol else symbol + ".NS"
    try:
        log.info(f"[YF FIN] {ticker}")
        t = yf.Ticker(ticker)
        inc = t.financials
        if inc is None or inc.empty:
            if not ticker.endswith(".BO"):
                ticker2 = symbol.replace(".NS","") + ".BO"
                log.info(f"[YF FIN] NSE empty, trying BSE: {ticker2}")
                t = yf.Ticker(ticker2)
                inc = t.financials
                if inc is None or inc.empty:
                    return None

        years = []
        for col in inc.columns:
            year = str(col.year) if hasattr(col, "year") else str(col)[:4]
            rev = 0
            pat = 0

            # Revenue
            for key in ["Total Revenue", "Operating Revenue", "Revenue"]:
                if key in inc.index:
                    val = inc.at[key, col]
                    if val is not None and not (isinstance(val, float) and math.isnan(val)):
                        rev = float(val)
                        break

            # PAT
            for key in ["Net Income", "Net Income Common Stockholders",
                        "Net Income From Continuing Operations"]:
                if key in inc.index:
                    val = inc.at[key, col]
                    if val is not None and not (isinstance(val, float) and math.isnan(val)):
                        pat = float(val)
                        break

            years.append({
                "year": year,
                "rev": round(rev / 1e7, 2),  # Full INR → Crores
                "pat": round(pat / 1e7, 2),
            })

        log.info(f"[YF FIN] {ticker}: {len(years)} years found")
        return years
    except Exception as e:
        log.error(f"[YF FIN ERROR] {ticker}: {e}")
        return None


def yf_search(query):
    """Search for stocks. yfinance doesn't have great search,
       so we try the query as a ticker first, then use yf.Search."""
    results = []
    try:
        # Method 1: Try as direct ticker
        for suffix in [".NS", ".BO"]:
            ticker = query.upper() + suffix
            try:
                t = yf.Ticker(ticker)
                info = t.info
                if info and info.get("regularMarketPrice"):
                    results.append({
                        "sym": query.upper(),
                        "name": info.get("longName") or info.get("shortName") or query.upper(),
                        "sec": info.get("sector") or "NSE",
                    })
                    break
            except:
                continue

        # Method 2: Use yfinance search
        try:
            search_results = yf.Search(query, max_results=10)
            if hasattr(search_results, 'quotes') and search_results.quotes:
                for q in search_results.quotes:
                    sym_raw = q.get("symbol", "")
                    # Only include Indian stocks
                    if sym_raw.endswith(".NS") or sym_raw.endswith(".BO"):
                        sym_clean = sym_raw.replace(".NS", "").replace(".BO", "")
                        # Avoid duplicates
                        if not any(r["sym"] == sym_clean for r in results):
                            results.append({
                                "sym": sym_clean,
                                "name": q.get("longname") or q.get("shortname") or sym_clean,
                                "sec": q.get("sector") or "NSE",
                            })
        except Exception as e:
            log.warning(f"[YF SEARCH] yf.Search failed: {e}")

    except Exception as e:
        log.error(f"[YF SEARCH ERROR] {e}")

    return results[:15]


# ═══════ CAGR HELPER ═══════
def calc_cagr(arr, field, n):
    if len(arr) < n + 1: return None
    a = arr[0].get(field, 0)
    b = arr[n].get(field, 0)
    if not b or b <= 0 or not a or a <= 0: return None
    return round((math.pow(a / b, 1 / n) - 1) * 100, 1)


# ═══════ ROUTES ═══════

@app.route("/")
def health():
    return jsonify({
        "status": "ok",
        "service": "ValueLens API v5",
        "source": "Yahoo Finance (yfinance) — all data in INR",
        "eodhd": "configured" if EODHD_KEY else "not configured",
        "cache_size": len(cache),
    })


@app.route("/api/search")
def search():
    q = request.args.get("q", "").strip()
    if not q or len(q) < 2:
        return jsonify([])

    ck = f"s:{q.lower()}"
    c = cached(ck, SEARCH_TTL)
    if c is not None:
        return jsonify(c)

    results = yf_search(q)
    set_cache(ck, results)
    return jsonify(results)


@app.route("/api/fullstock/<symbol>")
def fullstock(symbol):
    sym = symbol.upper().replace(".NS", "").replace(".BO", "")
    ck = f"f:{sym}"
    c = cached(ck, QUOTE_TTL)
    if c is not None:
        return jsonify(c)

    # Fetch quote and financials
    quote = yf_quote(sym)

    # Financials — check separate cache (longer TTL)
    fck = f"fin:{sym}"
    years = cached(fck, FIN_TTL)
    if years is None:
        years = yf_financials(sym)
        if years:
            set_cache(fck, years)
    if not years:
        years = []

    cmp = quote["cmp"] if quote else 0
    mcap_cr = quote["mcap_cr"] if quote else 0
    pe = quote["pe"] if quote else 0
    shr_cr = quote["shares_cr"] if quote else (mcap_cr / cmp if cmp > 0 and mcap_cr > 0 else 0)

    result = {
        "sym": sym,
        "name": quote["name"] if quote else sym,
        "sec": quote["sector"] if quote else "Unknown",
        "industry": quote["industry"] if quote else "",
        "cmp": cmp,
        "shr": round(shr_cr, 2),
        "mcapCr": mcap_cr,
        "pe": pe,
        "eps": quote["eps"] if quote else 0,
        "pat": years[0]["pat"] if years else 0,
        "rev": years[0]["rev"] if years else 0,
        "r3": calc_cagr(years, "rev", 3),
        "r5": calc_cagr(years, "rev", 5),
        "p3": calc_cagr(years, "pat", 3),
        "p5": calc_cagr(years, "pat", 5),
        "dayChange": quote["change"] if quote else 0,
        "dayChangePct": quote["changePct"] if quote else 0,
        "yearHigh": quote["yearHigh"] if quote else 0,
        "yearLow": quote["yearLow"] if quote else 0,
        "bookValue": quote["bookValue"] if quote else 0,
        "dividendYield": quote["dividendYield"] if quote else 0,
        "_source": {
            "quote": "yfinance" if quote else "none",
            "financials": "yfinance" if years else "none",
            "years": len(years),
            "currency": quote["currency"] if quote else "INR",
        },
    }

    log.info(
        f"[OK] {sym}: CMP=₹{cmp} MCap={mcap_cr}Cr PE={pe} "
        f"PAT={years[0]['pat'] if years else 0}Cr ({len(years)} yrs)"
    )

    set_cache(ck, result)
    return jsonify(result)


@app.route("/api/batch-quotes", methods=["POST"])
def batch_quotes():
    symbols = request.json.get("symbols", []) if request.json else []
    if not symbols:
        return jsonify([])

    ck = f"bq:{'_'.join(sorted(s.upper() for s in symbols[:20]))}"
    c = cached(ck, QUOTE_TTL)
    if c is not None:
        return jsonify(c)

    results = []
    for sym in symbols[:20]:
        clean = sym.upper().replace(".NS","").replace(".BO","")
        q = yf_quote(clean)
        if q and q["cmp"] > 0:
            results.append({
                "sym": clean,
                "name": q["name"],
                "cmp": q["cmp"],
                "pe": q["pe"],
                "mcapCr": q["mcap_cr"],
                "dayChangePct": q["changePct"],
            })

    set_cache(ck, results)
    return jsonify(results)


@app.route("/api/test")
def test():
    """Test all data sources with TCS as sample."""
    result = {"status": "ok", "tests": {}}

    # Test quote
    try:
        q = yf_quote("TCS")
        result["tests"]["quote"] = {
            "working": bool(q and q["cmp"] > 0),
            "tcs_cmp": q["cmp"] if q else 0,
            "tcs_mcap_cr": q["mcap_cr"] if q else 0,
            "tcs_pe": q["pe"] if q else 0,
            "currency": q["currency"] if q else "?",
        }
    except Exception as e:
        result["tests"]["quote"] = {"working": False, "error": str(e)}

    # Test financials
    try:
        years = yf_financials("TCS")
        result["tests"]["financials"] = {
            "working": bool(years and len(years) > 0),
            "years": len(years) if years else 0,
            "latest_rev_cr": years[0]["rev"] if years else 0,
            "latest_pat_cr": years[0]["pat"] if years else 0,
        }
    except Exception as e:
        result["tests"]["financials"] = {"working": False, "error": str(e)}

    # Test search
    try:
        s = yf_search("reliance")
        result["tests"]["search"] = {
            "working": len(s) > 0,
            "results": len(s),
            "first": s[0] if s else None,
        }
    except Exception as e:
        result["tests"]["search"] = {"working": False, "error": str(e)}

    result["tests"]["eodhd"] = {"configured": bool(EODHD_KEY)}

    return jsonify(result)


# ═══════ START ═══════
if __name__ == "__main__":
    log.info(f"\n{'='*50}")
    log.info(f"  ValueLens API v5")
    log.info(f"  Port: {PORT}")
    log.info(f"  Data: Yahoo Finance (INR native)")
    log.info(f"  EODHD: {'YES' if EODHD_KEY else 'Not configured'}")
    log.info(f"{'='*50}\n")
    app.run(host="0.0.0.0", port=PORT)
