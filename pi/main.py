"""MT4 Trading Monitor V1 - Raspberry Pi side (read-only).

MonitorEA (on the Windows VPS) POSTs a JSON snapshot to /api/update
over Tailscale. This service keeps the latest snapshot and rotates
pages on the 16x2 LCD.

Nothing here can place, modify or close orders.
"""
import bisect
import collections
import hmac
import json
import logging
import math
import os
import queue
import threading
import time

from flask import Flask, jsonify, request

import config
import insights
import power
from lcd import (BIG_A, BIG_B, BIG_C, CHECK, CROSS, DOT, DOWN, FULL, HALF, HEART, SPARK, TDN,
                 TUP, UP, ConsoleLcd, I2CLcd)

log = logging.getLogger("mt4mon")

ORDER_TYPES = {0: "BUY", 1: "SELL", 2: "BLMT", 3: "SLMT", 4: "BSTP", 5: "SSTP"}

# ---------------------------------------------------------------------------
# Shared state
# ---------------------------------------------------------------------------
_state_lock = threading.Lock()
_state = {"data": None, "received_at": None, "updates": 0,
          "login": None, "login_changed_at": None}
# (time, equity, P/L) samples for the sparkline and trend arrow; ~2 h at one per 5 s.
_history = collections.deque(maxlen=1500)
HISTORY_STEP = 4.5                           # keep one sample per ~5 s even when data comes faster
ACCOUNT_NOTICE_SECONDS = 10
_redraw = threading.Event()                  # new data or a tap: draw the TFT now
_tracker = insights.Tracker(os.path.join(config.STATE_DIR, "day.json") if config.STATE_DIR else None)


def set_snapshot(data, now=None):
    now = time.monotonic() if now is None else now
    with _state_lock:
        acc = data["account"]
        login = acc.get("login")
        if login is not None and _state["login"] is not None and login != _state["login"]:
            # MT4 switched to another account: drop the old account's history so the
            # trend arrow / sparkline never mix two accounts, and announce the switch.
            _history.clear()
            _state["login_changed_at"] = now
            log.info("MT4 account changed: %s -> %s", _state["login"], login)
        if login is not None:
            _state["login"] = login
        merge_chart(data, _state["data"])
        _state["data"] = data
        _state["received_at"] = now
        _state["updates"] += 1
        if not _history or now - _history[-1][0] >= HISTORY_STEP:
            _history.append((now, acc["equity"], acc["profit"]))
    try:
        _tracker.update(data, now)
    except Exception:                        # the summary must never break data intake
        log.exception("insights update failed")
    _redraw.set()


TF_SECONDS = {"M1": 60, "M5": 300, "M15": 900, "M30": 1800, "H1": 3600, "H4": 14400, "D1": 86400}


def merge_chart(data, old):
    """Keep the chart current every second.

    MonitorEA sends candles only on a new bar or every 30 s. MT4's candles win for every
    closed minute; the running candle also follows the live price sent every second, and
    the Pi builds candles itself while MT4's are missing or late."""
    ch = data.get("chart")
    if not ch:
        return
    prev = (old or {}).get("chart") or {}
    step = TF_SECONDS.get(ch["tf"], 60)
    now = ch.get("server_time") or 0
    bars = {}
    if prev.get("bars") and (prev["symbol"], prev["tf"]) == (ch["symbol"], ch["tf"]):
        bars = {b[0]: list(b) for b in prev["bars"]}
    start = now - now % step if now else None
    for b in ch.get("bars") or []:                      # MT4's candle wins, also for the running one
        bars[b[0]] = list(b)
    if now:
        bid = ch["bid"]
        cur = bars.get(start)
        if cur is None:
            last = bars[max(bars)][4] if bars else bid   # open where the previous candle closed
            cur = bars[start] = [start, last, max(last, bid), min(last, bid), bid]
        cur[2], cur[3], cur[4] = max(cur[2], bid), min(cur[3], bid), bid
    ch["bars"] = [bars[t] for t in sorted(bars)][-200:]
    spreads = (prev.get("spreads") or [])[-299:] if prev.get("symbol") == ch["symbol"] else []
    spreads.append(ch["ask"] - ch["bid"])             # recent spreads: a wide one stands out
    ch["spreads"] = spreads
    ch["spread_usual"] = sorted(spreads)[len(spreads) // 2] if len(spreads) >= 30 else None
    if "objects" not in ch:                      # sent only when they change: keep the last ones
        same = prev.get("symbol") == ch["symbol"]
        ch["objects"] = prev.get("objects", []) if same else []
        ch["labels"] = prev.get("labels", []) if same else []


def account_notice(now):
    """'New account' screen for 10 s after MT4 switches account (None otherwise)."""
    with _state_lock:
        at, login, data = _state["login_changed_at"], _state["login"], _state["data"]
    if at is None or now - at >= ACCOUNT_NOTICE_SECONDS:
        return None
    server = str((data or {}).get("account", {}).get("server") or "")
    return (CHECK + " NEW ACCOUNT", (f"#{login}" if login is not None else server)[:16],
            ACCOUNT_NOTICE_SECONDS)


def get_snapshot():
    with _state_lock:
        return _state["data"], _state["received_at"], _state["updates"]


def get_history():
    with _state_lock:
        return list(_history)


# ---------------------------------------------------------------------------
# Validation
# ---------------------------------------------------------------------------
def _num(value):
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError
    if not math.isfinite(value):             # JSON NaN / Infinity
        raise ValueError
    return float(value)


MAX_OBJECTS, MAX_LABELS = 1500, 300
OBJECT_FIELDS = {"h": "niis", "v": "ii", "t": "ininiii", "r": "inini", "x": "insii", "a": "inii"}  # n number, i int, s text


def clean_objects(items):
    """Chart objects from MonitorEA: a kind letter and fixed fields, checked one by one."""
    if not isinstance(items, list):
        raise ValueError
    out = []
    for o in items[:MAX_OBJECTS]:                 # an EA can draw thousands: keep the first ones
        if not isinstance(o, list) or not o or o[0] not in OBJECT_FIELDS or len(o) != len(OBJECT_FIELDS[o[0]]) + 1:
            raise ValueError
        row = [o[0]]
        for kind, v in zip(OBJECT_FIELDS[o[0]], o[1:]):
            row.append(str(v)[:120] if kind == "s" else int(_num(v)) if kind == "i" else _num(v))
        out.append(row)
    return out


def clean_labels(items):
    if not isinstance(items, list):
        raise ValueError
    out = []
    for x in items[:MAX_LABELS]:
        if not isinstance(x, list) or len(x) != 5:
            raise ValueError
        out.append([int(_num(x[0])), int(_num(x[1])), int(_num(x[2])), str(x[3])[:120], int(_num(x[4]))])
    return out


def week_labels():
    """Names of the last 8 weeks (Monday dates), matching MonitorEA's week buckets."""
    now = time.time()
    monday = now - time.localtime(now).tm_wday * 86400
    names = [time.strftime("%d/%m", time.localtime(monday - 7 * 86400 * (7 - i))).lstrip("0") for i in range(7)]
    return names + ["THIS"]


def validate(payload):
    """Return (clean_dict, None) or (None, error_message)."""
    if not isinstance(payload, dict):
        return None, "payload must be a JSON object"
    acc = payload.get("account")
    if not isinstance(acc, dict):
        return None, "missing 'account'"
    try:
        for key in ("balance", "equity"):
            acc[key] = _num(acc.get(key))
        for key in ("margin", "free_margin", "margin_level", "profit"):
            acc[key] = _num(acc.get(key, 0))
    except ValueError:
        return None, "account numbers invalid"

    orders = payload.get("orders", [])
    if not isinstance(orders, list):
        return None, "'orders' must be a list"
    clean_orders = []
    for o in orders:
        if not isinstance(o, dict):
            return None, "order must be an object"
        try:
            clean_orders.append({
                "ticket": int(o.get("ticket", 0)),
                "symbol": str(o.get("symbol", "?")),
                "type": int(o.get("type", -1)),
                "lots": _num(o.get("lots", 0)),
                "profit": _num(o.get("profit", 0)),
                "open_price": _num(o.get("open_price", 0)),
                "sl": _num(o.get("sl", 0)),
                "tp": _num(o.get("tp", 0)),
                "magic": int(o.get("magic", 0)),
            })
        except (TypeError, ValueError):
            return None, "order fields invalid"
    payload["orders"] = clean_orders

    today = payload.get("today")             # MonitorEA 1.10+; missing/null = unknown
    if today is not None:
        if not isinstance(today, dict):
            return None, "'today' must be an object"
        try:
            clean = {"profit": _num(today.get("profit")), "closed": int(_num(today.get("closed", 0)))}
            if "days" in today:              # MonitorEA 1.20+: statistics
                days = today["days"]
                if not isinstance(days, list) or len(days) != 7:
                    raise ValueError
                clean["days"] = [_num(v) for v in days]
                for key in ("best", "worst", "week", "month"):
                    clean[key] = _num(today.get(key))
                for key in ("wins", "losses"):
                    clean[key] = int(_num(today.get(key)))
            st = today.get("month_stats")      # MonitorEA 1.40+: 30 days, 8 weeks, month by side
            if st is not None:
                if not isinstance(st, dict) or len(st.get("days30") or []) != 30 or len(st.get("weeks") or []) != 8:
                    raise ValueError
                clean["month_stats"] = {"days30": [_num(v) for v in st["days30"]],
                                        "weeks": [_num(v) for v in st["weeks"]],
                                        "week_labels": week_labels(),
                                        **{k: _num(st.get(k)) for k in ("buy", "sell", "month")},
                                        **{k: int(_num(st.get(k))) for k in ("closed", "wins")}}
                if "hours" in st:                # MonitorEA 1.42+: last 30 days by hour of closing
                    if len(st["hours"]) != 24 or len(st.get("hour_n") or []) != 24:
                        raise ValueError
                    clean["month_stats"]["hours"] = [_num(v) for v in st["hours"]]
                    clean["month_stats"]["hour_n"] = [int(_num(v)) for v in st["hour_n"]]
            payload["today"] = clean
        except (TypeError, ValueError):
            return None, "today fields invalid"

    chart = payload.get("chart")             # MonitorEA 1.40+: candles of the traded symbol
    if chart is not None:
        try:
            if not isinstance(chart, dict) or not isinstance(chart.get("symbol"), str):
                raise ValueError
            bars = chart.get("bars") or []
            if not isinstance(bars, list) or len(bars) > 300:
                raise ValueError
            clean_bars = []
            for b in bars:
                if not isinstance(b, list) or len(b) != 5:
                    raise ValueError
                t, o, h, l, c = (_num(v) for v in b)
                clean_bars.append([int(t), o, max(o, h, l, c), min(o, h, l, c), c])
            digits = int(_num(chart.get("digits", 2)))
            payload["chart"] = {
                "symbol": chart["symbol"][:16], "tf": str(chart.get("tf", ""))[:4],
                "digits": max(0, min(8, digits)), "bid": _num(chart["bid"]), "ask": _num(chart["ask"]),
                # candle times are broker server time: shift them to the Pi's local time
                "tz": time.localtime().tm_gmtoff - int(_num(chart.get("gmt_offset", 0))),
                "bars": clean_bars}
            c = payload["chart"]
            if "tick_value" in chart:            # extras for the full chart (each one optional)
                c["tick_value"], c["tick_size"] = _num(chart["tick_value"]), _num(chart["tick_size"])
            if "server_time" in chart:
                c["server_time"] = int(_num(chart["server_time"]))
            day = chart.get("day")
            if isinstance(day, list) and len(day) == 3:
                c["day"] = [_num(v) for v in day]
            c["gmt_offset"] = int(_num(chart.get("gmt_offset", 0)))
            rng = chart.get("range")             # MonitorEA 1.42+: today's high / low, ATR, stop-out
            if isinstance(rng, list) and len(rng) == 2:
                c["range"] = [_num(v) for v in rng]
            for key in ("atr", "stop_out"):
                if key in chart:
                    c[key] = _num(chart[key])
            if "so_mode" in chart:
                c["so_mode"] = int(_num(chart["so_mode"]))
            closed = chart.get("closed") or []
            if not isinstance(closed, list) or len(closed) > 100:
                raise ValueError
            c["closed"] = []
            for x in closed:
                if not isinstance(x, list) or len(x) != 5:
                    raise ValueError
                c["closed"].append([int(_num(x[0])), _num(x[1]), int(_num(x[2])), _num(x[3]), _num(x[4])])
            if "objects" in chart:               # MonitorEA 1.43+: what another EA drew on the chart
                c["objects"] = clean_objects(chart["objects"])
                c["labels"] = clean_labels(chart.get("labels") or [])
        except (TypeError, ValueError, KeyError):
            return None, "chart fields invalid"

    for key in ("terminal", "capybara", "monitor"):
        if not isinstance(payload.get(key, {}), dict):
            return None, f"'{key}' must be an object"
        payload.setdefault(key, {})
    return payload, None


# ---------------------------------------------------------------------------
# Page building (pure function -> easy to test without hardware)
# ---------------------------------------------------------------------------
def money(v, width):
    """Fit a number into `width` chars: 2 decimals, then 0, then k/M."""
    for text in (f"{v:,.2f}", f"{v:.2f}", f"{v:.0f}"):
        if len(text) <= width:
            return text
    for div, suffix in ((1e3, "k"), (1e6, "M")):
        text = f"{v / div:.1f}{suffix}"
        if len(text) <= width:
            return text
    return "#" * width


def signed(v, width):
    if v < 0:
        return money(v, width)
    return "+" + money(v, width - 1)


def row(label, value_text):
    """Label on the left, value right-aligned in 16 columns."""
    space = 16 - len(label)
    return label + value_text.rjust(space)[-space:]


def arrow(v):
    return UP if v >= 0 else DOWN


def mark(v):
    return CHECK if v else (CROSS if v is not None else "?")


def bar(frac, cells):
    """Gauge with half-cell steps: FULL / HALF / DOT(empty)."""
    frac = max(0.0, min(1.0, frac))
    halves = round(frac * cells * 2)
    out = FULL * (halves // 2) + (HALF if halves % 2 else "")
    return out + DOT * (cells - len(out))


def pct_text(p):
    if p >= 99.5:
        return "100%"
    return f"{p:.2f}%" if p < 10 else f"{p:.1f}%"


# --- Big digits: 3 columns x 2 rows each (F = full block, A/B/C = stripes) ---
_F, _S = FULL, " "
BIG_DIGITS = {
    "0": (_F + BIG_A + _F, _F + BIG_B + _F),
    "1": (BIG_A + _F + _S, BIG_B + _F + BIG_B),
    "2": (BIG_C + BIG_C + _F, _F + BIG_B + BIG_B),
    "3": (BIG_C + BIG_C + _F, BIG_B + BIG_B + _F),
    "4": (_F + BIG_B + _F, _S + _S + _F),
    "5": (_F + BIG_C + BIG_C, BIG_B + BIG_B + _F),
    "6": (_F + BIG_C + BIG_C, _F + BIG_B + _F),
    "7": (BIG_A + BIG_A + _F, _S + _S + _F),
    "8": (_F + BIG_C + _F, _F + BIG_B + _F),
    "9": (_F + BIG_C + _F, BIG_B + BIG_B + _F),
}


def big_pl(pl, beat):
    """P/L as big 2-row digits: arrow + heart on the left, decimals on the right."""
    a = abs(pl)
    whole, dec = f"{a:.2f}".split(".")
    tail1, tail2 = "P/L", "." + dec
    if len(whole) > 4:                       # 10,000+ -> thousands with a small 'k'
        whole, tail2 = str(int(round(a / 1000)))[-4:], "  k"
    top = " ".join(BIG_DIGITS[d][0] for d in whole)
    bottom = " ".join(BIG_DIGITS[d][1] for d in whole)
    if len(whole) == 4:                      # 15 columns: no room for decimals
        return arrow(pl) + top, beat + bottom
    pad = " " * (16 - 1 - len(top) - 3)
    return arrow(pl) + pad + top + tail1, beat + pad + bottom + tail2


def _value_at(times, values, t):
    """Last value recorded at or before time t (None if none yet)."""
    i = bisect.bisect_right(times, t)
    return values[i - 1] if i else None


def trend_char(hist, now, pl, window=30):
    """Thin arrow: is P/L higher or lower than `window` seconds ago?"""
    times = [h[0] for h in hist]
    old = _value_at(times, [h[2] for h in hist], now - window)
    if old is None or abs(pl - old) < 0.005:
        return " "
    return TUP if pl > old else TDN


def sparkline(hist, now, cells=16, span=3600):
    """Equity over the last `span` seconds as `cells` bars. Returns (bars, change)."""
    times, eqs = [h[0] for h in hist], [h[1] for h in hist]
    step = span / cells
    pts = [_value_at(times, eqs, now - span + step * (i + 1)) for i in range(cells)]
    vals = [v for v in pts if v is not None]
    if not vals:
        return " " * cells, None
    if len(vals) < 2:                        # just started: nothing to compare yet
        return "".join(" " if v is None else SPARK[3] for v in pts), None
    lo, hi = min(vals), max(vals)
    out = []
    for v in pts:
        if v is None:
            out.append(" ")
        elif hi - lo < 0.01:
            out.append(SPARK[3])             # flat: a level line in the middle
        else:
            lvl = 1 + round((v - lo) / (hi - lo) * 7)
            out.append(FULL if lvl >= 8 else SPARK[lvl - 1])
    return "".join(out), pts[-1] - vals[0]


def build_pages(data, received_at, now, tick=0, hist=()):
    """Return (pages, alert). Each page is (line1, line2, seconds)."""
    H, P = config.HOME_SECONDS, config.PAGE_SECONDS
    if data is None:
        return [("MT4 MONITOR V1", "Waiting for MT4", P)], False

    age = max(0, int(now - received_at))
    acc = data["account"]
    term = data.get("terminal", {})
    capy = data.get("capybara", {})
    orders = data["orders"]
    cur = str(acc.get("currency", ""))[:3]
    bal, eq, pl = acc["balance"], acc["equity"], acc["profit"]

    if age > config.STALE_SECONDS:
        # Data can no longer be trusted: say so first, then show last values.
        return [
            ("!! MT4 NO DATA", row("last ", f"{age}s ago"), P),
            ("(OLD) BAL " + money(bal, 6), "(OLD) EQ  " + money(eq, 6), P),
        ], True

    alerts = []
    broker = term.get("connected")
    if broker is False:
        alerts.append(("!! BROKER", "DISCONNECTED", P))
    auto = term.get("trade_allowed")
    if auto is False:
        alerts.append(("!! AUTOTRADING", "IS OFF", P))
    dd = -pl / bal * 100 if bal > 0 else 0.0
    if config.DD_ALERT_PCT > 0 and dd >= config.DD_ALERT_PCT:
        alerts.append(("!! DRAWDOWN", row(f"-{dd:.1f}% ", money(pl, 16 - len(f"-{dd:.1f}% "))), P))

    beat = HEART if tick % 2 == 0 else " "

    if config.SINGLE_PAGE:
        # Everything that matters on one screen; alerts alternate with it.
        n_market = sum(1 for o in orders if o["type"] in (0, 1))
        ok = mark(broker is not False and auto is not False)
        right = f"ORD {n_market}{beat}"
        room = 16 - len(right) - 1          # keep one space between the two
        trend = trend_char(hist, now, pl)
        detail = (row(arrow(pl) + signed(pl, room - 2) + trend, right),
                  "EQ " + money(eq, 11).rjust(11) + " " + ok, P)
        big = (*big_pl(pl, beat), config.BIG_SECONDS)
        pages = [big, detail]
        if config.SPARK_SECONDS > 0:          # optional 1-hour equity sparkline page
            bars, change = sparkline(hist, now)
            label = "EQ 1H" if change is None else row("EQ 1H ", arrow(change) + signed(change, 9))
            pages.append((label, bars, config.SPARK_SECONDS))
        return alerts + pages, bool(alerts)

    # Home: P/L with direction arrow, blinking heart = data is live, equity.
    left = f"{arrow(pl)} {signed(pl, 9)}"
    pages = [(row(left, f"{beat}{age}s"), row("EQ ", money(eq, 13)), H)]

    pages.append((row("BAL ", money(bal, 12)), row("FREE ", money(acc["free_margin"], 11)), P))

    used = acc["margin"] / eq * 100 if eq > 0 else 0.0
    pages.append((row("MARGIN ", money(acc["margin"], 9)),
                  "USE" + bar(used / 100, 7) + pct_text(used).rjust(6), P))

    pages.append((row(f"LINK {mark(True)}", f"{age}s {cur}"),
                  f"BROKER{mark(broker)}  AUTO{mark(term.get('trade_allowed'))}", P))

    # Capybara/CapyTrend: never claimed as RUNNING - only magic-number evidence.
    magic = capy.get("magic_filter", -1)
    if isinstance(magic, int) and magic >= 0:
        n = capy.get("magic_orders", 0)
        p = float(capy.get("magic_profit", 0.0))
        lbl = f"ORD {n} "
        pages.append(("CAPY UNVERIFIED", row(lbl, arrow(p) + signed(p, 15 - len(lbl))), P))

    # Orders: only when there are any.
    if orders:
        market = [o for o in orders if o["type"] in (0, 1)]
        buys = sum(1 for o in market if o["type"] == 0)
        lots = sum(o["lots"] for o in market)
        total = sum(o["profit"] for o in orders)
        lbl = f"LOT {lots:.2f} "
        pages.append((f"ORD {len(market)} B{buys} S{len(market) - buys} P{len(orders) - len(market)}",
                      row(lbl, arrow(total) + signed(total, 15 - len(lbl))), P))
        for o in orders[: config.MAX_ORDER_PAGES]:
            typ = ORDER_TYPES.get(o["type"], "?")
            lots_txt = f"{o['lots']:.2f}"
            sym_room = 16 - len(typ) - len(lots_txt) - 2
            lbl = f"{o['ticket']} "
            pages.append((row(f"{o['symbol'][:sym_room]} {typ} ", lots_txt),
                          row(lbl, arrow(o["profit"]) + signed(o["profit"], 15 - len(lbl))), P))
        if len(orders) > config.MAX_ORDER_PAGES:
            pages.append(("ORDERS", f"+{len(orders) - config.MAX_ORDER_PAGES} more not shown", P))

    return alerts + pages, bool(alerts)


def in_night(hour):
    s, e = config.NIGHT_START, config.NIGHT_END
    if s < 0 or e < 0 or s == e:
        return False
    return s <= hour < e if s < e else (hour >= s or hour < e)


def backlight_on(alert, tick, hour):
    if alert:
        return tick % 2 == 0          # blink to get attention, day or night
    return not in_night(hour)


# ---------------------------------------------------------------------------
# LCD worker
# ---------------------------------------------------------------------------
def make_lcd():
    if not config.LCD_ENABLED:
        return ConsoleLcd()
    return I2CLcd(bus=config.I2C_BUS, address=config.LCD_ADDRESS)


WIFI_STATE_FILE = "/run/mt4-wifi/state.json"   # written by wifi_setup.py


def read_wifi_state():
    try:
        with open(WIFI_STATE_FILE) as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def wifi_pages(ws):
    """LCD pages while the Pi is in Wi-Fi setup mode (None = show MT4 data)."""
    mode = ws.get("mode")
    P = config.PAGE_SECONDS
    if mode == "setup":
        pages = [
            ("WIFI SETUP MODE", "Join on phone:", P),
            (str(ws.get("ap_ssid", ""))[:16], "PASS " + str(ws.get("ap_pass", "")), P)
            if len(str(ws.get("ap_pass", ""))) <= 11 else
            ("WIFI PASSWORD:", str(ws.get("ap_pass", ""))[:16], P),
            ("THEN OPEN", str(ws.get("url", "http://10.42.0.1"))[7:23] or "10.42.0.1", P),
        ]
        if ws.get("error"):
            pages.insert(0, ("WIFI FAILED", "Try again", P))
        return pages
    if mode == "connecting":
        return [("WIFI CONNECTING", str(ws.get("target", ""))[:16], P)]
    if mode == "connected" and time.time() < float(ws.get("until") or 0):
        # Shown once for 10 s right after joining a Wi-Fi through setup mode.
        ip = str(ws.get("ip") or "no IP yet")
        return [(CHECK + " WIFI CONNECTED", ("IP " + ip) if len(ip) <= 13 else ip[:16], 10)]
    return None


# ---------------------------------------------------------------------------
# 3.5" colour TFT (MT4MON_DISPLAY=tft35)
# ---------------------------------------------------------------------------
def equity_points(hist, now, n=60, span=3600):
    """Equity sampled at n even steps over the last `span` seconds (None = no data yet)."""
    times, eqs = [h[0] for h in hist], [h[1] for h in hist]
    return [_value_at(times, eqs, now - span + span * (i + 1) / n) for i in range(n)]


def trend_sign(hist, now, pl, window=30):
    t = trend_char(hist, now, pl, window)
    return 1 if t == TUP else -1 if t == TDN else 0


def build_tft_frames(data, received_at, now, tick, hist, ws, notice):
    """Return [(draw, seconds)] for the TFT, mirroring the 1602 logic.

    `draw()` makes the image, so only the page that is actually shown gets rendered."""
    import tft
    P = config.PAGE_SECONDS
    if ws.get("mode") in ("setup", "connecting") or (
            ws.get("mode") == "connected" and time.time() < float(ws.get("until") or 0)):
        return [(lambda: tft.render_wifi(ws, tick), P)]
    if notice:
        return [(lambda: tft.render_message("NEW ACCOUNT", notice[1], tft.GREEN), P)]
    if data is None:
        return [(lambda: tft.render_message("MT4 MONITOR", "Waiting for MT4..."), P)]
    age = max(0, int(now - received_at))
    acc = data["account"]
    if age > config.STALE_SECONDS:
        return [(lambda: tft.render_alert(
            "MT4 NO DATA", f"No update for {age} seconds",
            f"Last: Balance {tft.money(acc['balance'])}  Equity {tft.money(acc['equity'])}"), P)]
    alerts = []
    term = data.get("terminal", {})
    if term.get("connected") is False:
        alerts.append(lambda: tft.render_alert("BROKER DISCONNECTED", "MT4 lost its connection to the broker"))
    if term.get("trade_allowed") is False:
        alerts.append(lambda: tft.render_alert("AUTOTRADING IS OFF", "Turn the AutoTrading button back on in MT4",
                                               level="warning"))
    bal, pl = acc["balance"], acc["profit"]
    dd = -pl / bal * 100 if bal > 0 else 0.0
    if config.DD_ALERT_PCT > 0 and dd >= config.DD_ALERT_PCT:
        alerts.append(lambda: tft.render_alert(f"DRAWDOWN -{dd:.1f}%", f"Floating P/L {tft.signed(pl)}"))
    has_orders = bool(data.get("orders"))
    trend, chart = trend_sign(hist, now, pl), equity_points(hist, now)
    if config.TFT_LAYOUT == "all":
        # One page with everything; alerts interleave; the rest only by tapping (None = tap-only)
        thai = config.LANG == "th" and tft.has_thai()
        ins = _tracker.view(data, hist, now, thai)
        main_page = (lambda: tft.render_all(data, age, tick, trend, chart, sysinfo(), ins), config.BIG_SECONDS)
        magic = data.get("monitor", {}).get("stats_magic")
        note = f"magic {magic}" if isinstance(magic, int) and magic >= 0 else ("ทุกออเดอร์" if thai else "all orders")
        extra = [(lambda: tft.render_stats(data, age, tick, ins), None),
                 (lambda: tft.render_price(data, age, tick, ins), None),
                 (lambda: tft.render_panel(data, age, tick, ins), None),
                 (lambda: tft.render_month(data, age, tick, ins, note), None),
                 (lambda: tft.render_hours(data, age, tick, ins, note), None),
                 (lambda: tft.render_dashboard(data, age, tick, trend, chart, 0, 1), None)]
        if has_orders:
            extra.append((lambda: tft.render_orders(data, age, tick, 0, 1), None))
        return [main_page] + [(a, P) for a in alerts] + extra
    count = 2 if has_orders else 1
    pages = [(lambda: tft.render_dashboard(data, age, tick, trend, chart, 0, count), config.BIG_SECONDS)]
    if has_orders:
        pages.append((lambda: tft.render_orders(data, age, tick, 1, count), config.PAGE_SECONDS))
    return [(a, P) for a in alerts] + pages


_SYSINFO = {"at": -1e9, "info": {}, "busy": False}


def sysinfo():
    """Footer info, refreshed every 15 s in the background so a slow nmcli never delays a frame."""
    if not _SYSINFO["busy"] and time.monotonic() - _SYSINFO["at"] >= 15:
        _SYSINFO["busy"] = True
        threading.Thread(target=_refresh_sysinfo, daemon=True).start()
    return _SYSINFO["info"]


def _refresh_sysinfo():
    """Pi Wi-Fi name/signal, IP and CPU temperature."""
    import re
    import socket
    import subprocess
    info = {}
    try:
        out = subprocess.run(["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL", "dev", "wifi", "list", "--rescan", "no"],
                             capture_output=True, text=True, timeout=3).stdout
        for line in out.splitlines():
            if line.startswith("*"):
                parts = re.split(r"(?<!\\):", line)       # nmcli -t escapes ':' as '\:'
                info["wifi"] = parts[1].replace("\\:", ":")
                info["signal"] = parts[2]
                break
    except Exception:
        pass
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("192.0.2.1", 9))          # no packet is sent; just picks the LAN interface
            info["ip"] = s.getsockname()[0]
    except Exception:
        pass
    try:
        with open("/sys/class/thermal/thermal_zone0/temp") as f:
            info["temp"] = int(f.read().strip()) / 1000
    except Exception:
        pass
    _SYSINFO.update(at=time.monotonic(), info=info, busy=False)


def is_urgent(data, received_at, now):
    """Worth waking a dark screen for: danger, broker / AutoTrading off, or no data."""
    if data is None:
        return False
    term = data.get("terminal", {})
    return (now - received_at > config.STALE_SECONDS or term.get("connected") is False
            or term.get("trade_allowed") is False or insights.risk(data)["level"] == insights.DANGER)


def page_name(draw):
    """Which page a frame draws (frames are built anew every second, so pins go by name)."""
    code = getattr(draw, "__code__", None)
    return next((n for n in (code.co_names if code else ()) if n.startswith("render_")), None)


def load_pin():
    try:
        with open(os.path.join(config.STATE_DIR, "pin.txt"), encoding="ascii") as f:
            return f.read().strip() or None
    except (OSError, TypeError, ValueError):
        return None


def save_pin(name):
    if not config.STATE_DIR:
        return
    try:
        with open(os.path.join(config.STATE_DIR, "pin.txt"), "w", encoding="ascii") as f:
            f.write(name or "")
    except OSError as exc:
        log.warning("pin not saved: %s", exc)


def tft_loop(stop_event):
    """Draw when data arrives or the screen is tapped, and at least once a second."""
    import tft
    out = None
    index, page_started, tick = 0, 0.0, 0
    hold_until = 0.0                    # after a tap, stay on the chosen page a while
    gestures, menu = queue.SimpleQueue(), power.Menu()
    pinned, shown, hint_until = load_pin(), None, 0.0      # a page kept on screen (survives restarts)
    thai = config.LANG == "th" and tft.has_thai()
    if not config.TFT_PREVIEW:
        def on_gesture(kind):
            gestures.put(kind)
            _redraw.set()
        threading.Thread(target=tft.watch_touch, args=(on_gesture, stop_event),
                         daemon=True).start()
    while not stop_event.is_set():
        try:
            if out is None:
                out = (tft.PngOutput(config.TFT_PREVIEW) if config.TFT_PREVIEW
                       else tft.FramebufferOutput(config.TFT_FB or None, config.TFT_ROTATE))
                out.show(tft.render_message("MT4 MONITOR", "Starting..."))
                page_started = time.monotonic()
            now = time.monotonic()
            data, received_at, _ = get_snapshot()
            next_page = False
            while not gestures.empty():
                meaning = menu.gesture(gestures.get(), now)
                if meaning == "page":
                    if pinned:
                        hint_until = now + 3                 # a tap does not leave a kept page: say how
                    else:
                        next_page = True
                elif meaning == "pin":
                    pinned = None if pinned else shown
                    save_pin(pinned)
                    log.info("touch screen: %s", f"keep page {pinned}" if pinned else "page released")
                elif meaning in ("reboot", "poweroff"):
                    log.info("touch screen: %s", meaning)
                    _tracker.flush()
                    out.show(tft.render_goodbye(meaning, thai))
                    if not power.request(meaning):
                        log.warning("power helper missing - run install.sh again")
                        menu.failed()
                        out.show(tft.render_message("NOT AVAILABLE", "Run install.sh again"))
                        stop_event.wait(4)
            menu.tick(now, is_urgent(data, received_at, now))
            if menu.mode == "done":
                stop_event.wait(1)
                continue
            if menu.mode != "pages":
                items = [(a, "Unpin page", "เลิกค้างหน้า") if a == "pin" and pinned else (a, en, th)
                         for a, en, th in power.ITEMS]
                out.show(tft.render_power_menu(items, menu.index, thai) if menu.mode == "menu"
                         else tft.Image.new("RGB", (tft.W, tft.H)))
                _redraw.wait(1)
                _redraw.clear()
                continue
            frames = build_tft_frames(data, received_at, now, tick, get_history(),
                                      read_wifi_state(), account_notice(now))
            names = [page_name(f[0]) for f in frames]
            if pinned and pinned in names:               # kept page: no rotation, no alert pages
                index = names.index(pinned)
                im = frames[index][0]()
                out.show(tft.pin_badge(im, now < hint_until, is_urgent(data, received_at, now), thai))
                shown = pinned
                tick += 1
                _redraw.wait(1)
                _redraw.clear()
                continue
            if next_page:                             # tap = next page, then hold it 20 s
                index, page_started, hold_until = (index + 1) % len(frames), now, now + 20
            if index >= len(frames):
                index, page_started = 0, now
            elif now >= hold_until and (frames[index][1] is None or now - page_started >= frames[index][1]):
                index, page_started = (index + 1) % len(frames), now
                while frames[index][1] is None:       # tap-only pages are skipped when rotating
                    index = (index + 1) % len(frames)
            out.show(frames[index][0]())
            shown = names[index]
            tick += 1
        except OSError as exc:  # framebuffer missing (driver not loaded yet): retry
            log.warning("TFT error: %s (retrying)", exc)
            out = None
            stop_event.wait(5)
        except Exception:
            log.exception("TFT render failed")
        _redraw.wait(1)                               # wake early on new data or a tap
        _redraw.clear()


def boot_animation(lcd, stop_event):
    """Title + a loading bar that fills left to right (~1.5 s)."""
    title = "MT4 MONITOR V1".center(16)
    for i in range(17):
        lcd.show(title, FULL * i)
        stop_event.wait(0.08)
    lcd.show(title, "Ready".center(16))
    stop_event.wait(0.6)


def lcd_loop(stop_event):
    """Ticks once a second: heart blink, live age, per-page dwell, backlight."""
    lcd = None
    index, page_started, tick = 0, 0.0, 0
    while not stop_event.is_set():
        try:
            if lcd is None:
                lcd = make_lcd()
                boot_animation(lcd, stop_event)
                page_started = time.monotonic()
            now = time.monotonic()
            data, received_at, _ = get_snapshot()
            pages = wifi_pages(read_wifi_state())
            if not pages:
                notice = account_notice(now)
                pages = [notice] if notice else None
            setup_screen = bool(pages)
            if setup_screen:
                alert = False             # setup instructions: steady light, no blinking
            else:
                pages, alert = build_pages(data, received_at, now, tick, get_history())
            if index >= len(pages):
                index, page_started = 0, now
            elif now - page_started >= pages[index][2]:
                index, page_started = (index + 1) % len(pages), now
            line1, line2, _ = pages[index]
            lcd.show(line1, line2)
            lcd.set_backlight(setup_screen or backlight_on(alert, tick, time.localtime().tm_hour))
            tick += 1
        except OSError as exc:  # I2C glitch / loose wire: retry, don't die
            log.warning("LCD error: %s (retrying)", exc)
            if lcd is not None:
                lcd.close()
            lcd = None
        except Exception:
            log.exception("page render failed")
        stop_event.wait(1)
    if lcd is not None:
        lcd.set_backlight(True)
        lcd.show("MT4 MONITOR V1", "Stopped")
        lcd.close()


# ---------------------------------------------------------------------------
# HTTP API
# ---------------------------------------------------------------------------
app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = config.MAX_PAYLOAD_BYTES


def _authorized():
    sent = request.headers.get("X-API-Key", "")
    return bool(config.API_KEY) and hmac.compare_digest(sent, config.API_KEY)


_rejects = {}


@app.post("/api/update")
def api_update():
    if not _authorized():
        return jsonify(ok=False, error="unauthorized"), 401
    payload = request.get_json(silent=True)
    clean, err = validate(payload)
    if err:
        now = time.monotonic()
        if _rejects.get(err, -1e9) < now - 300:  # say why, once per 5 minutes per reason
            _rejects[err] = now
            log.warning("update rejected: %s (%d bytes)", err, request.content_length or 0)
        return jsonify(ok=False, error=err), 400
    set_snapshot(clean)
    return jsonify(ok=True)


@app.get("/api/status")
def api_status():
    if not _authorized():
        return jsonify(ok=False, error="unauthorized"), 401
    data, received_at, updates = get_snapshot()
    age = None if received_at is None else round(time.monotonic() - received_at, 1)
    return jsonify(ok=True, age_seconds=age, updates=updates, data=data)


@app.get("/health")
def health():
    _, received_at, updates = get_snapshot()
    age = None if received_at is None else round(time.monotonic() - received_at, 1)
    stale = age is None or age > config.STALE_SECONDS
    return jsonify(ok=True, mt4_age_seconds=age, mt4_stale=stale, updates=updates)


def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    if not config.API_KEY:
        raise SystemExit("MT4MON_API_KEY is not set - refusing to start without an API key.")

    stop = threading.Event()
    loop = tft_loop if config.DISPLAY == "tft35" else lcd_loop
    worker = threading.Thread(target=loop, args=(stop,), daemon=True)
    worker.start()

    from waitress import serve

    log.info("Listening on %s:%s (LCD %s)", config.HOST, config.PORT,
             f"0x{config.LCD_ADDRESS:02X}" if config.LCD_ENABLED else "console")
    try:
        serve(app, host=config.HOST, port=config.PORT, threads=4)
    finally:
        stop.set()
        worker.join(timeout=3)


if __name__ == "__main__":
    main()
