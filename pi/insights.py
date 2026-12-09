"""Smart summary for the screen: risk level, day's max drawdown, anomalies, one headline.

Everything here is fixed rules over data MT4 already sent. It does not predict the
market, and it cannot trade.
"""
import collections
import json
import logging
import os
import statistics
import threading
import time

import config

log = logging.getLogger("mt4mon.insights")

SAFE, WATCH, DANGER = 0, 1, 2
LEVEL_NAMES = ("SAFE", "WATCH", "DANGER")
GAP_SECONDS = 60          # after a longer data gap, open orders are "already known", not new
MIN_LOT_SAMPLES = 10      # do not judge lot sizes before seeing this many orders
CLOCK_GRACE = 600         # the Pi has no RTC: after boot its clock can run behind until NTP syncs

TEXT = {
    "lot_spike": ("Lot {lots:.2f} is {x:.1f}x the usual size", "ออเดอร์ {lots:.2f} lot ใหญ่กว่าปกติ {x:.1f} เท่า"),
    "burst": ("{n} new orders in {m} min", "เปิดออเดอร์ถี่ผิดปกติ {n} ตัวใน {m} นาที"),
    "danger_dd": ("High risk: floating loss {v:.1f}%", "เสี่ยงสูง: ติดลบ {v:.1f}% ของพอร์ต"),
    "danger_ml": ("High risk: margin level {v:,.0f}%", "เสี่ยงสูง: Margin Level {v:,.0f}%"),
    "danger_lots": ("High risk: {v:.2f} lots open", "เสี่ยงสูง: lot รวม {v:.2f}"),
    "falling": ("Equity falling for 5 min", "ขาดทุนเพิ่มต่อเนื่อง 5 นาที"),
    "watch_dd": ("Watch: floating loss {v:.1f}%", "ระวัง: ติดลบ {v:.1f}% ของพอร์ต"),
    "watch_ml": ("Watch: margin level {v:,.0f}%", "ระวัง: Margin Level {v:,.0f}%"),
    "watch_lots": ("Watch: {v:.2f} lots open", "ระวัง: lot รวม {v:.2f}"),
    "rising": ("Equity rising for 5 min", "พอร์ตเพิ่มขึ้นต่อเนื่อง 5 นาที"),
    "best_day": ("Best day of the last 7", "กำไรวันนี้สูงสุดใน 7 วัน"),
    "worst_day": ("Worst day of the last 7", "วันนี้ขาดทุนมากสุดใน 7 วัน"),
    "bad_hour": ("{h}:00 is often a losing hour ({v:+,.2f} in 30 days)", "ช่วง {h}:00 มักขาดทุน (30 วัน {v:+,.2f})"),
    "win_rate": ("Won {w} of {n} today ({p:.0f}%)", "วันนี้ชนะ {w} จาก {n} ออเดอร์ ({p:.0f}%)"),
    "open": ("{n} open orders, nothing unusual", "เปิดอยู่ {n} ออเดอร์ ปกติดี"),
    "idle": ("No open orders", "ไม่มีออเดอร์เปิดอยู่"),
}


def say(key, thai, **values):
    return TEXT[key][1 if thai else 0].format(**values)


def _grade(value, watch, danger, low_is_bad=False):
    """Level for a value; a threshold <= 0 is switched off."""
    if low_is_bad:
        if danger > 0 and value < danger:
            return DANGER
        return WATCH if watch > 0 and value < watch else SAFE
    if danger > 0 and value >= danger:
        return DANGER
    return WATCH if watch > 0 and value >= watch else SAFE


def drawdown_pct(acc):
    bal = acc["balance"]
    return max(0.0, -acc["profit"] / bal * 100) if bal > 0 else 0.0


def risk(data):
    """{'level', 'parts': [(key, label, value text, level, raw value)]}; worst part decides."""
    acc = data["account"]
    dd = drawdown_pct(acc)
    parts = [("dd", "LOSS", f"{dd:.1f}%", _grade(dd, config.RISK_DD_WATCH, config.RISK_DD_DANGER), dd)]
    if acc.get("margin", 0) > 0:
        ml = acc.get("margin_level", 0.0)
        text = f"{ml:,.0f}%" if ml < 100000 else ">99k%"
        parts.append(("ml", "MARGIN", text,
                      _grade(ml, config.RISK_ML_WATCH, config.RISK_ML_DANGER, low_is_bad=True), ml))
    else:
        parts.append(("ml", "MARGIN", "-", SAFE, 0.0))
    lots = sum(o["lots"] for o in data.get("orders", []) if o["type"] in (0, 1))
    per_1000 = lots / acc["balance"] * 1000 if acc["balance"] > 0 else 0.0
    parts.append(("lots", "LOTS", f"{lots:.2f}",
                  _grade(per_1000, config.RISK_LOTS_WATCH, config.RISK_LOTS_DANGER), lots))
    return {"level": max(p[3] for p in parts), "parts": parts}


def steady_move(hist, now, minutes=5):
    """-1 / +1 when equity fell / rose in every one of the last `minutes` minutes, else 0."""
    marks = [now - 60 * k for k in range(minutes, -1, -1)]
    values, i, last = [], 0, None
    for m in marks:
        while i < len(hist) and hist[i][0] <= m:
            last = hist[i]
            i += 1
        if last is None or m - last[0] > 60:          # no fresh sample for this minute
            return 0
        values.append(last[1])
    steps = [b - a for a, b in zip(values, values[1:])]
    if all(s < -0.005 for s in steps):
        return -1
    return 1 if all(s > 0.005 for s in steps) else 0


class Tracker:
    """Remembers what one snapshot cannot show: max drawdown today, new orders, usual lot size."""

    def __init__(self, path=None):
        self._lock = threading.Lock()
        self._path = path
        self._saved_at = -1e9
        self._dirty = False
        self._reset(None)
        self._load()

    def _reset(self, login):
        self.login = login
        self.day, self.max_dd, self.max_dd_at = None, 0.0, None
        self.month, self.max_dd_month = None, 0.0
        self.day_behind_since = None
        self.held = None                              # (kind, text, level, shown since)
        self.known = set()
        self.lots = collections.deque(maxlen=50)
        self.new_times = collections.deque(maxlen=200)
        self.spikes = {}                              # ticket -> (lots, times the usual size)
        self.last = None

    def _load(self):
        if not self._path:
            return
        try:
            with open(self._path, encoding="utf-8") as f:
                s = json.load(f)
            self.login, self.day = s["login"], s["day"]
            self.max_dd, self.max_dd_at = float(s["max_dd"]), s["max_dd_at"]
            self.month, self.max_dd_month = s.get("month"), float(s.get("max_dd_month", 0.0))
            self.lots.extend(float(v) for v in s["lots"])
            self.known = {int(t) for t in s.get("known", [])}
        except FileNotFoundError:
            pass
        except (OSError, ValueError, KeyError, TypeError) as exc:
            log.warning("state file ignored: %s", exc)
            self._reset(None)

    def flush(self):
        """Save now (the Pi is about to restart or shut down)."""
        with self._lock:
            self._dirty, self._saved_at = True, -1e9
            self._save(time.monotonic())

    def _save(self, now):
        if not self._path or not self._dirty or now - self._saved_at < 30:
            return
        self._saved_at, self._dirty = now, False
        try:
            tmp = self._path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump({"login": self.login, "day": self.day, "max_dd": self.max_dd,
                           "max_dd_at": self.max_dd_at, "lots": list(self.lots),
                           "known": sorted(self.known), "month": self.month,
                           "max_dd_month": self.max_dd_month}, f)
            os.replace(tmp, self._path)
        except OSError as exc:
            log.warning("state not saved (kept in memory): %s", exc)
            self._path = None

    def _new_day(self, day, now):
        """True when the stored day must be replaced by `day`.

        An earlier date right after a boot is a clock that has not synced yet, so it must
        not wipe today's values. If it stays earlier, the stored day was the wrong one."""
        if self.day is None or day > self.day:
            self.day_behind_since = None
            return True
        if day == self.day:
            self.day_behind_since = None
            return False
        if self.day_behind_since is None:
            self.day_behind_since = now
        return now - self.day_behind_since >= CLOCK_GRACE

    def update(self, data, now, wall=None):
        wall = time.localtime() if wall is None else wall
        acc = data["account"]
        with self._lock:
            login = acc.get("login")
            if login is not None and login != self.login:
                self._reset(login)
            day = time.strftime("%Y-%m-%d", wall)
            if self._new_day(day, now):
                self.day, self.max_dd, self.max_dd_at, self._dirty = day, 0.0, None, True
                if day[:7] != self.month:                  # a new month (its first day seen)
                    self.month, self.max_dd_month = day[:7], 0.0
            dd = drawdown_pct(acc)
            if dd > self.max_dd + 0.005:
                self.max_dd, self.max_dd_at, self._dirty = dd, time.strftime("%H:%M", wall), True
            if dd > self.max_dd_month + 0.005:
                self.max_dd_month, self._dirty = dd, True

            market = {o["ticket"]: o for o in data.get("orders", []) if o["type"] in (0, 1)}
            fresh = self.last is None or now - self.last > GAP_SECONDS
            for ticket, o in market.items():
                if ticket in self.known:
                    continue
                if not fresh:
                    self.new_times.append(now)
                    if len(self.lots) >= MIN_LOT_SAMPLES and config.LOT_SPIKE > 0:
                        usual = statistics.median(self.lots)
                        if usual > 0 and o["lots"] >= usual * config.LOT_SPIKE - 1e-9:
                            self.spikes[ticket] = (o["lots"], o["lots"] / usual)
                self.lots.append(o["lots"])
                self._dirty = True
            if self.known != set(market):
                self.known, self._dirty = set(market), True
            self.spikes = {t: v for t, v in self.spikes.items() if t in market}
            self.last = now
            self._save(now)

    def view(self, data, hist, now, thai=True):
        """Everything the screen needs: risk, max drawdown and one headline (text, level)."""
        with self._lock:
            max_dd, max_at, max_month = self.max_dd, self.max_dd_at, self.max_dd_month
            spike = max(self.spikes.values(), key=lambda v: v[1], default=None)
            burst = sum(1 for t in self.new_times if now - t <= config.BURST_SECONDS)
        r = risk(data)
        kind, text, level = self._headline(data, hist, now, r, spike, burst, thai)
        return {"risk": r, "max_dd": max_dd, "max_dd_at": max_at, "max_dd_month": max_month,
                "headline": self._hold(kind, text, level, now)}

    def _hold(self, kind, text, level, now):
        """Keep a message long enough to read. Danger always shows at once, the same kind of
        message keeps its numbers current, and order-count messages never outlive the facts."""
        with self._lock:
            h = self.held
            if h and h[0] == kind:
                self.held = (kind, text, level, h[3])
            elif (h is None or level == DANGER or h[0] in ("idle", "open")
                  or now - h[3] >= config.HEADLINE_SECONDS):
                self.held = (kind, text, level, now)
            return self.held[1], self.held[2]

    @staticmethod
    def _headline(data, hist, now, r, spike, burst, thai):
        """The single most important thing right now, most urgent first."""
        def part(level, prefix):
            for key, _, _, lv, value in r["parts"]:
                if lv == level:
                    return f"{prefix}_{key}", say(f"{prefix}_{key}", thai, v=value), level
            return None
        hit = part(DANGER, "danger")
        if hit:
            return hit
        if spike:
            return "lot_spike", say("lot_spike", thai, lots=spike[0], x=spike[1]), WATCH
        if config.BURST_ORDERS > 0 and burst >= config.BURST_ORDERS:
            return "burst", say("burst", thai, n=burst, m=config.BURST_SECONDS // 60), WATCH
        move = steady_move(hist, now)
        if move < 0 and data["account"]["profit"] < 0:
            return "falling", say("falling", thai), WATCH
        hit = part(WATCH, "watch")
        if hit:
            return hit
        if move > 0:
            return "rising", say("rising", thai), SAFE
        today = data.get("today") or {}
        days = today.get("days")
        if days and any(days[:-1]):
            if days[-1] > 0 and days[-1] > max(days[:-1]):
                return "best_day", say("best_day", thai), SAFE
            if days[-1] < 0 and days[-1] < min(days[:-1]):
                return "worst_day", say("worst_day", thai), WATCH
        st = today.get("month_stats") or {}
        if st.get("hours"):                  # this hour of the day has lost money over 30 days
            h = time.localtime().tm_hour
            if st["hour_n"][h] >= 5 and st["hours"][h] < 0:
                return "bad_hour", say("bad_hour", thai, h=h, v=st["hours"][h]), SAFE
        decided = today.get("wins", 0) + today.get("losses", 0)
        if decided >= 3:
            return "win_rate", say("win_rate", thai, w=today["wins"], n=decided, p=today["wins"] / decided * 100), SAFE
        n = sum(1 for o in data.get("orders", []) if o["type"] in (0, 1))
        return ("open", say("open", thai, n=n), SAFE) if n else ("idle", say("idle", thai), SAFE)
