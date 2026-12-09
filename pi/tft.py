"""MT4 Trading Monitor - 3.5" 480x320 colour TFT pages (Pillow).

Renders the same data as the 1602 LCD into full-colour pages:
dashboard (big P/L, cards, 1-hour equity chart), orders table, alert pages,
Wi-Fi setup (with QR code when python3-qrcode is installed), waiting screen.

Output goes to a Linux framebuffer (/dev/fbN, RGB565) or, for previews, to PNG.
Read-only like the rest of the project: nothing here can trade.
"""
import glob
import os
import re
import time

from PIL import Image, ImageDraw, ImageFont

import config

W, H = 480, 320

# --- Theme ---------------------------------------------------------------
BG = (13, 17, 23)
CARD = (24, 31, 40)
LINE = (44, 54, 66)
TEXT = (232, 237, 242)
MUTED = (139, 152, 165)
GREEN = (46, 204, 113)
RED = (255, 92, 92)
AMBER = (245, 176, 65)
BLUE = (76, 154, 255)

# --- Fonts (DejaVu on the Pi, Arial/Segoe on Windows for previews) ---------
_FONT_DIRS = ["/usr/share/fonts/truetype/dejavu", "C:/Windows/Fonts"]
_FONT_FILES = {
    "bold": ["DejaVuSans-Bold.ttf", "segoeuib.ttf", "arialbd.ttf"],
    "regular": ["DejaVuSans.ttf", "segoeui.ttf", "arial.ttf"],
    "mono": ["DejaVuSansMono-Bold.ttf", "consola.ttf"],
}
# Thai text (summary line): Loma if installed, else FreeSerif; Leelawadee/Tahoma on Windows.
_THAI_FONTS = ["/usr/share/fonts/truetype/tlwg/Loma-Bold.ttf",
               "/usr/share/fonts/truetype/freefont/FreeSerifBold.ttf",
               "C:/Windows/Fonts/LeelaUIb.ttf", "C:/Windows/Fonts/tahomabd.ttf"]
_thai_path = next((p for p in _THAI_FONTS if os.path.exists(p)), None)
_font_cache = {}


def has_thai():
    return _thai_path is not None


def font(kind, size):
    key = (kind, size)
    if kind == "thai" and key not in _font_cache:
        if not has_thai():
            return font("bold", size)
        _font_cache[key] = ImageFont.truetype(_thai_path, size)
    if key not in _font_cache:
        for d in _FONT_DIRS:
            for name in _FONT_FILES[kind]:
                path = os.path.join(d, name)
                if os.path.exists(path):
                    _font_cache[key] = ImageFont.truetype(path, size)
                    break
            if key in _font_cache:
                break
        else:
            _font_cache[key] = ImageFont.load_default()
    return _font_cache[key]


# --- Helpers -------------------------------------------------------------
def money(v, decimals=2):
    return f"{v:,.{decimals}f}"


def signed(v, decimals=2):
    return ("+" if v >= 0 else "-") + money(abs(v), decimals)


def pl_colour(v):
    return GREEN if v > 0 else RED if v < 0 else TEXT


def text_w(d, s, f):
    l, t, r, b = d.textbbox((0, 0), s, font=f)
    return r - l


def fit_font(d, s, kind, size, max_w, min_size=18):
    """Largest font size (<= size) that fits s into max_w pixels."""
    while size > min_size and text_w(d, s, font(kind, size)) > max_w:
        size -= 2
    return font(kind, size)


def card(d, box, radius=10, fill=CARD):
    d.rounded_rectangle(box, radius=radius, fill=fill)


def triangle(d, x, y, size, up, fill):
    if up:
        d.polygon([(x, y + size), (x + size, y + size), (x + size / 2, y)], fill=fill)
    else:
        d.polygon([(x, y), (x + size, y), (x + size / 2, y + size)], fill=fill)


def chip(d, x, y, label, ok, f=None):
    """Small status pill: green when ok, red when not. Returns its width."""
    f = f or font("bold", 13)
    colour = GREEN if ok else RED
    w = text_w(d, label, f) + 26
    d.rounded_rectangle((x, y, x + w, y + 22), radius=11, fill=(colour[0] // 5, colour[1] // 5, colour[2] // 5))
    d.ellipse((x + 8, y + 7, x + 16, y + 15), fill=colour)
    d.text((x + 20, y + 3), label, font=f, fill=colour)
    return w


def page_dots(d, index, count):
    if count < 2:
        return
    x0 = W // 2 - (count * 14) // 2
    for i in range(count):
        c = TEXT if i == index else LINE
        d.ellipse((x0 + i * 14, H - 10, x0 + i * 14 + 6, H - 4), fill=c)


def new_page():
    im = Image.new("RGB", (W, H), BG)
    return im, ImageDraw.Draw(im)


# --- Status bar ----------------------------------------------------------
def status_bar(d, data, age, tick):
    acc = data["account"]
    term = data.get("terminal", {})
    d.rectangle((0, 0, W, 34), fill=CARD)
    x = W - 12
    clock = time.strftime("%H:%M")
    cw = text_w(d, clock, font("bold", 14))
    d.text((x - cw, 9), clock, font=font("bold", 14), fill=MUTED)
    x -= cw + 10
    for label, ok in (("AUTO", term.get("trade_allowed") is not False),
                      ("BROKER", term.get("connected") is not False)):
        w = text_w(d, label, font("bold", 13)) + 26
        x -= w
        chip(d, x, 6, label, ok)
        x -= 6
    live = f"LIVE {age}s"
    w = text_w(d, live, font("bold", 13)) + 26
    x -= w
    # Blinking dot = data is arriving (same meaning as the heart on the 1602).
    d.rounded_rectangle((x, 6, x + w, 28), radius=11, fill=(9, 41, 23))
    if tick % 2 == 0:
        d.ellipse((x + 8, 13, x + 16, 21), fill=GREEN)
    d.text((x + 20, 9), live, font=font("bold", 13), fill=GREEN)
    # Title + account number in the space left of the chips; shorten the title if needed.
    login = acc.get("login")
    acct_txt = f"#{login}" if login is not None else ""
    room = x - 12 - 10
    af = font("regular", 13)
    for title in ("MT4 MONITOR", "MT4"):
        tf = font("bold", 15)
        need = text_w(d, title, tf) + (8 + text_w(d, acct_txt, af) if acct_txt else 0)
        if need <= room or title == "MT4":
            break
    d.text((12, 8), title, font=tf, fill=TEXT)
    if acct_txt and need <= room:
        d.text((12 + text_w(d, title, tf) + 8, 10), acct_txt, font=af, fill=MUTED)


# --- Equity chart --------------------------------------------------------
def equity_chart(d, box, points):
    """Line + soft fill of equity samples (list of floats, oldest first)."""
    x0, y0, x1, y1 = box
    vals = [p for p in points if p is not None]
    if len(vals) < 2:
        d.text((x0, (y0 + y1) // 2 - 8), "collecting data...", font=font("regular", 13), fill=MUTED)
        return
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1.0
    n = len(points)
    xy = []
    for i, p in enumerate(points):
        if p is None:
            continue
        x = x0 + (x1 - x0) * i / (n - 1)
        y = y1 - (y1 - y0) * (p - lo) / span
        xy.append((x, y))
    colour = GREEN if vals[-1] >= vals[0] else RED
    fill = (colour[0] // 6, colour[1] // 6, colour[2] // 6)
    d.polygon(xy + [(xy[-1][0], y1), (xy[0][0], y1)], fill=fill)
    d.line(xy, fill=colour, width=2)
    d.ellipse((xy[-1][0] - 3, xy[-1][1] - 3, xy[-1][0] + 3, xy[-1][1] + 3), fill=colour)


# --- Pages ---------------------------------------------------------------
def render_dashboard(data, age, tick, trend=0, chart=None, index=0, count=2):
    """trend: +1 rising / -1 falling / 0 flat (vs 30 s ago). chart: equity samples."""
    im, d = new_page()
    status_bar(d, data, age, tick)
    acc = data["account"]
    pl, bal, eq = acc["profit"], acc["balance"], acc["equity"]
    orders = data.get("orders", [])
    market = [o for o in orders if o["type"] in (0, 1)]
    lots = sum(o["lots"] for o in market)

    # Big floating P/L
    cur = str(acc.get("currency") or "").upper()[:4]
    d.text((16, 44), "FLOATING P/L" + (f"  ·  {cur}" if cur else ""), font=font("bold", 13), fill=MUTED)
    if cur == "USC":                                  # cent account: show the dollar value too
        usd = f"= ${eq / 100:,.2f} equity"
        d.text((W - 16 - text_w(d, usd, font("bold", 13)), 44), usd, font=font("bold", 13), fill=MUTED)
    big = signed(pl)
    bf = fit_font(d, big, "bold", 64, 330)
    d.text((16, 58), big, font=bf, fill=pl_colour(pl))
    bx = 16 + text_w(d, big, bf) + 12
    if trend:
        triangle(d, bx, 82, 22, trend > 0, GREEN if trend > 0 else RED)
    pct = pl / bal * 100 if bal else 0.0
    info = f"{pct:+.2f}% of balance   ·   {len(market)} order{'s' if len(market) != 1 else ''}   ·   {lots:.2f} lots"
    d.text((16, 136), info, font=font("regular", 14), fill=MUTED)

    # Cards: balance / equity / free margin
    margin = acc.get("margin", 0.0)
    cards = [("BALANCE", money(bal)), ("EQUITY", money(eq)),
             ("FREE MARGIN" if margin <= 0 else "MARGIN USED",
              money(acc.get("free_margin", 0.0)) if margin <= 0 else f"{margin / eq * 100:.2f}%" if eq else "-")]
    cw = (W - 16 * 2 - 8 * 2) // 3
    for i, (label, value) in enumerate(cards):
        x = 16 + i * (cw + 8)
        card(d, (x, 164, x + cw, 222))
        d.text((x + 12, 172), label, font=font("bold", 11), fill=MUTED)
        d.text((x + 12, 190), value, font=fit_font(d, value, "bold", 20, cw - 24, 12), fill=TEXT)

    # 1-hour equity chart
    card(d, (16, 230, W - 16, 304))
    d.text((28, 236), "EQUITY  1H", font=font("bold", 11), fill=MUTED)
    vals = [p for p in (chart or []) if p is not None]
    if len(vals) >= 2:
        ch = vals[-1] - vals[0]
        s = signed(ch)
        d.text((W - 28 - text_w(d, s, font("bold", 13)), 234), s, font=font("bold", 13), fill=pl_colour(ch))
    equity_chart(d, (28, 254, W - 28, 296), chart or [])
    page_dots(d, index, count)
    return im


ORDER_TYPES = {0: "BUY", 1: "SELL", 2: "BUY LMT", 3: "SELL LMT", 4: "BUY STP", 5: "SELL STP"}


LEVEL_COLOURS = (GREEN, AMBER, RED)
LEVEL_NAMES = ("SAFE", "WATCH", "DANGER")


def headline_bar(d, y, ins, h=24):
    """Summary sentence on the left, risk gauge (word + 3 steps) on the right."""
    text, tone = ins["headline"]
    level = ins["risk"]["level"]
    colour = LEVEL_COLOURS[tone]
    card(d, (14, y, W - 14, y + h), radius=7, fill=tuple(c // 6 + 8 for c in colour))
    d.rectangle((14, y + 4, 17, y + h - 4), fill=colour)
    name, rc, f = LEVEL_NAMES[level], LEVEL_COLOURS[level], font("bold", 12)
    x = W - 22 - 3 * 13
    for i in range(3):
        d.rounded_rectangle((x + i * 13, y + 8, x + i * 13 + 10, y + h - 8), radius=2,
                            fill=rc if i <= level else LINE)
    nx = x - 8 - text_w(d, name, f)
    d.text((nx, y + h / 2), name, font=f, fill=rc, anchor="lm")
    kind = "thai" if any("\u0e00" <= ch <= "\u0e7f" for ch in text) else "bold"
    d.text((26, y + h / 2), text, font=fit_font(d, text, kind, 15, nx - 36, 9), fill=TEXT, anchor="lm")


def day_bars(d, box, days):
    """7 daily profits around a zero line; sign is shown by direction and label, not only colour."""
    x0, y0, x1, y1 = box
    f, small = font("bold", 10), font("regular", 10)
    top, bottom = y0 + 13, y1 - 28                   # room for value labels and weekday names
    hi, lo = max(0.0, *days), min(0.0, *days)
    span = (hi - lo) or 1.0
    zero = top + (bottom - top) * hi / span if hi > lo else bottom
    slot = (x1 - x0) / len(days)
    now = time.time()
    for i, v in enumerate(days):
        cx = x0 + slot * (i + 0.5)
        yv = zero - (bottom - top) * v / span
        if abs(yv - zero) >= 1:
            up = v > 0
            bar = (round(cx) - 10, round(min(yv, zero)), round(cx) + 10, round(max(yv, zero)))
            colour = GREEN if up else RED
            if bar[3] - bar[1] >= 10:
                d.rounded_rectangle(bar, radius=4, fill=colour, corners=(up, up, not up, not up))
            else:                                     # older Pillow cannot round very short bars
                d.rectangle(bar, fill=colour)
        label = "0" if abs(v) < 0.005 else f"{v:+,.0f}" if abs(v) < 10000 else f"{v / 1000:+,.0f}k"
        d.text((cx, yv - 2 if v >= 0 else yv + 2), label, font=f, fill=TEXT, anchor="mb" if v >= 0 else "mt")
        today = i == len(days) - 1
        name = "TODAY" if today else time.strftime("%a", time.localtime(now - 86400 * (len(days) - 1 - i)))
        d.text((cx, y1), name, font=f if today else small, fill=TEXT if today else MUTED, anchor="mb")
    d.line((x0, zero, x1, zero), fill=MUTED, width=1)


def render_stats(data, age, tick, ins):
    """Tap page: today's statistics, 7-day profit bars, week / month, risk breakdown."""
    im, d = new_page()
    status_bar(d, data, age, tick)
    today = data.get("today") or {}
    full = "days" in today                            # MonitorEA 1.20+
    decided = today.get("wins", 0) + today.get("losses", 0)
    has = full and today.get("closed", 0) > 0
    cells = [
        ("WIN RATE", f"{today['wins'] / decided * 100:.0f}%" if full and decided else "-",
         f"{today['wins']}W  {today['losses']}L" if full else "no data", TEXT),
        ("BEST", signed(today["best"]) if has else "-", "today", pl_colour(today["best"]) if has else TEXT),
        ("WORST", signed(today["worst"]) if has else "-", "today", pl_colour(today["worst"]) if has else TEXT),
        ("MAX DRAWDOWN", f"-{ins['max_dd']:.2f}%" if ins["max_dd"] >= 0.005 else "0.00%",
         f"at {ins['max_dd_at']}" if ins["max_dd_at"] else "today", TEXT),
    ]
    cw = (W - 28 - 3 * 6) // 4
    for i, (label, value, sub, colour) in enumerate(cells):
        x = 14 + i * (cw + 6)
        card(d, (x, 42, x + cw, 100), radius=8)
        d.text((x + 8, 47), label, font=fit_font(d, label, "bold", 10, cw - 14, 8), fill=MUTED)
        d.text((x + 8, 61), value, font=fit_font(d, value, "bold", 18, cw - 14, 10), fill=colour)
        d.text((x + 8, 84), sub, font=font("regular", 11), fill=MUTED)

    card(d, (14, 106, 308, 284), radius=8)
    d.text((24, 111), "PROFIT  ·  LAST 7 DAYS", font=font("bold", 10), fill=MUTED)
    if full:
        day_bars(d, (22, 126, 300, 280), today["days"])
    else:
        d.text((24, 186), "Needs MonitorEA 1.20", font=font("bold", 14), fill=MUTED)

    for i, (label, key) in enumerate((("THIS WEEK", "week"), ("THIS MONTH", "month"))):
        y = 106 + i * 47
        card(d, (314, y, W - 14, y + 42), radius=8)
        v = signed(today[key]) if full else "-"
        d.text((324, y + 4), label, font=font("bold", 10), fill=MUTED)
        d.text((324, y + 17), v, font=fit_font(d, v, "bold", 18, 134, 10),
               fill=pl_colour(today[key]) if full else MUTED)

    card(d, (314, 200, W - 14, 284), radius=8)
    d.text((324, 205), "RISK", font=font("bold", 10), fill=MUTED)
    for i, (_, label, value, lv, _) in enumerate(ins["risk"]["parts"]):
        y = 222 + i * 20
        d.text((324, y), label, font=font("regular", 11), fill=MUTED)
        d.text((378, y - 1), value, font=fit_font(d, value, "bold", 12, 46, 8), fill=TEXT)
        d.text((W - 20, y), LEVEL_NAMES[lv], font=font("bold", 9), fill=LEVEL_COLOURS[lv], anchor="ra")
    headline_bar(d, 290, ins)
    return im


BUY_COLOUR, SELL_COLOUR = BLUE, (255, 140, 66)   # identity of the side, not good / bad


def short_money(v):
    a = abs(v)
    t = f"{a:,.0f}" if a < 10000 else f"{a / 1000:,.1f}k" if a < 1e6 else f"{a / 1e6:,.1f}M"
    return ("+" if v > 0 else "-" if v < 0 else "") + t


def cumulative_chart(d, box, days):
    """Running total of daily closed profit, oldest first; zero line when it crosses zero."""
    x0, y0, x1, y1 = box
    run, total = [], 0.0
    for v in days:
        total += v
        run.append(total)
    pts = [0.0] + run
    lo, hi = min(pts), max(pts)
    span = (hi - lo) or 1.0
    xy = [(x0 + (x1 - x0) * i / (len(pts) - 1), y1 - (y1 - y0) * (v - lo) / span) for i, v in enumerate(pts)]
    zero = y1 - (y1 - y0) * (0 - lo) / span
    colour = GREEN if total >= 0 else RED
    d.polygon(xy + [(xy[-1][0], zero), (xy[0][0], zero)], fill=tuple(c // 6 for c in colour))
    if lo < 0 < hi:
        d.line((x0, zero, x1, zero), fill=LINE, width=1)
    d.line(xy, fill=colour, width=2)
    d.ellipse((xy[-1][0] - 4, xy[-1][1] - 4, xy[-1][0] + 4, xy[-1][1] + 4), fill=colour)


def week_bars(d, box, weeks, labels):
    """Weekly closed profit around a zero line, value on every bar (8 bars fit)."""
    x0, y0, x1, y1 = box
    f, small = font("bold", 10), font("regular", 9)
    top, bottom = y0 + 13, y1 - 27                     # room for labels under negative bars
    hi, lo = max(0.0, *weeks), min(0.0, *weeks)
    span = (hi - lo) or 1.0
    zero = top + (bottom - top) * hi / span if hi > lo else bottom
    slot = (x1 - x0) / len(weeks)
    for i, v in enumerate(weeks):
        cx = round(x0 + slot * (i + 0.5))
        yv = zero - (bottom - top) * v / span
        bar = (cx - 9, round(min(yv, zero)), cx + 9, round(max(yv, zero)))
        if bar[3] - bar[1] >= 10:
            up = v > 0
            d.rounded_rectangle(bar, radius=4, fill=GREEN if up else RED, corners=(up, up, not up, not up))
        elif bar[3] > bar[1]:
            d.rectangle(bar, fill=GREEN if v > 0 else RED)
        last = i == len(weeks) - 1
        d.text((cx, yv - 2 if v >= 0 else yv + 2), short_money(v) if abs(v) >= 0.5 else "0", font=f, fill=TEXT,
               anchor="mb" if v >= 0 else "mt")
        d.text((cx, y1), labels[i], font=f if last else small, fill=TEXT if last else MUTED, anchor="mb")
    d.line((x0, zero, x1, zero), fill=MUTED, width=1)


def render_hours(data, age, tick, ins, magic_note=""):
    """Tap page: closed profit of the last 30 days by local hour of day, and by market session."""
    im, d = new_page()
    status_bar(d, data, age, tick)
    st = (data.get("today") or {}).get("month_stats") or {}
    thai = has_thai()
    if not st.get("hours"):
        msg = "ต้องใช้ MonitorEA 1.42" if thai else "Needs MonitorEA 1.42"
        d.text((W // 2, 170), msg, font=text_font(msg, 20), fill=MUTED, anchor="mm")
        headline_bar(d, 290, ins)
        return im
    hours, counts = st["hours"], st["hour_n"]
    now_h = time.localtime().tm_hour
    card(d, (14, 40, W - 14, 212), radius=8)
    t = "กำไรตามชั่วโมงที่ปิด · 30 วัน" if thai else "PROFIT BY HOUR CLOSED · 30 DAYS"
    d.text((24, 45), t, font=text_font(t, 12), fill=MUTED)
    if magic_note:
        d.text((W - 24, 46), magic_note, font=text_font(magic_note, 9), fill=MUTED, anchor="ra")
    x0, x1, top, bottom = 24, W - 24, 70, 186
    hi, lo = max(0.0, *hours), min(0.0, *hours)
    span = (hi - lo) or 1.0
    zero = top + (bottom - top) * hi / span if hi > lo else bottom
    slot = (x1 - x0) / 24
    best, worst = max(range(24), key=lambda i: hours[i]), min(range(24), key=lambda i: hours[i])
    for i, v in enumerate(hours):
        cx = round(x0 + slot * (i + 0.5))
        yv = zero - (bottom - top) * v / span
        bar = (cx - 6, round(min(yv, zero)), cx + 6, round(max(yv, zero)))
        if bar[3] > bar[1]:
            d.rectangle(bar, fill=GREEN if v > 0 else RED)
        if i == now_h:                                 # the hour we are in now
            d.rectangle((cx - 8, top - 4, cx + 8, bottom + 2), outline=TEXT)
        if i in (best, worst) and abs(v) >= 0.005:
            d.text((cx, yv - 2 if v >= 0 else yv + 2), short_money(v), font=font("bold", 9), fill=TEXT,
                   anchor="mb" if v >= 0 else "mt")
        if i % 3 == 0:
            d.text((cx, 205), f"{i:02d}", font=font("regular", 9), fill=TEXT if i == now_h else MUTED, anchor="mb")
    d.line((x0, zero, x1, zero), fill=MUTED, width=1)

    # by session: the same hours grouped (local time; London and New York overlap)
    off = time.localtime().tm_gmtoff // 3600
    cw = (W - 28 - 2 * 6) // 3
    for i, (name, start, end, c) in enumerate(SESSIONS):
        local = [(h + off) % 24 for h in range(start, end)]
        total, n = sum(hours[h] for h in local), sum(counts[h] for h in local)
        x = 14 + i * (cw + 6)
        card(d, (x, 218, x + cw, 284), radius=8)
        d.rectangle((x + 10, 226, x + 16, 232), fill=c)
        d.text((x + 22, 229), f"{name} {local[0]:02d}-{(local[-1] + 1) % 24:02d}", font=font("bold", 10), fill=MUTED, anchor="lm")
        v = signed(total)
        d.text((x + 10, 246), v, font=fit_font(d, v, "bold", 17, cw - 20, 10), fill=pl_colour(total))
        sub = (f"{n} ไม้" if thai else f"{n} orders") + (f" · {total / n:+.2f}/" + ("ไม้" if thai else "order") if n else "")
        d.text((x + 10, 268), sub, font=text_font(sub, 10), fill=MUTED)
    headline_bar(d, 290, ins)
    return im


def render_month(data, age, tick, ins, magic_note=""):
    """Tap page: 30-day running profit, last 8 weeks, BUY / SELL split and this month's numbers."""
    im, d = new_page()
    status_bar(d, data, age, tick)
    st = (data.get("today") or {}).get("month_stats")
    thai = has_thai()
    T = (lambda th, en: th if thai else en)
    if not st:
        msg = "ต้องใช้ MonitorEA 1.40" if thai else "Needs MonitorEA 1.40"
        d.text((W // 2, 170), msg, font=text_font(msg, 20), fill=MUTED, anchor="mm")
        headline_bar(d, 290, ins)
        return im

    # 30-day running total
    card(d, (14, 40, 300, 150), radius=8)
    t = T("กำไรสะสม 30 วัน", "PROFIT · 30 DAYS")
    d.text((24, 45), t, font=text_font(t, 12), fill=MUTED)
    total = sum(st["days30"])
    v = signed(total)
    d.text((290, 44), v, font=font("bold", 16), fill=pl_colour(total), anchor="ra")
    cumulative_chart(d, (24, 68, 290, 128), st["days30"])
    a, b = T("30 วันก่อน", "30 days ago"), T("วันนี้", "today")
    d.text((24, 145), a, font=text_font(a, 10), fill=MUTED, anchor="lb")
    d.text((290, 145), b, font=text_font(b, 10), fill=MUTED, anchor="rb")

    # BUY / SELL this month
    card(d, (306, 40, W - 14, 150), radius=8)
    t = T("เดือนนี้ แยกฝั่ง", "THIS MONTH BY SIDE")
    d.text((316, 45), t, font=text_font(t, 12), fill=MUTED)
    sides = (("BUY", st["buy"], BUY_COLOUR), ("SELL", st["sell"], SELL_COLOUR))
    gross = sum(abs(s[1]) for s in sides) or 1.0
    for i, (name, val, c) in enumerate(sides):
        y = 70 + i * 38
        d.rectangle((316, y + 3, 324, y + 11), fill=c)
        d.text((330, y + 7), name, font=font("bold", 12), fill=TEXT, anchor="lm")
        vt = signed(val)
        d.text((W - 24, y + 7), vt, font=fit_font(d, vt, "bold", 13, 80, 9), fill=TEXT, anchor="rm")
        d.rounded_rectangle((316, y + 18, W - 24, y + 26), radius=4, fill=LINE)
        frac = abs(val) / gross
        if frac > 0:
            d.rounded_rectangle((316, y + 18, 316 + max(8, (W - 24 - 316) * frac), y + 26), radius=4, fill=c)

    # last 8 weeks
    card(d, (14, 156, 300, 284), radius=8)
    t = T("กำไรรายสัปดาห์", "PROFIT BY WEEK")
    d.text((24, 161), t, font=text_font(t, 12), fill=MUTED)
    avg = sum(st["weeks"]) / len(st["weeks"])
    at = T("เฉลี่ย ", "avg ") + signed(avg)
    d.text((290, 161), at, font=text_font(at, 12), fill=pl_colour(avg), anchor="ra")
    week_bars(d, (22, 176, 292, 280), st["weeks"], st["week_labels"])

    # this month's numbers
    card(d, (306, 156, W - 14, 284), radius=8)
    t = T("สถิติเดือนนี้", "THIS MONTH")
    d.text((316, 161), t, font=text_font(t, 12), fill=MUTED)
    if magic_note:                                     # which orders are counted
        d.text((W - 24, 162), magic_note, font=text_font(magic_note, 9), fill=MUTED, anchor="ra")
    n = st["closed"]
    rows = ((T("ปิดแล้ว", "Closed"), f"{n:,}", TEXT),
            (T("เฉลี่ย/ไม้", "Avg/order"), signed(st["month"] / n) if n else "-", pl_colour(st["month"] / n) if n else TEXT),
            (T("ชนะ", "Won"), f"{st['wins'] / n * 100:.0f}%" if n else "-", TEXT),
            (T("รวม", "Total"), signed(st["month"]), pl_colour(st["month"])),
            (T("ติดลบสูงสุด", "Max loss"), (f"-{ins.get('max_dd_month', 0):.2f}%" if ins.get("max_dd_month", 0) >= 0.005 else "0.00%"), TEXT))
    for i, (label, value, c) in enumerate(rows):
        y = 186 + i * 19
        d.text((316, y), label, font=text_font(label, 12), fill=MUTED, anchor="lm")
        d.text((W - 24, y), value, font=fit_font(d, value, "bold", 13, 84, 9), fill=c, anchor="rm")
    headline_bar(d, 290, ins)
    return im


def dashed_hline(d, x0, x1, y, colour, dash=6, gap=4):
    x = x0
    while x < x1:
        d.line((x, y, min(x + dash, x1), y), fill=colour, width=1)
        x += dash + gap


def price_tag(d, y, text, colour, x1, ink=BG):
    """Label on the right edge of the chart, like the price scale in MT4."""
    f = font("bold", 11)
    w = text_w(d, text, f) + 10
    d.rounded_rectangle((x1 - w, y - 8, x1, y + 8), radius=3, fill=colour)
    d.text((x1 - w / 2, y), text, font=f, fill=ink, anchor="mm")


def ema(values, n=19):
    k, out, e = 2 / (n + 1), [], None
    for v in values:
        e = v if e is None else e + k * (v - e)
        out.append(e)
    return out


def chart_levels(ch, orders, fmt):
    """Right-edge tags (price, text, colour) and the order summary for the full chart."""
    tags, info = [], None
    k = ch.get("tick_value", 0) / ch["tick_size"] if ch.get("tick_size") else 0.0
    for side, name, c in ((1, "S", SELL_COLOUR), (0, "B", BUY_COLOUR)):
        own = [o for o in orders if o["type"] == side and o.get("open_price")]
        lots = sum(o["lots"] for o in own)
        if not own or not lots:
            continue
        avg = sum(o["open_price"] * o["lots"] for o in own) / lots
        tags.append((avg, f"AVG {name} {fmt(avg)}", c))
        pl = sum(o["profit"] for o in own)
        now = ch["ask"] if side == 1 else ch["bid"]
        if k:                                          # break-even with swap and commission
            be = now + pl / (lots * k) if side == 1 else now - pl / (lots * k)
            tags.append((be, f"BE {fmt(be)}", AMBER))
        tps = {o["tp"] for o in own if o.get("tp")}
        tp = tps.pop() if len(tps) == 1 else None
        if tp:
            tags.append((tp, f"TP {fmt(tp)}", GREEN))
        if info is None:
            text = f"{'SELL' if side else 'BUY'} {len(own)}  {signed(pl)}"
            if tp and k:
                text += f"  ·  to TP {signed((now - tp) * lots * k if side else (tp - now) * lots * k)}"
            info = (text, pl)
    day = ch.get("day")
    if day and day[0] > 0:
        h, l, c = day
        pp = (h + l + c) / 3
        tags += [(h, f"H-1 {fmt(h)}", MUTED), (l, f"L-1 {fmt(l)}", MUTED)]
        return tags, info, {"PP": pp, "R1": 2 * pp - l, "S1": 2 * pp - h}
    return tags, info, {}


def risk_levels(ch, acc, orders, now):
    """Prices where floating loss reaches the danger / double-danger level, and stop-out.

    Straight lines from the open orders of this symbol only: more orders move them closer."""
    k = ch.get("tick_value", 0) / ch["tick_size"] if ch.get("tick_size") else 0.0
    exposure = sum((1 if o["type"] == 0 else -1) * o["lots"] * k for o in orders)   # money per 1.0 of price
    if not exposure or acc["balance"] <= 0:
        return []
    out = []
    for pct in (config.RISK_DD_DANGER, config.RISK_DD_DANGER * 2):
        if pct > 0:
            p = now + (-pct / 100 * acc["balance"] - acc["profit"]) / exposure
            if (p - now) * exposure < 0:
                out.append((p, f"-{pct:g}%"))
    so, margin = ch.get("stop_out"), acc.get("margin", 0.0)
    if so and margin > 0:
        target = so * margin / 100 if ch.get("so_mode", 0) == 0 else so
        p = now + (target - acc["equity"]) / exposure
        if (p - now) * exposure < 0 and abs(p - now) < now:     # a stop-out further than 100 % away is noise
            out.append((p, "SO"))
    return out


SESSIONS = (("Asia", 0, 9, BLUE), ("LDN", 7, 16, AMBER), ("NY", 12, 21, GREEN))   # GMT hours


def mt4_colour(c, fallback=MUTED):
    """MT4 colours are 0x00BBGGRR; -1 is 'none'."""
    if c is None or c < 0:
        return fallback
    return (c & 0xFF, (c >> 8) & 0xFF, (c >> 16) & 0xFF)


ARROWS_UP, ARROWS_DOWN = {233, 225, 241, 217, 221, 236}, {234, 226, 242, 218, 222, 238}


def draw_objects(im, box, bars, objects, X, Y, slot, step):
    """Mirror another EA's chart objects inside the plot box. Returns (draw_back, draw_front)."""
    import bisect
    x0, y0, x1, y1 = box
    times = [b[0] for b in bars]

    def tx(t):                                   # time -> x, also between and past candles
        if not times:
            return None
        i = bisect.bisect_right(times, t) - 1
        if i < 0:
            return x0 + (t - times[0]) / step * slot + slot / 2
        return X(i) + (t - times[i]) / step * slot

    layer_b = Image.new("RGBA", im.size, (0, 0, 0, 0))
    layer_f = Image.new("RGBA", im.size, (0, 0, 0, 0))
    db, df = ImageDraw.Draw(layer_b), ImageDraw.Draw(layer_f)
    f9 = font("regular", 9)
    near = lambda x, y: (x is None or x0 - 400 <= x <= x1 + 400) and y0 - 400 <= y <= y1 + 400
    for o in objects:
        k = o[0]
        if k in ("h", "x", "a") and not near(tx(o[1]) if k != "h" else None, Y(o[1] if k == "h" else o[2])):
            continue                                # far outside the plot: nothing to see, and unsafe to draw
        if k in ("t", "r") and not (near(tx(o[1]), Y(o[2])) or near(tx(o[3]), Y(o[4]))):
            continue
        if k == "r":
            xa, xb = sorted((tx(o[1]), tx(o[3])))
            ya, yb = sorted((Y(o[2]), Y(o[4])))
            db.rectangle((xa, ya, xb, yb), fill=mt4_colour(o[5]) + (60,))
        elif k == "v":
            x = tx(o[1])
            db.line((x, y0, x, y1), fill=mt4_colour(o[2]) + (140,))
        elif k == "h":
            y, c = Y(o[1]), mt4_colour(o[2])
            if o[3]:
                dashed_hline(db, x0, x1, y, c + (200,), 4, 4)
            else:
                db.line((x0, y, x1, y), fill=c + (200,))
            label = o[4] or f"{o[1]:,.2f}"              # unlabelled levels: show their price
            df.text((x0 + 60, y - 1), label, font=text_font(label, 9), fill=c + (255,), anchor="lb")
        elif k == "t":
            xa, ya, xb, yb = tx(o[1]), Y(o[2]), tx(o[3]), Y(o[4])
            if o[7] and xb != xa:                       # ray to the right edge
                yb = ya + (yb - ya) * (x1 - xa) / (xb - xa)
                xb = x1
            c = mt4_colour(o[5]) + (170,)
            if o[6]:
                n = max(1, int(abs(xb - xa) // 6))
                for j in range(0, n, 2):
                    db.line((xa + (xb - xa) * j / n, ya + (yb - ya) * j / n,
                             xa + (xb - xa) * (j + 1) / n, ya + (yb - ya) * (j + 1) / n), fill=c)
            else:
                db.line((xa, ya, xb, yb), fill=c)
        elif k == "x":
            df.text((tx(o[1]), Y(o[2])), o[3], font=text_font(o[3], 9), fill=mt4_colour(o[4], TEXT) + (255,), anchor="lm")
        elif k == "a":
            x, y, c = tx(o[1]), Y(o[2]), mt4_colour(o[4], TEXT) + (255,)
            if o[3] in ARROWS_UP:
                df.polygon([(x - 3, y + 4), (x + 3, y + 4), (x, y - 2)], fill=c)
            elif o[3] in ARROWS_DOWN:
                df.polygon([(x - 3, y - 4), (x + 3, y - 4), (x, y + 2)], fill=c)
            else:
                df.ellipse((x - 2, y - 2, x + 2, y + 2), fill=c)

    def paste(layer):
        def go():                                   # only inside the plot, nothing spills over
            region = layer.crop((x0 + 1, y0 + 1, x1, y1))
            im.paste(region, (x0 + 1, y0 + 1), region)
        return go
    return paste(layer_b), paste(layer_f)


def news_items(ch, thai):
    """Upcoming items the EA writes beyond the last candle (news): [(text, minutes left, colour)].

    The EA places a news text near, not at, its time, so the clock time written in the text
    (local time) wins, on the day closest to where the text sits."""
    last = ch["bars"][-1][0] if ch.get("bars") else 0
    now, tz = ch.get("server_time") or last, ch.get("tz", 0)
    out = []
    for o in ch.get("objects") or []:
        if o[0] != "x" or not last or o[1] <= last + 60 or not o[3].strip():
            continue
        text, at = o[3].strip(), o[1] + tz
        m = re.search(r"(\d{1,2}):(\d{2})\s*$", text)
        if m:
            day = at - at % 86400
            want = day + int(m.group(1)) * 3600 + int(m.group(2)) * 60
            at = min((want - 86400, want, want + 86400), key=lambda c: abs(c - at))
        out.append((text, max(0, int(at - (now + tz)) // 60), o[4], o[1], o[2]))
    out.sort(key=lambda x: (x[1], x[3], x[4]))
    return [(t, m, c) for t, m, c, _, _ in out]


def minutes_text(mins, thai):
    return f"อีก {mins // 60} ชม. {mins % 60} นาที" if thai else f"in {mins // 60} h {mins % 60} min"


def grid_next(ch, orders):
    """Where the EA's next order would open: the first of its evenly spaced level lines past the
    furthest open order (exact), else the average spacing of the open orders added once (~)."""
    for side in (1, 0):                              # SELL baskets add above, BUY baskets below
        prices = sorted(o["open_price"] for o in orders if o["type"] == side and o.get("open_price"))
        if not prices:
            continue
        steps = [b - a for a, b in zip(prices, prices[1:])]
        step = sum(steps) / len(steps) if steps else 0.0
        last = prices[-1] if side == 1 else prices[0]
        sign = 1 if side == 1 else -1
        lines = sorted((o[1] for o in ch.get("objects") or [] if o[0] == "h" and not o[4] and (o[1] - last) * sign > 0),
                       key=lambda p: abs(p - last))
        for p in lines:
            gap = abs(p - last)
            others = [q for q in lines if q != p and abs(abs(q - p) - gap) <= max(gap * .05, 1e-9)]
            if others and (not step or abs(gap - step) <= step * .25):   # part of an even ladder
                return p, True, side
        if step:
            return last + sign * step, False, side
    return None


def render_panel(data, age, tick, ins):
    """Tap page: text the trading EA writes on its chart that the price chart cannot place:
    labels (status, buttons) and texts beyond the last candle, such as upcoming news."""
    im, d = new_page()
    status_bar(d, data, age, tick)
    ch = data.get("chart") or {}
    labels = [l for l in ch.get("labels") or [] if len(l[3].strip()) > 2]          # drop icons such as "+"
    last = ch["bars"][-1][0] if ch.get("bars") else 0
    thai = has_thai()
    labels += [[0, 10_000 + i * 20, 0, f"{t}   ·   {minutes_text(m, thai)}", c] for i, (t, m, c) in enumerate(news_items(ch, thai))]
    card(d, (14, 40, W - 14, 284), radius=8)
    t = "ข่าวและข้อความจาก EA" if thai else "NEWS AND TEXT FROM THE EA"
    d.text((24, 45), t, font=text_font(t, 12), fill=MUTED)
    if not labels:
        msg = "ไม่มีข้อความ (ต้องใช้ MonitorEA 1.43)" if thai else "Nothing to show (needs MonitorEA 1.43)"
        d.text((W // 2, 160), msg, font=text_font(msg, 15), fill=MUTED, anchor="mm")
        headline_bar(d, 290, ins)
        return im
    rows = []
    for x, y, corner, text, colour in sorted(labels, key=lambda l: (l[2], l[1], l[0])):
        if rows and rows[-1][0] == corner and abs(rows[-1][1] - y) <= 6:
            rows[-1][2].append((text, colour))
        else:
            rows.append([corner, y, [(text, colour)]])
    y = 66
    for _, _, parts in rows:
        if y > 272:
            break
        x = 24
        for text, colour in parts:
            c = mt4_colour(colour, TEXT)
            if sum(c) < 120:                         # dark text meant for a light panel
                c = TEXT
            room = W - 38 - x
            if room <= 20:
                break
            kind = "thai" if any("฀" <= ch <= "๿" for ch in text) else "bold"
            f = fit_font(d, text, kind, 13, room, 8)
            d.text((x, y), text, font=f, fill=c, anchor="lm")
            x += min(text_w(d, text, f), room) + 10
        y += 17
    headline_bar(d, 290, ins)
    return im


def render_price(data, age, tick, ins):
    """Full-screen chart of the traded symbol, close to the MT4 chart: candles, EMA19, every open
    order, average / break-even / take profit, yesterday's high-low, pivots and closed-trade marks."""
    im, d = new_page()
    status_bar(d, data, age, tick)
    ch = data.get("chart")
    thai = has_thai()
    if not ch or len(ch.get("bars", [])) < 2:
        msg = "ต้องใช้ MonitorEA 1.40" if thai else "Needs MonitorEA 1.40"
        d.text((W // 2, 170), msg, font=text_font(msg, 20), fill=MUTED, anchor="mm")
        return im
    sym, digits, bid, ask = ch["symbol"], int(ch.get("digits", 2)), ch["bid"], ch["ask"]
    fmt = lambda v: f"{v:,.{digits}f}"
    allbars = ch["bars"]
    line = ema([b[4] for b in allbars])
    fast = ema([b[4] for b in allbars], 4)
    show = min(len(allbars), 120 if len(allbars) > 120 else len(allbars) - min(19, len(allbars) // 3))
    bars, line, fast = allbars[-show:], line[-show:], fast[-show:]
    orders = [o for o in data.get("orders", []) if o["symbol"] == sym and o["type"] in (0, 1)]
    tags, info, pivots = chart_levels(ch, orders, fmt)
    risks = risk_levels(ch, data["account"], orders, (bid + ask) / 2)
    if ch.get("range"):
        hi0, lo0 = ch["range"]
        tags += [(hi0, ("สูงวันนี้ " if thai else "Hi ") + fmt(hi0), (120, 200, 255)),
                 (lo0, ("ต่ำวันนี้ " if thai else "Lo ") + fmt(lo0), (120, 200, 255))]
    nxt = grid_next(ch, orders)
    if nxt:
        tags.append((nxt[0], ("ไม้ถัดไป " if thai else "Next ") + ("" if nxt[1] else "~") + fmt(nxt[0]), (200, 150, 255)))
    acc = data["account"]
    if info:                                          # equity and the distance to the next order, in the summary
        text, pl = info
        text += f"  ·  Eq {acc['equity']:,.0f}"
        if nxt:                                       # how far the price must still go for the next order
            away = (nxt[0] - ask) if nxt[2] == 1 else (bid - nxt[0])
            text += ("  ·  ไม้ถัดไป " if thai else "  ·  next ") + f"{away:+,.{min(digits, 2)}f}"
        info = (text, pl)
    else:
        info = (f"Equity {acc['equity']:,.2f}", 0.0)

    # header
    d.text((10, 45), sym, font=font("bold", 14), fill=TEXT, anchor="lm")
    x = 10 + text_w(d, sym, font("bold", 14)) + 6
    d.text((x, 46), ch.get("tf", ""), font=font("bold", 10), fill=MUTED, anchor="lm")
    x += text_w(d, ch.get("tf", ""), font("bold", 10)) + 10
    if ch.get("atr") and ch.get("range"):                # how far the day has already moved
        moved = ch["range"][0] - ch["range"][1]
        pct = moved / ch["atr"] * 100
        atr_text = f"ATR {ch['atr']:,.{min(digits, 2)}f} · {'วันนี้' if thai else 'today'} {moved:,.{min(digits, 2)}f} ({pct:.0f}%)"
        atr_colour = AMBER if pct >= 100 else MUTED
    else:
        atr_text = ""
    gap = ask - bid
    spread = f"{gap:.2f}" if digits <= 3 else f"{gap / (10 ** -digits * 10):.1f}p"
    step = bars[-1][0] - bars[-2][0] if len(bars) > 1 else 60
    left = ""
    if ch.get("server_time") and step > 0:
        rest = int(bars[-1][0] + step - ch["server_time"])
        if 0 <= rest <= step:
            left = ("แท่งปิดใน " if thai else "bar ") + f"{rest // 60}:{rest % 60:02d}"
    usual = ch.get("spread_usual")                   # median of recent spreads, kept by the Pi
    wide = bool(usual) and gap > usual * 2 and gap - usual > 10 ** -digits * 5
    if wide:
        spread += (f" กว้าง ×{gap / usual:.0f}" if thai else f" wide ×{gap / usual:.0f}")
    head = f"spread {spread}" + (f"   ·   {left}" if left else "")
    d.text((W - 10, 45), head, font=text_font(head, 11), fill=RED if wide else MUTED, anchor="rm")
    if atr_text:                                     # fits between the symbol and the right-hand text
        room = W - 10 - text_w(d, head, text_font(head, 11)) - 12 - x
        if room > 40:
            kind = "thai" if re.search("[฀-๿]", atr_text) else "bold"
            d.text((x, 46), atr_text, font=fit_font(d, atr_text, kind, 11, room, 7), fill=atr_colour, anchor="lm")

    # plot area and price scale
    x0, y0, x1, y1 = 6, 56, W - 96, H - 14
    levels = [b[2] for b in bars] + [b[3] for b in bars] + [bid, ask] + [o["open_price"] for o in orders if o.get("open_price")]
    lo, hi = min(levels), max(levels)
    # zoom like MT4: candles and the orders' own levels; far levels (yesterday, pivots, risk) stay off
    near = [v for v, label, _ in tags if label.startswith(("AVG", "BE", "TP"))]
    span0 = hi - lo or 10 ** -digits * 50
    for v in near:                                   # include levels that are close, not far ones
        if lo - span0 * .6 <= v <= hi + span0 * .6:
            lo, hi = min(lo, v), max(hi, v)
    pad = (hi - lo) * 0.05 or 10 ** -digits * 10
    lo, hi = lo - pad, hi + pad
    Y = lambda v: y1 - (y1 - y0) * (v - lo) / (hi - lo)
    d.rectangle((x0, y0, x1, y1), outline=LINE)
    for k in range(1, 6):
        v = lo + (hi - lo) * k / 6
        d.line((x0, Y(v), x1, Y(v)), fill=(24, 31, 40))
    for name, v in pivots.items():                   # pivots: thin dashed, labelled on the left
        if lo < v < hi:
            dashed_hline(d, x0, x1, Y(v), (70, 82, 120), 4, 5)
            d.text((x0 + 3, Y(v) - 1), f"{name} {fmt(v)}", font=font("regular", 9), fill=(110, 125, 170), anchor="lb")

    slot = (x1 - x0) / len(bars)
    body = max(1, int(slot * 0.7))
    X = lambda i: x0 + slot * (i + 0.5)
    objects = ch.get("objects") or []
    back, front = draw_objects(im, (x0, y0, x1, y1), bars, objects, X, Y, slot, step)
    back()
    for i, (_, o, h, l, c) in enumerate(bars):
        cx, colour = int(X(i)), GREEN if c >= o else RED
        d.line((cx, Y(h), cx, Y(l)), fill=colour)
        top, bot = sorted((Y(o), Y(c)))
        d.rectangle((cx - body // 2, top, cx - body // 2 + body - 1, max(bot, top + 1)), fill=colour)
    own_emas = sum(1 for o in objects if o[0] == "t") < 60      # the EA draws its own averages as segments
    if own_emas:
        d.line([(X(i), Y(v)) for i, v in enumerate(fast)], fill=(190, 120, 255), width=1)
        d.line([(X(i), Y(v)) for i, v in enumerate(line)], fill=(235, 150, 60), width=1)
    front()
    for row, (_, start, end, c) in enumerate(SESSIONS):   # one thin row per market session
        y = y1 - 3 - row * 3
        for i, b in enumerate(bars):
            h = (b[0] - ch.get("gmt_offset", 0)) // 3600 % 24
            if start <= h < end:
                d.line((X(i) - slot / 2, y, X(i) + slot / 2, y), fill=tuple(v // 2 for v in c), width=2)
    f9 = font("regular", 9)                            # legend, bottom right (pivot labels sit on the left)
    parts = ([("EMA4", (190, 120, 255), None), ("EMA19", (235, 150, 60), None)] if own_emas else []) + [(name, MUTED, tuple(v // 2 for v in c)) for name, _, _, c in SESSIONS]
    lx = x1 - 4 - sum(text_w(d, t, f9) + (9 if box else 0) + 8 for t, _, box in parts)
    for t, ink, box in parts:
        if box:
            d.rectangle((lx, y1 - 18, lx + 6, y1 - 14), fill=box)
            lx += 9
        d.text((lx, y1 - 11), t, font=f9, fill=ink, anchor="lb")
        lx += text_w(d, t, f9) + 8

    # open orders: one line each, numbered from the oldest
    for n, o in enumerate(sorted(orders, key=lambda o: (o.get("open_time") or 0, o["ticket"])), 1):
        c = SELL_COLOUR if o["type"] == 1 else BUY_COLOUR
        y = Y(o["open_price"])
        dashed_hline(d, x0, x1, y, tuple(int(a * .6) for a in c), 3, 3)
        lab = f"#{n} {'SELL' if o['type'] else 'BUY'} {o['lots']:.2f}  {signed(o['profit'])}"
        f = font("bold", 9)
        w = text_w(d, lab, f) + 6
        d.rounded_rectangle((x1 - w - 2, y - 6, x1 - 2, y + 6), radius=2, fill=tuple(a // 4 for a in c))
        d.text((x1 - 5, y), lab, font=f, fill=TEXT, anchor="rm")

    # closed orders: a dot where they closed, profit of each minute's group
    t0, t1 = bars[0][0], bars[-1][0] + step
    groups = {}
    has_texts = any(o[0] == "x" for o in objects)      # the EA writes its own "closed" notes
    for t, price, typ, lots, net in ([] if has_texts else ch.get("closed", [])):
        if t0 <= t <= t1:
            g = groups.setdefault(t // 60, [t, price, 0.0, 0])
            g[2] += net
            g[3] += 1
    for t, price, net, count in groups.values():
        i = (t - t0) / step
        cx, cy = x0 + slot * (i + 0.5), Y(price)
        colour = GREEN if net >= 0 else RED
        d.ellipse((cx - 3, cy - 3, cx + 3, cy + 3), fill=colour, outline=BG)
        txt = f"{signed(net)}" + (f" ({count})" if count > 1 else "")
        d.text((cx + 5, cy + 1), txt, font=font("bold", 9), fill=colour, anchor="lm")

    for v, label in risks:
        if lo < v < hi:
            dashed_hline(d, x0, x1, Y(v), RED, 2, 3)
            d.text((x0 + 3, Y(v) - 1), f"{label} {fmt(v)}", font=font("bold", 9), fill=RED, anchor="lb")

    # right edge: tags pushed apart so none overlap, live price always on top
    for v, label, c in tags:
        if lo < v < hi:
            dashed_hline(d, x0, x1, Y(v), c, 6, 4)
    items = sorted([(Y(v), label, c) for v, label, c in tags if lo < v < hi] + [(Y(bid), fmt(bid), TEXT)])
    placed = []
    for y, label, c in items:
        y = max(y0 + 7, min(y1 - 7, y))
        if placed and y - placed[-1][0] < 14:
            y = placed[-1][0] + 14
        placed.append([y, label, c])
    over = placed[-1][0] - (y1 - 7) if placed else 0
    if over > 0:                                     # ran off the bottom: shift the stack up
        for p in placed:
            p[0] -= over
    for y, label, c in placed:
        f = font("bold", 9)
        live = label == fmt(bid)
        d.rounded_rectangle((x1 + 2, y - 7, W - 2, y + 7), radius=3, fill=TEXT if live else tuple(a // 3 for a in c),
                            outline=None if live else c)
        d.text((x1 + 6, y), label, font=f if live else fit_font(d, label, "thai" if re.search("[\u0e00-\u0e7f]", label) else "bold", 9, W - x1 - 10, 7),
               fill=BG if live else TEXT, anchor="lm")
    d.line((x1 - 6, Y(bid), x1, Y(bid)), fill=TEXT, width=2)

    if info:                                         # order summary, like the EA's box near the price
        text, pl = info
        f, f2 = text_font(text, 11), font("bold", 10)
        ladder = "   ".join(f"{label} @ {fmt(v)}" for v, label in risks)
        w = max(text_w(d, text, f), text_w(d, ladder, f2) if ladder else 0) + 14
        h = 34 if ladder else 18
        d.rounded_rectangle((x0 + 4, y0 + 4, x0 + 4 + w, y0 + 4 + h), radius=4, fill=(60, 18, 22) if pl < 0 else (14, 52, 32),
                            outline=pl_colour(pl) if pl else LINE)
        d.text((x0 + 11, y0 + 13), text, font=f, fill=TEXT, anchor="lm")
        if ladder:                                   # where the price would hurt: danger, double danger, stop-out
            d.text((x0 + 11, y0 + 29), ladder, font=f2, fill=(255, 150, 150), anchor="lm")
    news = news_items(ch, thai)
    if news:                                         # the next news, like the EA's bottom box
        text, mins, _ = news[0]
        line = ("ข่าว " if thai else "News ") + f"{text} · {minutes_text(mins, thai)}"
        f = text_font(line, 11)
        w = min(text_w(d, line, f) + 14, x1 - x0 - 150)
        c = RED if mins <= 15 else AMBER if mins <= 60 else TEXT
        d.rounded_rectangle((x0 + 4, y1 - 40, x0 + 4 + w, y1 - 22), radius=4, fill=(28, 34, 46), outline=c if mins <= 60 else LINE)
        d.text((x0 + 11, y1 - 31), line, font=fit_font(d, line, "thai" if re.search("[\u0e00-\u0e7f]", line) else "bold", 11, w - 12, 8),
               fill=c, anchor="lm")
    for i in (0, len(bars) // 3, 2 * len(bars) // 3, len(bars) - 1):
        t = time.strftime("%H:%M", time.gmtime(bars[i][0] + ch.get("tz", 0)))
        d.text((X(i), H - 2), t, font=font("regular", 9), fill=MUTED, anchor="mb")
    return im


def render_all(data, age, tick, trend=0, chart=None, sysinfo=None, ins=None):
    """Everything on one 480x320 page: account, margin, orders, chart, CapyTrend, Pi status."""
    im, d = new_page()
    status_bar(d, data, age, tick)
    acc = data["account"]
    cur = str(acc.get("currency") or "").upper()[:4]
    pl, bal, eq = acc["profit"], acc["balance"], acc["equity"]
    margin, free = acc.get("margin", 0.0), acc.get("free_margin", 0.0)
    orders = data.get("orders", [])
    market = [o for o in orders if o["type"] in (0, 1)]
    sysinfo = sysinfo or {}

    # Row 1: big P/L (left) + balance / equity (right)
    d.text((14, 38), "FLOATING P/L" + (f" · {cur}" if cur else ""), font=font("bold", 11), fill=MUTED)
    big = signed(pl)
    bf = fit_font(d, big, "bold", 40, 230, 20)
    d.text((14, 50), big, font=bf, fill=pl_colour(pl))
    if trend:
        triangle(d, 14 + text_w(d, big, bf) + 8, 62, 14, trend > 0, GREEN if trend > 0 else RED)
    pct = pl / bal * 100 if bal else 0.0
    sub = f"{pct:+.2f}%" + (f"  ·  = ${eq / 100:,.2f}" if cur == "USC" else "")
    d.text((14, 96), sub, font=font("regular", 12), fill=MUTED)
    for i, (label, value) in enumerate((("BALANCE", money(bal)), ("EQUITY", money(eq)))):
        y = 38 + i * 36
        d.text((262, y), label, font=font("bold", 11), fill=MUTED)
        d.text((262, y + 12), value, font=fit_font(d, value, "bold", 18, 98, 10), fill=TEXT)

    # Profit of orders closed today (MonitorEA 1.10+; "-" = not reported)
    today = data.get("today")
    card(d, (368, 40, W - 14, 108), radius=8)
    d.text((376, 45), "TODAY", font=font("bold", 11), fill=MUTED)
    tv = signed(today["profit"]) if today else "-"
    d.text((376, 61), tv, font=fit_font(d, tv, "bold", 20, 82, 10),
           fill=pl_colour(today["profit"]) if today else MUTED)
    ts = f"{today['closed']} closed" if today else "no data"
    if today and cur == "USC":
        usd = today["profit"] / 100
        ts = f"{'-' if usd < 0 else '+'}${abs(usd):,.2f} · {today['closed']}"
    d.text((376, 89), ts, font=fit_font(d, ts, "regular", 11, 82, 8), fill=MUTED)

    # Row 2: margin / leverage chips
    lev = acc.get("leverage")
    lev_txt = "1:" + (f"{lev:,}" if isinstance(lev, int) and lev < 100000 else "∞") if lev else "-"
    cells = [("FREE MARGIN", money(free)), ("MARGIN", money(margin)),
             ("MARGIN LVL", f"{acc.get('margin_level', 0):,.0f}%" if margin > 0 else "-"), ("LEVERAGE", lev_txt)]
    cw = (W - 28 - 3 * 6) // 4
    for i, (label, value) in enumerate(cells):
        x = 14 + i * (cw + 6)
        card(d, (x, 116, x + cw, 152), radius=8)
        d.text((x + 8, 120), label, font=font("bold", 10), fill=MUTED)
        d.text((x + 8, 133), value, font=fit_font(d, value, "bold", 14, cw - 14, 10), fill=TEXT)

    # Row 3: orders (up to 3) + total
    card(d, (14, 158, W - 14, 236), radius=8)
    lots = sum(o["lots"] for o in market)
    more = f"  ·  +{len(orders) - 3} more" if len(orders) > 3 else ""
    d.text((24, 162), f"ORDERS {len(market)}  ·  {lots:.2f} lots{more}", font=font("bold", 11), fill=MUTED)
    total = sum(o["profit"] for o in orders)
    t = signed(total)
    d.text((W - 24 - text_w(d, t, font("bold", 12)), 161), t, font=font("bold", 12), fill=pl_colour(total))
    if not orders:
        d.text((24, 190), "No open orders", font=font("bold", 16), fill=MUTED)
    for i, o in enumerate(orders[:3]):
        y = 180 + i * 18
        typ = ORDER_TYPES.get(o["type"], "?")
        buy = o["type"] in (0, 2, 4)
        d.text((24, y), str(o["symbol"])[:10], font=font("bold", 13), fill=TEXT)
        d.text((128, y), typ, font=font("bold", 12), fill=GREEN if buy else RED)
        d.text((206, y), f"{o['lots']:.2f}", font=font("regular", 13), fill=TEXT)
        sltp = []
        if o.get("sl"):
            sltp.append(f"SL {o['sl']:.10g}")
        if o.get("tp"):
            sltp.append(f"TP {o['tp']:.10g}")
        if sltp:
            d.text((252, y + 1), "  ".join(sltp), font=font("regular", 11), fill=MUTED)
        p = signed(o["profit"])
        d.text((W - 24 - text_w(d, p, font("bold", 13)), y), p, font=font("bold", 13), fill=pl_colour(o["profit"]))

    # Row 4: equity 1H chart
    if ins:
        headline_bar(d, 240, ins)
    top = 268 if ins else 242
    card(d, (14, top, W - 14, 298), radius=8)
    d.text((24, top + 3), "EQUITY 1H", font=font("bold", 10), fill=MUTED)
    vals = [p for p in (chart or []) if p is not None]
    if len(vals) >= 2:
        ch = vals[-1] - vals[0]
        s = signed(ch)
        if ins:                                       # small card: text left, chart right
            d.text((24, top + 14), s, font=font("bold", 11), fill=pl_colour(ch))
        else:
            d.text((W - 24 - text_w(d, s, font("bold", 11)), 244), s, font=font("bold", 11), fill=pl_colour(ch))
    equity_chart(d, (106, top + 5, W - 24, 293) if ins else (24, 258, W - 24, 290), chart or [])

    # Footer: CapyTrend + Pi status
    capy = data.get("capybara") or {}
    parts = []
    if isinstance(capy.get("magic_filter"), int) and capy["magic_filter"] >= 0:
        parts.append(f"CAPY {capy.get('magic_orders', 0)} ord {signed(float(capy.get('magic_profit', 0.0)))}")
    if sysinfo.get("wifi"):
        parts.append(f"WiFi {sysinfo['wifi'][:14]} {sysinfo.get('signal', '?')}%")
    if sysinfo.get("ip"):
        parts.append(sysinfo["ip"])
    if sysinfo.get("temp") is not None:
        parts.append(f"{sysinfo['temp']:.0f}°C")
    foot = "   ·   ".join(parts)
    d.text((14, 301), foot, font=fit_font(d, foot, "regular", 12, W - 28 - 70, 8), fill=MUTED)
    power_icon(d, W - 70, 309, 5, MUTED)              # reminder: hold opens the power menu
    d.text((W - 14, 309), "hold 3s", font=font("regular", 11), fill=MUTED, anchor="rm")
    return im


def render_orders(data, age, tick, index=1, count=2):
    im, d = new_page()
    status_bar(d, data, age, tick)
    orders = data.get("orders", [])
    d.text((16, 44), "OPEN ORDERS", font=font("bold", 13), fill=MUTED)
    total = sum(o["profit"] for o in orders)
    t = signed(total)
    d.text((W - 16 - text_w(d, t, font("bold", 16)), 42), t, font=font("bold", 16), fill=pl_colour(total))
    if not orders:
        d.text((16, 140), "No open orders", font=font("bold", 26), fill=MUTED)
        page_dots(d, index, count)
        return im
    cols = (16, 150, 250, 330)
    y = 70
    for label, x in zip(("SYMBOL", "TYPE", "LOTS"), cols):
        d.text((x, y), label, font=font("bold", 11), fill=MUTED)
    d.text((W - 24 - text_w(d, "P/L", font("bold", 11)), y), "P/L", font=font("bold", 11), fill=MUTED)
    y += 18
    rows = orders[:6]
    for o in rows:
        card(d, (12, y, W - 12, y + 30), radius=8)
        d.text((cols[0] + 6, y + 6), str(o["symbol"])[:10], font=font("bold", 15), fill=TEXT)
        typ = ORDER_TYPES.get(o["type"], "?")
        buy = o["type"] in (0, 2, 4)
        tf = font("bold", 12)
        tw = text_w(d, typ, tf) + 14
        c = GREEN if buy else RED
        d.rounded_rectangle((cols[1], y + 6, cols[1] + tw, y + 24), radius=9, fill=(c[0] // 5, c[1] // 5, c[2] // 5))
        d.text((cols[1] + 7, y + 8), typ, font=tf, fill=c)
        d.text((cols[2], y + 6), f"{o['lots']:.2f}", font=font("regular", 15), fill=TEXT)
        p = signed(o["profit"])
        pf = font("bold", 15)
        d.text((W - 24 - text_w(d, p, pf), y + 6), p, font=pf, fill=pl_colour(o["profit"]))
        y += 36
    if len(orders) > len(rows):
        d.text((16, y + 2), f"+{len(orders) - len(rows)} more", font=font("regular", 13), fill=MUTED)
    page_dots(d, index, count)
    return im


def render_alert(title, detail, sub="", level="critical"):
    """Full-screen alert (no data / broker / AutoTrading / drawdown)."""
    colour = RED if level == "critical" else AMBER
    im = Image.new("RGB", (W, H), (colour[0] // 4, colour[1] // 6, colour[2] // 6))
    d = ImageDraw.Draw(im)
    d.ellipse((W // 2 - 34, 40, W // 2 + 34, 108), fill=colour)
    ef = font("bold", 52)
    d.text((W // 2 - text_w(d, "!", ef) // 2, 44), "!", font=ef, fill=BG)
    tf = fit_font(d, title, "bold", 36, W - 40)
    d.text((W // 2 - text_w(d, title, tf) // 2, 128), title, font=tf, fill=TEXT)
    df = fit_font(d, detail, "regular", 20, W - 40, 12)
    d.text((W // 2 - text_w(d, detail, df) // 2, 182), detail, font=df, fill=TEXT)
    if sub:
        sf = font("regular", 15)
        d.text((W // 2 - text_w(d, sub, sf) // 2, 226), sub, font=sf, fill=MUTED)
    return im


def _qr(ws, size):
    """QR code that joins the setup hotspot (needs python3-qrcode); None if unavailable."""
    try:
        import qrcode
    except ImportError:
        return None
    payload = f"WIFI:T:WPA;S:{ws.get('ap_ssid', '')};P:{ws.get('ap_pass', '')};;"
    q = qrcode.QRCode(border=1, box_size=4)
    q.add_data(payload)
    q.make(fit=True)
    return q.make_image(fill_color="black", back_color="white").convert("RGB").resize((size, size), Image.NEAREST)


def render_wifi(ws, tick=0):
    """Wi-Fi setup / connecting / connected screens from /run/mt4-wifi/state.json."""
    im, d = new_page()
    mode = ws.get("mode")
    if mode == "connected":
        d.ellipse((W // 2 - 36, 46, W // 2 + 36, 118), fill=GREEN)
        d.line([(W // 2 - 16, 82), (W // 2 - 4, 96), (W // 2 + 18, 68)], fill=BG, width=8)
        t = "WI-FI CONNECTED"
        d.text((W // 2 - text_w(d, t, font("bold", 30)) // 2, 136), t, font=font("bold", 30), fill=TEXT)
        net = str(ws.get("target") or "")
        d.text((W // 2 - text_w(d, net, font("regular", 18)) // 2, 180), net, font=font("regular", 18), fill=MUTED)
        ip = "IP  " + str(ws.get("ip") or "no IP yet")
        d.text((W // 2 - text_w(d, ip, font("mono", 30)) // 2, 222), ip, font=font("mono", 30), fill=GREEN)
        return im
    if mode == "connecting":
        t = "CONNECTING..."
        d.text((W // 2 - text_w(d, t, font("bold", 32)) // 2, 110), t, font=font("bold", 32), fill=TEXT)
        net = str(ws.get("target") or "")
        d.text((W // 2 - text_w(d, net, font("regular", 20)) // 2, 160), net, font=font("regular", 20), fill=MUTED)
        dots = "●" * (tick % 4 + 1)
        d.text((W // 2 - 30, 200), dots, font=font("regular", 20), fill=BLUE)
        return im

    # setup mode
    d.rectangle((0, 0, W, 40), fill=BLUE)
    d.text((14, 9), "WI-FI SETUP", font=font("bold", 20), fill=BG)
    qr = _qr(ws, 150)
    tx = 16
    right = W - 16 - (166 if qr else 0)
    d.text((tx, 54), "1  Join this Wi-Fi on your phone", font=font("bold", 14), fill=MUTED)
    ssid = str(ws.get("ap_ssid", ""))
    d.text((tx, 74), ssid, font=fit_font(d, ssid, "bold", 26, right - tx), fill=TEXT)
    d.text((tx, 114), "Password", font=font("bold", 14), fill=MUTED)
    pw = str(ws.get("ap_pass", ""))
    d.text((tx, 132), pw, font=fit_font(d, pw, "mono", 34, right - tx), fill=AMBER)
    d.text((tx, 186), "2  The setup page opens by itself", font=font("bold", 14), fill=MUTED)
    d.text((tx, 206), "or open  " + str(ws.get("url", "http://10.42.0.1")).replace("http://", ""),
           font=font("bold", 20), fill=TEXT)
    d.text((tx, 244), "3  Pick your Wi-Fi + password, tap Connect", font=font("bold", 14), fill=MUTED)
    if ws.get("error"):
        d.text((tx, 274), "Last try failed - check the password", font=font("bold", 14), fill=RED)
    if qr:
        x = W - 16 - 158
        d.rounded_rectangle((x - 4, 54, x + 154, 212), radius=8, fill=(255, 255, 255))
        im.paste(qr, (x, 58))
        d.text((x + 8, 220), "scan to join", font=font("regular", 13), fill=MUTED)
    return im


def render_message(title, sub="", colour=TEXT):
    """Waiting for MT4 / starting / new account."""
    im, d = new_page()
    tf = fit_font(d, title, "bold", 34, W - 40)
    d.text((W // 2 - text_w(d, title, tf) // 2, 118), title, font=tf, fill=colour)
    if sub:
        sf = font("regular", 18)
        d.text((W // 2 - text_w(d, sub, sf) // 2, 170), sub, font=sf, fill=MUTED)
    return im


def power_icon(d, cx, cy, r, colour, width=2):
    d.arc((cx - r, cy - r, cx + r, cy + r), -50, 230, fill=colour, width=width)
    d.line((cx, cy - r - 1, cx, cy - 1), fill=colour, width=width)


def text_font(text, size):
    """Thai text needs its own font; everything else uses the normal bold one."""
    return font("thai" if any("\u0e00" <= ch <= "\u0e7f" for ch in text) else "bold", size)


def pin_badge(im, pinned_hint=False, urgent=False, thai=True):
    """A kept (pinned) page: small pin mark; a red frame if something urgent is going on."""
    d = ImageDraw.Draw(im)
    if urgent:
        d.rectangle((0, 0, W - 1, H - 1), outline=RED, width=3)
    d.rounded_rectangle((W - 30, H - 22, W - 6, H - 4), radius=5, fill=(40, 52, 70))
    d.ellipse((W - 22, H - 19, W - 14, H - 11), fill=AMBER)          # pin head
    d.line((W - 18, H - 11, W - 18, H - 6), fill=AMBER, width=2)     # pin needle
    if pinned_hint:
        text = "ค้างหน้านี้อยู่ · กดค้าง 3 วิ แล้วเลือก \"เลิกค้างหน้า\"" if thai else "Page kept · hold 3 s and choose \"Unpin page\""
        f = text_font(text, 14)
        w = text_w(d, text, f) + 24
        d.rounded_rectangle((W // 2 - w // 2, H - 52, W // 2 + w // 2, H - 24), radius=8, fill=(30, 40, 56), outline=AMBER)
        d.text((W // 2, H - 38), text, font=f, fill=TEXT, anchor="mm")
    return im


def render_power_menu(items, index, thai):
    """items: (action, English, Thai). A tap moves the selection, a hold confirms it."""
    im, d = new_page()
    power_icon(d, 34, 26, 11, TEXT, 3)
    title = "เมนูเปิด/ปิด" if thai else "POWER"
    d.text((56, 26), title, font=text_font(title, 20), fill=TEXT, anchor="lm")
    colours = {"cancel": GREEN, "pin": (180, 140, 255), "screen_off": BLUE, "reboot": AMBER, "poweroff": RED}
    step = min(55, 232 // max(1, len(items)))         # five items still fit above the hint
    for i, (action, en, th) in enumerate(items):
        y, c, on = 52 + i * step, colours.get(action, TEXT), i == index
        d.rounded_rectangle((14, y, W - 14, y + step - 7), radius=10, fill=tuple(v // 4 for v in c) if on else CARD,
                            outline=c if on else LINE, width=3 if on else 1)
        mid = y + (step - 7) / 2
        d.ellipse((32, mid - 7, 46, mid + 7), fill=c if on else None, outline=c, width=2)
        text = th if thai else en
        d.text((64, mid), text, font=text_font(text, 19), fill=TEXT if on else MUTED, anchor="lm")
    hint = "แตะ = เลื่อน   ·   กดค้าง 3 วินาที = ยืนยัน" if thai else "tap = next   ·   hold 3 seconds = confirm"
    d.text((W // 2, 296), hint, font=text_font(hint, 15), fill=MUTED, anchor="mm")
    return im


def render_goodbye(action, thai):
    """Last picture before a restart / shutdown; it stays on the panel after the Pi stops."""
    im, d = new_page()
    off = action == "poweroff"
    lines = {("poweroff", True): ("กำลังปิดเครื่อง", "รอไฟเขียวบนบอร์ดหยุดกะพริบ", "แล้วรออีก 15 วินาทีก่อนถอดปลั๊ก"),
             ("poweroff", False): ("Shutting down", "Wait until the green light stops blinking,", "then 15 more seconds before unplugging"),
             ("reboot", True): ("กำลังรีสตาร์ต", "จอจะกลับมาเองในราว 1 นาที", ""),
             ("reboot", False): ("Restarting", "The screen comes back in about a minute", "")}[(action, bool(thai))]
    power_icon(d, W // 2, 82, 30, RED if off else AMBER, 5)
    for text, y, size, colour in ((lines[0], 152, 30, TEXT), (lines[1], 204, 18, MUTED), (lines[2], 232, 18, MUTED)):
        d.text((W // 2, y), text, font=text_font(text, size), fill=colour, anchor="mm")
    return im


# --- Touch: tap = next page, hold = power menu -----------------------------
def find_touch_device():
    """/dev/input/eventN of the touch controller (ADS7846/XPT2046), or None."""
    try:
        blocks = open("/proc/bus/input/devices").read().split("\n\n")
    except OSError:
        return None
    for b in blocks:
        if any(k in b for k in ("ADS7846", "XPT2046", "Touchscreen", "touchscreen")):
            for line in b.splitlines():
                if line.startswith("H: Handlers="):
                    for h in line.split("=", 1)[1].split():
                        if h.startswith("event"):
                            return "/dev/input/" + h
    return None


def watch_touch(emit, stop_event, device=None):
    """Call emit("tap") or emit("hold") for each touch. Runs until stop_event."""
    import select
    import struct
    from power import Gesture
    fmt = "llHHi"                       # struct input_event (native long size)
    size = struct.calcsize(fmt)
    EV_KEY, BTN_TOUCH = 0x01, 0x14a
    while not stop_event.is_set():
        dev = device or find_touch_device()
        if not dev:
            stop_event.wait(10)
            continue
        try:
            g = Gesture(emit)
            with open(dev, "rb", buffering=0) as f:
                while not stop_event.is_set():
                    r, _, _ = select.select([f], [], [], 0.04 if g.active else 1.0)
                    if r:
                        data = f.read(size)
                        if len(data) < size:
                            break
                        _, _, typ, code, value = struct.unpack(fmt, data)
                        if typ == EV_KEY and code == BTN_TOUCH:
                            (g.press if value else g.release)(time.monotonic())
                    g.poll(time.monotonic())
        except OSError:
            stop_event.wait(5)


# --- Output: Linux framebuffer -------------------------------------------
def find_fb(preferred=None):
    """The TFT's framebuffer: preferred path, else one whose name is not the HDMI one."""
    if preferred:
        return preferred
    for path in sorted(glob.glob("/sys/class/graphics/fb*")):
        try:
            name = open(os.path.join(path, "name")).read().strip().lower()
        except OSError:
            continue
        if any(k in name for k in ("ili", "fb_", "mipi", "st77", "hx8357", "tft")):
            return "/dev/" + os.path.basename(path)
    return "/dev/fb1" if os.path.exists("/dev/fb1") else "/dev/fb0"


def rgb565(im):
    """Image -> RGB565 little-endian bytes, using Pillow channel ops only.

    (Pillow 11 has no 'BGR;16' raw packer and numpy may be missing.)
    pixel = RRRRRGGG GGGBBBBB -> low byte GGGBBBBB, high byte RRRRRGGG
    """
    from PIL import ImageChops
    r, g, b = im.convert("RGB").split()
    low = ImageChops.add(g.point(lambda x: ((x >> 2) & 0x07) << 5), b.point(lambda x: x >> 3))
    high = ImageChops.add(r.point(lambda x: (x >> 3) << 3), g.point(lambda x: x >> 5))
    return Image.merge("LA", (low, high)).tobytes()


class FramebufferOutput:
    """Write Pillow images to /dev/fbN (RGB565 or 32-bit, read from sysfs)."""

    def __init__(self, device=None, rotate=0):
        self.device = find_fb(device)
        base = "/sys/class/graphics/" + os.path.basename(self.device)
        self.bpp = int(open(base + "/bits_per_pixel").read().strip())
        w, h = open(base + "/virtual_size").read().strip().split(",")
        self.size = (int(w), int(h))
        self.rotate = rotate
        self._last = None

    def show(self, im):
        if self.rotate:
            im = im.rotate(self.rotate, expand=True)
        if im.size != self.size:
            im = im.resize(self.size)
        if self.bpp == 16:
            data = rgb565(im)
        else:
            data = im.convert("RGBA").tobytes("raw", "BGRA")
        if data == self._last:
            return
        with open(self.device, "wb") as fb:
            fb.write(data)
        self._last = data


class PngOutput:
    """Preview: save each frame to a PNG file (PC testing)."""

    def __init__(self, path):
        self.path = path

    def show(self, im):
        im.save(self.path)
