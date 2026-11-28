#!/usr/bin/env python3
"""Lãi Kép — market data updater.

Fetches daily price history from Yahoo Finance's public chart endpoint,
computes the indicators the site shows (returns, CAGR, volatility, drawdown,
trend vs. 10-month average, RSI, dividend yield), and writes one JSON file.

Standard library only. Usage:
    python3 update_market.py --out path/to/market.json
"""
import argparse
import datetime as dt
import json
import math
import os
import sys
import tempfile
import time
import urllib.parse
import urllib.request

def utc(ts):
    """Unix timestamp -> timezone-aware UTC datetime (utcfromtimestamp is deprecated)."""
    return dt.datetime.fromtimestamp(ts, dt.timezone.utc)


PAUSE = 1.5  # seconds between requests, to stay under Yahoo's rate limit
UA = "Mozilla/5.0"

# group, symbol, short label, Vietnamese name, kind
ASSETS = [
    ("vn", "^VNINDEX.VN", "VN-Index", "Chỉ số VN-Index (HOSE)", "index"),
    ("vn", "E1VFVN30.VN", "E1VFVN30", "ETF DCVFM VN30", "etf"),
    ("vn", "FUEVFVND.VN", "FUEVFVND", "ETF DCVFM VN Diamond", "etf"),
    ("vn", "FUESSVFL.VN", "FUESSVFL", "ETF SSIAM VNFIN Lead", "etf"),
    ("vn", "FPT.VN", "FPT", "CTCP FPT", "stock"),
    ("vn", "VCB.VN", "VCB", "Vietcombank", "stock"),
    ("vn", "VNM.VN", "VNM", "Vinamilk", "stock"),
    ("vn", "HPG.VN", "HPG", "Tập đoàn Hòa Phát", "stock"),
    ("vn", "MWG.VN", "MWG", "Thế Giới Di Động", "stock"),
    ("vn", "ACB.VN", "ACB", "Ngân hàng ACB", "stock"),
    ("global", "VT", "VT", "Vanguard Total World — cả thế giới", "etf"),
    ("global", "VOO", "VOO", "Vanguard S&P 500", "etf"),
    ("global", "QQQ", "QQQ", "Invesco Nasdaq-100", "etf"),
    ("global", "SCHD", "SCHD", "Schwab US Dividend Equity", "etf"),
    ("global", "VNQ", "VNQ", "Vanguard Real Estate (REIT)", "etf"),
    ("bond", "BND", "BND", "Vanguard Total Bond Market", "etf"),
    ("bond", "TLT", "TLT", "iShares 20+ Year Treasury", "etf"),
    ("bond", "SHY", "SHY", "iShares 1-3 Year Treasury", "etf"),
    ("alt", "GLD", "GLD", "SPDR Gold — vàng", "etf"),
    ("alt", "BTC-USD", "BTC", "Bitcoin", "crypto"),
]

MACRO = [
    ("VND=X", "usdvnd", "Tỷ giá USD/VND"),
    ("^VIX", "vix", "Chỉ số biến động VIX"),
    ("^IRX", "y3m", "Lợi suất TPCP Mỹ 3 tháng"),
    ("^FVX", "y5y", "Lợi suất TPCP Mỹ 5 năm"),
    ("^TNX", "y10y", "Lợi suất TPCP Mỹ 10 năm"),
    ("^TYX", "y30y", "Lợi suất TPCP Mỹ 30 năm"),
]


class RateLimited(RuntimeError):
    pass


def fetch(symbol, rng="max", interval="1d", retries=3):
    q = urllib.parse.quote(symbol, safe="")
    url = (f"https://query1.finance.yahoo.com/v8/finance/chart/{q}"
           f"?range={rng}&interval={interval}&events=div%2Csplit&includeAdjustedClose=true")
    last = None
    for i in range(retries):
        try:
            time.sleep(PAUSE)
            req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=30) as r:
                d = json.load(r)
            res = d["chart"]["result"]
            if not res:
                raise RuntimeError(d["chart"].get("error"))
            return res[0]
        except Exception as e:  # noqa: BLE001
            last = e
            # 429 means "slow down": wait longer each time, then give up politely
            time.sleep((10 if "429" in str(e) else 2) * (i + 1))
    if "429" in str(last):
        raise RateLimited(f"{symbol}: {last}") from last
    raise RuntimeError(f"{symbol}: {last}") from last


def clean_series(res):
    ts = res.get("timestamp") or []
    q = res["indicators"]["quote"][0]
    close = q.get("close") or []
    adj = (res["indicators"].get("adjclose") or [{}])[0].get("adjclose") or close
    tz = res["meta"].get("gmtoffset", 0)
    out = {}
    for t, c, a in zip(ts, close, adj):
        if c is None or a is None or c <= 0 or a <= 0:
            continue
        # +6h keeps month-start bars inside their month when daylight saving
        # time shifts the exchange offset (gmtoffset is today's offset only).
        day = utc(t + tz + 6 * 3600).date()
        out[day] = (c, a)  # later rows of the same day win
    days = sorted(out)
    return days, [out[d][0] for d in days], [out[d][1] for d in days]


def month_end(days, values):
    """Last value of each calendar month -> list of (YYYY-MM, value)."""
    m = {}
    for d, v in zip(days, values):
        m[f"{d.year:04d}-{d.month:02d}"] = v
    return sorted(m.items())


def next_month(k):
    y, m = int(k[:4]), int(k[5:7]) + 1
    if m > 12:
        y, m = y + 1, 1
    return f"{y:04d}-{m:02d}"


def pct(a, b):
    return None if not a or not b else (b / a - 1) * 100


def value_at_or_before(days, vals, target):
    lo, hi, idx = 0, len(days) - 1, None
    while lo <= hi:
        mid = (lo + hi) // 2
        if days[mid] <= target:
            idx, lo = mid, mid + 1
        else:
            hi = mid - 1
    return None if idx is None else vals[idx]


def cagr_monthly(monthly, years):
    n = years * 12
    if len(monthly) <= n:
        return None
    v0, v1 = monthly[-1 - n][1], monthly[-1][1]
    return ((v1 / v0) ** (1 / years) - 1) * 100


def max_drawdown(values):
    peak, mdd = values[0], 0.0
    for v in values:
        peak = max(peak, v)
        mdd = min(mdd, v / peak - 1)
    return mdd * 100


def rsi(values, n=14):
    if len(values) <= n:
        return None
    gains = losses = 0.0
    for i in range(1, n + 1):
        ch = values[i] - values[i - 1]
        gains += max(ch, 0)
        losses += max(-ch, 0)
    ag, al = gains / n, losses / n
    for i in range(n + 1, len(values)):
        ch = values[i] - values[i - 1]
        ag = (ag * (n - 1) + max(ch, 0)) / n
        al = (al * (n - 1) + max(-ch, 0)) / n
    if al == 0:
        return 100.0
    return 100 - 100 / (1 + ag / al)


def ann_vol_monthly(monthly):
    rets = [monthly[i][1] / monthly[i - 1][1] - 1 for i in range(1, len(monthly))]
    rets = rets[-120:]
    if len(rets) < 12:
        return None
    mu = sum(rets) / len(rets)
    var = sum((r - mu) ** 2 for r in rets) / (len(rets) - 1)
    return math.sqrt(var) * math.sqrt(12) * 100


def dividend_yield(res, price, last_day):
    divs = (res.get("events") or {}).get("dividends") or {}
    if not divs or not price:
        return None
    cutoff = dt.datetime.combine(last_day - dt.timedelta(days=365), dt.time())
    total = 0.0
    for v in divs.values():
        when = utc(v["date"]).replace(tzinfo=None)
        if when >= cutoff:
            total += v["amount"]
    return total / price * 100 if total else None


def r(x, nd=2):
    return None if x is None else round(x, nd)


def sig(x):
    """Round to 6 significant digits to keep JSON small."""
    if x is None:
        return None
    if x == 0:
        return 0
    return float(f"{x:.6g}")


def vnum(x, d=1, sign=False):
    """Vietnamese number style: 1.234,5 and a real minus sign."""
    t = f"{abs(x):,.{d}f}".replace(",", "_").replace(".", ",").replace("_", ".")
    if x < 0:
        return "\u2212" + t
    return ("+" + t) if sign and x > 0 else t


def quote_only(meta, group, symbol, label, name, kind):
    """Yahoo serves some indices (VN-Index) as a live quote with no history."""
    price = meta.get("regularMarketPrice")
    prev = meta.get("chartPreviousClose") or meta.get("previousClose")
    if not price:
        raise RuntimeError(f"{symbol}: no data")
    when = utc(meta.get("regularMarketTime", 0) + meta.get("gmtoffset", 0)).date()
    return {"symbol": symbol, "label": label, "name": name, "group": group, "kind": kind,
            "currency": meta.get("currency", "USD"), "exchange": meta.get("fullExchangeName"),
            "quoteOnly": True, "price": sig(price), "prev": sig(prev), "asOf": when.isoformat(),
            "since": None, "chg1d": r(pct(prev, price)),
            "chg1m": None, "chgYtd": None, "chg1y": None, "cagr3": None, "cagr5": None, "cagr10": None,
            "vol": None, "mdd": None, "fromAth": None, "hi52": sig(meta.get("fiftyTwoWeekHigh")),
            "lo52": sig(meta.get("fiftyTwoWeekLow")), "trend10m": None, "above200d": None, "rsi14": None,
            "divYield": None, "monthly": [], "filled": [], "daily": []}


def fix_unadjusted_splits(res, days, close, adj):
    """Yahoo lists Vietnamese bonus-share issues as splits but sometimes leaves
    the prices before them unadjusted, which shows up as a one-day drop far
    beyond HOSE's 7% daily limit. Find that day near each split and scale the
    earlier prices down by the split ratio."""
    close, adj = list(close), list(adj)
    fixed = []
    for ev in ((res.get("events") or {}).get("splits") or {}).values():
        ratio = ev["numerator"] / ev["denominator"]
        if ratio < 1.08:
            continue  # too small to tell apart from a normal trading day
        when = utc(ev["date"]).date()
        best = None
        for i in range(1, len(days)):
            if abs((days[i] - when).days) > 20:
                continue
            move = close[i] / close[i - 1]
            miss = abs(move * ratio - 1)
            if move < 0.93 and miss < 0.08 and (best is None or miss < best[1]):
                best = (i, miss)
        if best:
            for j in range(best[0]):
                close[j] /= ratio
                adj[j] /= ratio
            fixed.append(f"{days[best[0]].isoformat()} {ev.get('splitRatio')}")
    return close, adj, fixed


def build_asset(group, symbol, label, name, kind):
    fixed = []
    if group == "vn":
        # Vietnam: one daily request covers the whole history (since ~2010)
        res_d = fetch(symbol, "20y", "1d")
        meta = res_d["meta"]
        days, close, adj = clean_series(res_d)
        if len(days) < 30:
            return quote_only(meta, group, symbol, label, name, kind)
        close, adj, fixed = fix_unadjusted_splits(res_d, days, close, adj)
        monthly_adj = month_end(days, adj)
        monthly_close = month_end(days, close)
    else:
        # daily bars for the last 2 years (1-day change, RSI, 200-day average, 52 weeks)
        res_d = fetch(symbol, "2y", "1d")
        meta = res_d["meta"]
        days, close, adj = clean_series(res_d)
        if len(days) < 30:
            return quote_only(meta, group, symbol, label, name, kind)
        # monthly bars for the whole history (long-run returns, drawdowns, DCA)
        res_m = fetch(symbol, "max", "1mo")
        mdays, mclose, madj = clean_series(res_m)
        monthly_adj = month_end(mdays, madj)
        monthly_close = month_end(mdays, mclose)
    # the running month: take the latest daily value so both series agree
    cur = f"{days[-1].year:04d}-{days[-1].month:02d}"
    if monthly_adj and monthly_adj[-1][0] == cur:
        monthly_adj[-1] = (cur, adj[-1])
        monthly_close[-1] = (cur, close[-1])
    elif not monthly_adj or monthly_adj[-1][0] < cur:
        monthly_adj.append((cur, adj[-1]))
        monthly_close.append((cur, close[-1]))

    last = days[-1]
    price = meta.get("regularMarketPrice") or close[-1]
    prev = close[-2] if len(close) > 1 else None

    m10 = [v for _, v in monthly_adj[-10:]]
    sma10 = sum(m10) / len(m10) if len(m10) == 10 else None
    trend = None if sma10 is None else (adj[-1] / sma10 - 1) * 100
    sma200 = sum(close[-200:]) / 200 if len(close) >= 200 else None

    ath = max([v for _, v in monthly_close] + close)
    y1 = value_at_or_before(days, adj, last - dt.timedelta(days=365))
    m1 = value_at_or_before(days, adj, last - dt.timedelta(days=30))
    ytd = value_at_or_before(days, adj, dt.date(last.year - 1, 12, 31))
    cut = last - dt.timedelta(days=400)
    daily = [[d.isoformat(), sig(c)] for d, c in zip(days, close) if d >= cut]

    return {
        "symbol": symbol, "label": label, "name": name, "group": group, "kind": kind,
        "currency": meta.get("currency", "USD"),
        "exchange": meta.get("fullExchangeName"),
        "price": sig(price),
        "prev": sig(prev),
        "asOf": last.isoformat(),
        "since": monthly_adj[0][0] + "-01",
        "chg1d": r(pct(prev, close[-1])),
        "chg1m": r(pct(m1, adj[-1])),
        "chgYtd": r(pct(ytd, adj[-1])),
        "chg1y": r(pct(y1, adj[-1])),
        "fromAth": r(pct(ath, close[-1])),
        "hi52": sig(max(close[-252:])),
        "lo52": sig(min(close[-252:])),
        "trend10m": r(trend),
        "above200d": None if sma200 is None else close[-1] > sma200,
        "rsi14": r(rsi(close[-120:]), 1),
        "divYield": r(dividend_yield(res_d, price, last)),
        # monthly total-return index (dividends reinvested where Yahoo adjusts)
        "monthly": [[k, sig(v)] for k, v in monthly_adj],
        "filled": [],
        "splitFixes": fixed,
        "daily": daily,
    }


def finish_stats(a):
    """Long-run statistics, computed after any gap filling."""
    m = a["monthly"]
    a["cagr3"] = r(cagr_monthly(m, 3))
    a["cagr5"] = r(cagr_monthly(m, 5))
    a["cagr10"] = r(cagr_monthly(m, 10))
    a["vol"] = r(ann_vol_monthly(m))
    a["mdd"] = r(max_drawdown([v for _, v in m])) if m else None


def fill_gaps(a, proxies):
    """Fill months Yahoo is missing inside an asset's history.

    Each missing stretch follows the average monthly move of the proxy assets,
    then is bent so that it lands exactly on the real price at both ends.
    Filled months are listed in a["filled"] so the page can say so."""
    m = a["monthly"]
    if len(m) < 2:
        return
    have = dict(m)
    keys = [m[0][0]]
    while keys[-1] < m[-1][0]:
        keys.append(next_month(keys[-1]))
    missing = [k for k in keys if k not in have]
    if not missing:
        return
    pmaps = [dict(p["monthly"]) for p in proxies if p.get("monthly")]

    def proxy_ret(k_prev, k):
        rs = [pm[k] / pm[k_prev] - 1 for pm in pmaps if k in pm and k_prev in pm]
        return sum(rs) / len(rs) if rs else 0.0

    i = 0
    while i < len(keys):
        if keys[i] in have:
            i += 1
            continue
        j = i
        while keys[j] not in have:
            j += 1
        before, after = keys[i - 1], keys[j]
        path, v = [], have[before]
        for t in range(i, j + 1):
            v *= 1 + proxy_ret(keys[t - 1], keys[t])
            path.append(v)
        # bend: spread the end-point error evenly in log terms
        err = math.log(have[after] / path[-1])
        steps = j - i + 1
        for t in range(i, j):
            have[keys[t]] = path[t - i] * math.exp(err * (t - i + 1) / steps)
            a["filled"].append(keys[t])
        i = j
    a["monthly"] = [[k, sig(have[k])] for k in keys]


def drop_spikes(values, limit):
    """Replace isolated bad prints (Yahoo's USD/VND history has some, e.g. 2.27
    instead of 22,700) with the average of their neighbours."""
    src, out = list(values), list(values)
    for i in range(len(src)):
        window = sorted(src[max(0, i - 3):i] + src[i + 1:i + 4])
        if not window:
            continue
        k = len(window)
        med = window[k // 2] if k % 2 else (window[k // 2 - 1] + window[k // 2]) / 2
        if abs(math.log(src[i] / med)) > math.log(1 + limit):
            out[i] = med
    return out


def build_macro(symbol, key, name):
    res_d = fetch(symbol, "2y", "1d")
    days, close, _ = clean_series(res_d)
    res_m = fetch(symbol, "20y", "1mo")
    mdays, mclose, _ = clean_series(res_m)
    if key == "usdvnd":  # an exchange rate does not move 10% in one bar
        close = drop_spikes(close, 0.10)
        mclose = drop_spikes(mclose, 0.10)
    monthly = month_end(mdays, mclose)
    cur = f"{days[-1].year:04d}-{days[-1].month:02d}"
    if monthly and monthly[-1][0] == cur:
        monthly[-1] = (cur, close[-1])
    else:
        monthly.append((cur, close[-1]))
    last = days[-1]
    y1 = value_at_or_before(days, close, last - dt.timedelta(days=365))
    m1 = value_at_or_before(days, close, last - dt.timedelta(days=30))
    out = {
        "key": key,
        "symbol": symbol,
        "name": name,
        "value": sig(close[-1]),
        "prev": sig(close[-2]),
        "asOf": last.isoformat(),
        "chg1m": r(pct(m1, close[-1])),
        "chg1y": r(pct(y1, close[-1])),
        "monthly": [[k, sig(v)] for k, v in monthly[-240:]],
    }
    if key == "vix":
        out["avg10y"] = r(sum(v for _, v in monthly[-120:]) / min(120, len(monthly)))
    return out


# ---------- market thermometer ----------

def clamp(x, lo=0.0, hi=100.0):
    return max(lo, min(hi, x))


def thermometer(assets, macro):
    """0 = extreme fear, 100 = extreme greed. Each part is explained on the page."""
    parts = []

    def asset(sym):
        return next((a for a in assets if a["symbol"] == sym), None)

    for sym, title in (("E1VFVN30.VN", "VN30 (ETF E1VFVN30)"), ("VOO", "S&P 500")):
        a = asset(sym)
        if not a or a.get("quoteOnly"):
            continue
        # trend: -10% below the 10m avg -> 0, +10% above -> 100
        if a["trend10m"] is not None:
            parts.append({"id": f"trend-{a['label']}", "label": f"Xu hướng {title}",
                          "detail": f"{vnum(a['trend10m'], 1, True)}% so với trung bình 10 tháng",
                          "score": round(clamp(50 + a["trend10m"] * 5))})
        # distance from all-time high: -30% -> 0, at the high -> 100
        if a["fromAth"] is not None:
            parts.append({"id": f"ath-{a['label']}", "label": f"Khoảng cách tới đỉnh {title}",
                          "detail": f"{vnum(a['fromAth'])}% so với đỉnh lịch sử",
                          "score": round(clamp(100 + a["fromAth"] * 100 / 30))})
        if a["rsi14"] is not None:
            parts.append({"id": f"rsi-{a['label']}", "label": f"RSI 14 phiên {title}",
                          "detail": f"RSI = {vnum(a['rsi14'], 0)} (trên 70: quá mua, dưới 30: quá bán)",
                          "score": round(clamp((a["rsi14"] - 25) * 100 / 50))})
    vix = macro.get("vix")
    if vix:
        # VIX 12 -> 100 (calm/greed), VIX 35 -> 0 (panic)
        parts.append({"id": "vix", "label": "Chỉ số sợ hãi VIX",
                      "detail": f"VIX = {vnum(vix['value'])} (trung bình 10 năm {vnum(vix.get('avg10y') or 0)})",
                      "score": round(clamp((35 - vix["value"]) * 100 / 23))})
    y10, y3m = macro.get("y10y"), macro.get("y3m")
    if y10 and y3m:
        spread = y10["value"] - y3m["value"]
        parts.append({"id": "curve", "label": "Đường cong lợi suất Mỹ (10 năm − 3 tháng)",
                      "detail": f"Chênh lệch {vnum(spread, 2, True)} điểm %; âm là đường cong đảo ngược",
                      "score": round(clamp(50 + spread * 25))})
    score = round(sum(p["score"] for p in parts) / len(parts)) if parts else 50
    return {"score": score, "parts": parts}


def notes(assets, macro, thermo):
    """Plain-language observations generated from the numbers (no opinions)."""
    out = []

    def asset(sym):
        return next((a for a in assets if a["symbol"] == sym), None)

    def v(x, d=1, sign=False):
        """Vietnamese number style: 1.234,5 and a real minus sign."""
        s = f"{abs(x):,.{d}f}".replace(",", "_").replace(".", ",").replace("_", ".")
        if x < 0:
            return "−" + s
        return ("+" + s) if sign and x > 0 else s

    idx = asset("^VNINDEX.VN")
    if idx and idx.get("chg1d") is not None:
        out.append(f"VN-Index {v(idx['price'], 2)} điểm, {v(idx['chg1d'], 2, True)}% trong phiên gần nhất.")
    vn = asset("E1VFVN30.VN")
    if vn and vn.get("trend10m") is not None:
        side = "trên" if vn["trend10m"] >= 0 else "dưới"
        out.append(f"Rổ VN30 (ETF E1VFVN30) đang ở {side} đường trung bình 10 tháng ({v(vn['trend10m'], 1, True)}%), "
                   f"cách đỉnh lịch sử {v(abs(vn['fromAth']))}%. Lợi nhuận 1 năm: {v(vn['chg1y'], 1, True)}%.")
    sp = asset("VOO")
    if sp and sp.get("trend10m") is not None:
        side = "trên" if sp["trend10m"] >= 0 else "dưới"
        out.append(f"S&P 500 (VOO) ở {side} trung bình 10 tháng ({v(sp['trend10m'], 1, True)}%); "
                   f"tăng trưởng kép 10 năm {v(sp['cagr10'])}%/năm tính cả cổ tức, tính bằng USD.")
    y10, y3m = macro.get("y10y"), macro.get("y3m")
    if y10 and y3m:
        spread = y10["value"] - y3m["value"]
        shape = "dốc lên (bình thường)" if spread > 0.25 else ("phẳng" if spread > -0.25 else "đảo ngược")
        out.append(f"Lợi suất TPCP Mỹ 10 năm {v(y10['value'], 2)}%, 3 tháng {v(y3m['value'], 2)}%: "
                   f"đường cong {shape}. Trái phiếu ngắn hạn hiện trả khoảng {v(y3m['value'])}%/năm bằng USD.")
    fx = macro.get("usdvnd")
    if fx and fx.get("chg1y") is not None:
        if fx["chg1y"] > 0:
            tail = "nên người giữ tài sản bằng USD được cộng thêm phần chênh tỷ giá."
        else:
            tail = "nên lợi nhuận của tài sản USD khi đổi ra tiền đồng bị bớt đi phần đó."
        out.append(f"USD/VND {v(fx['value'], 0)}; 1 năm qua tiền đồng {'mất giá' if fx['chg1y'] > 0 else 'lên giá'} "
                   f"{v(abs(fx['chg1y']))}% so với USD, {tail}")
    g = asset("GLD")
    if g and g.get("chg1y") is not None:
        out.append(f"Vàng (GLD) {v(g['chg1y'], 1, True)}% trong 1 năm. Mức sụt giảm sâu nhất từ trước tới nay "
                   f"theo giá cuối tháng là {v(abs(g['mdd']), 0)}%, vàng cũng có lúc giảm mạnh.")
    leaders = sorted([a for a in assets if a.get("chg1y") is not None], key=lambda a: a["chg1y"], reverse=True)
    if leaders:
        top, bottom = leaders[0], leaders[-1]
        out.append(f"Mạnh nhất 12 tháng trong danh sách: {top['label']} ({v(top['chg1y'], 1, True)}%); "
                   f"yếu nhất: {bottom['label']} ({v(bottom['chg1y'], 1, True)}%).")
    return out


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", required=True)
    args = ap.parse_args()

    # The previous file, if any, fills in for a symbol that fails this run.
    prev_assets, prev_macro = {}, {}
    try:
        with open(args.out, encoding="utf-8") as f:
            old = json.load(f)
        prev_assets = {a["symbol"]: a for a in old.get("assets", [])}
        prev_macro = old.get("macro", {})
    except FileNotFoundError:
        pass  # first run: nothing to fall back on
    except (OSError, ValueError) as e:
        print(f"Previous data unreadable, starting fresh: {e}", file=sys.stderr)

    # If Yahoo keeps answering 429, stop asking for the rest of this run.
    state = {"limited": 0}

    def attempt(fn, *a):
        if state["limited"] >= 2:
            raise RateLimited("skipped: Yahoo is rate limiting this run")
        try:
            out = fn(*a)
            state["limited"] = 0
            return out
        except RateLimited:
            state["limited"] += 1
            raise

    assets, errors, fresh = [], [], 0
    for row in ASSETS:
        try:
            assets.append(attempt(build_asset, *row))
            fresh += 1
            print("ok", row[1], file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{row[1]}: {e}")
            print("FAIL", row[1], e, file=sys.stderr)
            if row[1] in prev_assets:
                assets.append({**prev_assets[row[1]], "stale": True})
    # Vietnamese large caps stand in for months Yahoo is missing in the VN ETFs
    vn_proxies = [a for a in assets if a["group"] == "vn" and a["kind"] == "stock" and not a.get("stale")]
    for a in assets:
        if a.get("stale") or a.get("quoteOnly"):
            continue
        if a["group"] == "vn":
            fill_gaps(a, [p for p in vn_proxies if p is not a])
        finish_stats(a)

    macro = {}
    for sym, key, name in MACRO:
        try:
            macro[key] = attempt(build_macro, sym, key, name)
            print("ok", sym, file=sys.stderr)
        except Exception as e:  # noqa: BLE001
            errors.append(f"{sym}: {e}")
            print("FAIL", sym, e, file=sys.stderr)
            if key in prev_macro:
                macro[key] = {**prev_macro[key], "stale": True}

    if fresh == 0 or len(assets) < len(ASSETS) // 2 or "usdvnd" not in macro:
        print("Too many failures, not writing output (previous file kept)", file=sys.stderr)
        sys.exit(1)

    thermo = thermometer(assets, macro)
    data = {
        "generatedAt": dt.datetime.now(dt.timezone.utc).isoformat(timespec="seconds"),
        "source": "Yahoo Finance (query1.finance.yahoo.com)",
        "assets": assets,
        "macro": macro,
        "thermometer": thermo,
        "notes": notes(assets, macro, thermo),
        "errors": errors,
    }
    # write to a temporary file first so an interrupted run never leaves a half-written file
    out_dir = os.path.dirname(os.path.abspath(args.out))
    fd, tmp = tempfile.mkstemp(prefix=".market-", suffix=".json", dir=out_dir)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
        os.chmod(tmp, 0o644)
        os.replace(tmp, args.out)
    except BaseException:
        os.unlink(tmp)
        raise
    print(f"wrote {args.out}: {len(assets)} assets, {len(macro)} macro, errors={len(errors)}", file=sys.stderr)


if __name__ == "__main__":
    main()
