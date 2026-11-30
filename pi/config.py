"""MT4 Trading Monitor V1 - configuration.

All values can be overridden with environment variables
(the systemd service loads them from /etc/mt4-monitor.env).
"""
import os


def _env_int(name, default):
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return int(raw, 0)  # accepts "39" or "0x27"


def _env_float(name, default):
    raw = os.environ.get(name)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_bool(name, default):
    raw = os.environ.get(name)
    if raw is None:
        return default
    return raw.strip().lower() in ("1", "true", "yes", "on")


# --- API ---------------------------------------------------------------
# Shared secret that MonitorEA must send in the X-API-Key header.
API_KEY = os.environ.get("MT4MON_API_KEY", "")
HOST = os.environ.get("MT4MON_HOST", "0.0.0.0")
PORT = _env_int("MT4MON_PORT", 80)  # MT4 WebRequest allows only 80/443
MAX_PAYLOAD_BYTES = 64 * 1024

# --- Display type ----------------------------------------------------------
# lcd1602 = 16x2 I2C LCD (default) | tft35 = 3.5" 480x320 colour SPI screen
DISPLAY = os.environ.get("MT4MON_DISPLAY", "lcd1602").strip().lower()
TFT_FB = os.environ.get("MT4MON_TFT_FB", "").strip()        # empty = find it automatically
TFT_ROTATE = _env_int("MT4MON_TFT_ROTATE", 0)               # 0 / 90 / 180 / 270
TFT_PREVIEW = os.environ.get("MT4MON_TFT_PREVIEW", "").strip()  # PC testing: write frames to this PNG
# all = one page with everything (tap shows the big P/L and order list) | pages = rotate dashboard/orders
TFT_LAYOUT = os.environ.get("MT4MON_TFT_LAYOUT", "all").strip().lower()

# --- LCD ---------------------------------------------------------------
LCD_ENABLED = _env_bool("MT4MON_LCD_ENABLED", True)  # False = print to console
I2C_BUS = _env_int("MT4MON_I2C_BUS", 1)
LCD_ADDRESS = _env_int("MT4MON_LCD_ADDRESS", 0x27)  # 0x27 or 0x3F
LCD_COLS = 16
LCD_ROWS = 2

# --- Display behaviour -------------------------------------------------
# One fixed page (P/L, orders, equity, status); alert pages only when needed.
SINGLE_PAGE = _env_bool("MT4MON_SINGLE_PAGE", True)
HOME_SECONDS = _env_int("MT4MON_HOME_SECONDS", 8)   # home page (P/L + equity)
BIG_SECONDS = _env_int("MT4MON_BIG_SECONDS", 6)     # single-page mode: big P/L digits
SPARK_SECONDS = _env_int("MT4MON_SPARK_SECONDS", 0) # 1-hour equity sparkline page (0 = off)
PAGE_SECONDS = _env_int("MT4MON_PAGE_SECONDS", 3)   # every other page
# No update from MT4 for this long -> show "DATA STALE" warning.
STALE_SECONDS = _env_int("MT4MON_STALE_SECONDS", 30)
# Max individual order pages per cycle (the summary page always shows totals).
MAX_ORDER_PAGES = _env_int("MT4MON_MAX_ORDER_PAGES", 5)

# --- Smart summary (fixed rules; 0 switches a rule off) --------------------
LANG = os.environ.get("MT4MON_LANG", "th").strip().lower()   # summary line: th | en
RISK_DD_WATCH = _env_float("MT4MON_RISK_DD_WATCH", 2.0)      # floating loss, % of balance
RISK_DD_DANGER = _env_float("MT4MON_RISK_DD_DANGER", 5.0)
RISK_ML_WATCH = _env_float("MT4MON_RISK_ML_WATCH", 500.0)    # margin level below this %
RISK_ML_DANGER = _env_float("MT4MON_RISK_ML_DANGER", 200.0)
RISK_LOTS_WATCH = _env_float("MT4MON_RISK_LOTS_WATCH", 0.05)   # open lots per 1000 of balance
RISK_LOTS_DANGER = _env_float("MT4MON_RISK_LOTS_DANGER", 0.15)
BURST_ORDERS = _env_int("MT4MON_BURST_ORDERS", 5)            # this many new orders ...
BURST_SECONDS = _env_int("MT4MON_BURST_SECONDS", 300)        # ... within this time = unusual
HEADLINE_SECONDS = _env_int("MT4MON_HEADLINE_SECONDS", 15)   # keep a message at least this long
LOT_SPIKE = _env_float("MT4MON_LOT_SPIKE", 3.0)              # order this many times the usual lot
# Keeps today's max drawdown across restarts (systemd sets STATE_DIRECTORY).
STATE_DIR = os.environ.get("STATE_DIRECTORY", "").split(":")[0].strip()

# --- Alerts / backlight --------------------------------------------------
# Blink backlight + alert page when floating loss reaches this % of balance (0 = off).
DD_ALERT_PCT = _env_float("MT4MON_DD_ALERT_PCT", 2.0)
# Backlight off between these local hours (alerts still light it). -1 = never off.
NIGHT_START = _env_int("MT4MON_NIGHT_START", -1)
NIGHT_END = _env_int("MT4MON_NIGHT_END", 7)
