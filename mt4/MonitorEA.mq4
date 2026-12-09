//+------------------------------------------------------------------+
//| MonitorEA.mq4 - MT4 Trading Monitor V1 (READ-ONLY)                |
//|                                                                  |
//| Sends an account / order snapshot to the Raspberry Pi over       |
//| Tailscale. This EA NEVER calls OrderSend/OrderModify/OrderClose. |
//| Attach it to its own chart; do not touch the Capybara chart.      |
//|                                                                  |
//| Required: Tools > Options > Expert Advisors >                    |
//|   [x] Allow WebRequest for listed URL:  http://100.x.y.z (port 80, the Pi) |
//| API key: MQL4\Files\MonitorEA_key.txt (one line), or InpApiKey.  |
//+------------------------------------------------------------------+
#property copyright "MT4 Trading Monitor V1"
#property version   "1.45"
#property strict

input string InpUrl          = "http://100.x.y.z/api/update"; // Pi URL (Tailscale IP)
input string InpApiKey       = "";       // Leave empty to read MQL4\Files\MonitorEA_key.txt
input int    InpFastMs       = 1000;                                // Send every N ms while orders are open (>=500)
input int    InpIdleMs       = 5000;                                // Send every N ms with no open orders
input int    InpTimeoutMs    = 3000;                                // HTTP timeout
input int    InpCapybaraMagic = -1;                                 // Capybara magic number (-1 = unknown)
input int    InpMaxOrders    = 50;                                  // Max orders per snapshot
input int    InpDayGmtOffset = 7;                                   // "Today" starts at 00:00 in GMT+N (7 = Thailand)
input int    InpServerGmtOffset = 0;                                // Broker server GMT+N, used until a tick arrives (Exness = 0)
input int    InpStatsMagic   = -1;                                  // Count only this magic number in the statistics (-1 = all orders)
input string InpChartSymbol  = "";                                  // Price chart when no order is open ("" = last traded symbol)
input int    InpChartTf      = PERIOD_M1;                           // Price chart timeframe in minutes
input int    InpChartBars    = 120;                                 // Price chart candles shown (<= 200; 19 more are sent for the EMA)

#define KEY_FILE "MonitorEA_key.txt"

int    g_failStreak = 0;
bool   g_warnedUrl  = false;
string g_apiKey     = "";
int      g_serverOffset = 0;      // broker server time minus GMT, seconds
datetime g_lastServer   = 0;
uint     g_lastSend     = 0;      // GetTickCount() of the last send
int      g_lastOrders   = -1;
double   g_lastBalance  = 0.0;
string   g_todayJson    = "";     // history totals, recomputed only when needed
int      g_todayCount   = -1;
int      g_todayLogin   = 0;
datetime g_todayFrom    = 0;
uint     g_todayAt      = 0;
string   g_lastSym      = "";     // symbol of the most recently closed order
string   g_chartSym     = "";     // candles are re-sent only when they change, or every 10 s
datetime g_chartBar     = 0;
uint     g_chartAt      = 0;
int      g_closedCount  = -1;     // closed-order markers, rebuilt when the history changes
string   g_closedJson   = "[]";
string   g_objInfo      = "";     // what ObjectsJson found, sent in "monitor" for diagnosis
string   g_objJson      = "";     // objects another EA drew on the symbol's chart, sent when they change
uint     g_objAt        = 0;

//+------------------------------------------------------------------+
string LoadKeyFile()
  {
   int h = FileOpen(KEY_FILE, FILE_READ | FILE_TXT | FILE_ANSI);
   if(h == INVALID_HANDLE)
      return("");
   string k = FileReadString(h);
   FileClose(h);
   StringTrimLeft(k);
   StringTrimRight(k);
   return(k);
  }

//+------------------------------------------------------------------+
int OnInit()
  {
   g_apiKey = (InpApiKey != "") ? InpApiKey : LoadKeyFile();
   if(g_apiKey == "")
     {
      Alert("MonitorEA: no API key. Put it in MQL4\\Files\\" + KEY_FILE + " or set InpApiKey");
      return(INIT_PARAMETERS_INCORRECT);
     }
   g_serverOffset = InpServerGmtOffset * 3600;
   g_lastServer   = TimeCurrent();
   int interval = (int)MathMax(500, MathMin(InpFastMs, InpIdleMs));
   if(!EventSetMillisecondTimer(interval))
     {
      Print("MonitorEA: EventSetTimer failed, err=", GetLastError());
      return(INIT_FAILED);
     }
   Print("MonitorEA started. Sending to ", InpUrl, " every ", interval, " ms with open orders (read-only).");
   SendSnapshot();
   return(INIT_SUCCEEDED);
  }

//+------------------------------------------------------------------+
void OnDeinit(const int reason)
  {
   EventKillTimer();
  }

//+------------------------------------------------------------------+
void OnTick() { }   // work is done on the timer, independent of ticks

void OnTimer()
  {
   // Fast while orders are open, slow when idle (saves mobile data); at once when an
   // order opens or closes. If the Pi is unreachable, try less often.
   bool changed = (OrdersTotal() != g_lastOrders || MathAbs(AccountBalance() - g_lastBalance) >= 0.005);
   uint wait = (OrdersTotal() > 0) ? (uint)MathMax(500, InpFastMs) : (uint)MathMax(500, InpIdleMs);
   if(g_failStreak >= 3)
     {
      wait = (uint)MathMax(5000, InpIdleMs);
      changed = false;
     }
   // 100 ms tolerance: the timer is not exact, do not skip a whole beat for it.
   if(!changed && GetTickCount() - g_lastSend + 100 < wait)
      return;
   SendSnapshot();
  }

//+------------------------------------------------------------------+
string JsonEscape(string s)
  {
   string out = "";
   int n = StringLen(s);
   for(int i = 0; i < n; i++)
     {
      ushort c = StringGetCharacter(s, i);
      if(c == '"')       out += "\\\"";
      else if(c == '\\') out += "\\\\";
      else if(c < 32)    out += " ";
      else if(c > 126)   out += "\\u" + StringFormat("%04x", c);   // Thai and other text, still plain ASCII
      else               out += ShortToString(c);
     }
   return(out);
  }

string JStr(string s)  { return("\"" + JsonEscape(s) + "\""); }
string JNum(double v, int digits) { return(DoubleToString(v, digits)); }
string JBool(bool b)   { return(b ? "true" : "false"); }

//+------------------------------------------------------------------+
//| Start of "today" (00:00 in GMT+InpDayGmtOffset) as server time.   |
//| Uses the VPS clock, so it is also right at weekends when          |
//| TimeCurrent() stands still at the last tick.                      |
//+------------------------------------------------------------------+
datetime DayStartServer()
  {
   datetime server = TimeCurrent();
   if(server != g_lastServer)             // a fresh tick: measure the broker's GMT offset
     {
      g_lastServer = server;
      double half_hours = ((double)(long)server - (double)(long)TimeGMT()) / 1800.0;
      g_serverOffset = (int)MathRound(half_hours) * 1800;
     }
   long shift = InpDayGmtOffset * 3600;
   long local = (long)TimeGMT() + shift;
   return((datetime)(local - local % 86400 - shift + g_serverOffset));
  }

//+------------------------------------------------------------------+
//| Closed BUY/SELL orders since the start of today. Deposits and     |
//| withdrawals are not profit and are left out. MT4 only exposes the |
//| period selected in the Account History tab.                       |
//+------------------------------------------------------------------+
string TodayJson()
  {
   datetime from = DayStartServer();
   int count = OrdersHistoryTotal();
   if(count == g_todayCount && from == g_todayFrom && AccountNumber() == g_todayLogin
      && g_todayJson != "null" && GetTickCount() - g_todayAt < 60000)
      return(g_todayJson);
   g_todayJson  = BuildTodayJson(from);
   g_todayCount = count;
   g_todayFrom  = from;
   g_todayLogin = AccountNumber();
   g_todayAt    = GetTickCount();
   return(g_todayJson);
  }

string BuildTodayJson(datetime from)
  {
   // Local (GMT+InpDayGmtOffset) calendar day, for the week (Monday) and month starts.
   datetime local = (datetime)((long)from - g_serverOffset + InpDayGmtOffset * 3600);
   datetime weekFrom  = from - ((TimeDayOfWeek(local) + 6) % 7) * 86400;
   datetime monthFrom = from - (TimeDay(local) - 1) * 86400;
   double days[7], days30[30], weeks[8];
   ArrayInitialize(days, 0.0);            // days[6] = today, days[0] = six days ago
   ArrayInitialize(days30, 0.0);          // days30[29] = today
   ArrayInitialize(weeks, 0.0);           // weeks[7] = this week (from Monday)
   double hours[24];                      // last 30 days by local (GMT+InpDayGmtOffset) hour of closing
   int hourN[24];
   ArrayInitialize(hours, 0.0);
   ArrayInitialize(hourN, 0);
   double profit = 0.0, week = 0.0, month = 0.0, best = 0.0, worst = 0.0, buy = 0.0, sell = 0.0;
   int closed = 0, wins = 0, losses = 0, monthClosed = 0, monthWins = 0;
   datetime newest = 0;
   bool ok = true;
   for(int i = OrdersHistoryTotal() - 1; i >= 0; i--)
     {
      if(!OrderSelect(i, SELECT_BY_POS, MODE_HISTORY))
        {
         ok = false;
         break;
        }
      if(OrderType() > OP_SELL)
         continue;
      datetime t = OrderCloseTime();
      if(t > newest)
        {
         newest = t;
         g_lastSym = OrderSymbol();
        }
      if(InpStatsMagic >= 0 && OrderMagicNumber() != InpStatsMagic)
         continue;
      double net = OrderProfit() + OrderSwap() + OrderCommission();
      if(t >= weekFrom)  week  += net;
      if(t >= monthFrom)
        {
         month += net;
         monthClosed++;
         if(net > 0.0) monthWins++;
         if(OrderType() == OP_BUY) buy += net;
         else                      sell += net;
        }
      int d30 = 29;
      if(t < from)
         d30 = 28 - (int)(((long)from - (long)t - 1) / 86400);
      if(d30 >= 0)
        {
         days30[d30] += net;
         int hr = (int)((((long)t - g_serverOffset + InpDayGmtOffset * 3600) / 3600) % 24);
         hours[hr] += net;
         hourN[hr]++;
        }
      int w = 7;
      if(t < weekFrom)
         w = 6 - (int)(((long)weekFrom - (long)t - 1) / (7 * 86400));
      if(w >= 0)
         weeks[w] += net;
      int day = 6;
      if(t < from)
         day = 5 - (int)(((long)from - (long)t - 1) / 86400);
      if(day >= 0)
         days[day] += net;
      if(t < from)
         continue;
      if(closed == 0 || net > best)  best  = net;
      if(closed == 0 || net < worst) worst = net;
      if(net > 0.0)      wins++;
      else if(net < 0.0) losses++;
      profit += net;
      closed++;
     }
   if(!ok)
      return("null");                     // unknown is better than a wrong total
   string list = "", list30 = "", listW = "";
   for(int k = 0; k < 7; k++)
      list += (k > 0 ? "," : "") + JNum(days[k], 2);
   for(int k = 0; k < 30; k++)
      list30 += (k > 0 ? "," : "") + JNum(days30[k], 2);
   for(int k = 0; k < 8; k++)
      listW += (k > 0 ? "," : "") + JNum(weeks[k], 2);
   string listH = "", listN = "";
   for(int k = 0; k < 24; k++)
     {
      listH += (k > 0 ? "," : "") + JNum(hours[k], 2);
      listN += (k > 0 ? "," : "") + IntegerToString(hourN[k]);
     }
   string stats = "{\"days30\":[" + list30 + "],\"weeks\":[" + listW + "]"
      + ",\"hours\":[" + listH + "],\"hour_n\":[" + listN + "]"
      + ",\"buy\":" + JNum(buy, 2) + ",\"sell\":" + JNum(sell, 2) + ",\"month\":" + JNum(month, 2)
      + ",\"closed\":" + IntegerToString(monthClosed) + ",\"wins\":" + IntegerToString(monthWins) + "}";
   return("{\"profit\":" + JNum(profit, 2)
      + ",\"wins\":" + IntegerToString(wins)
      + ",\"losses\":" + IntegerToString(losses)
      + ",\"best\":" + JNum(best, 2)
      + ",\"worst\":" + JNum(worst, 2)
      + ",\"week\":" + JNum(week, 2)
      + ",\"month\":" + JNum(month, 2)
      + ",\"days\":[" + list + "]"
      + ",\"closed\":" + IntegerToString(closed)
      + ",\"month_stats\":" + stats
      + ",\"from\":" + IntegerToString((long)from) + "}");
  }

//+------------------------------------------------------------------+
//| Candles of the traded symbol for the Pi's price chart. Read-only: |
//| only price functions. Candles are re-sent on a new bar, a new     |
//| symbol or every 10 s; otherwise only the live price goes out.     |
//+------------------------------------------------------------------+
string ChartJson()
  {
   // Without this, MT4 hands an EA stale candles of other symbols (seen live: minutes behind).
   RefreshRates();
   string sym = "";
   double most = 0.0;
   for(int i = OrdersTotal() - 1; i >= 0; i--)
     {
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES) || OrderType() > OP_SELL)
         continue;
      if(OrderLots() > most)
        {
         most = OrderLots();
         sym = OrderSymbol();
        }
     }
   if(sym == "") sym = (InpChartSymbol != "") ? InpChartSymbol : g_lastSym;
   if(sym == "") sym = Symbol();
   double bid = MarketInfo(sym, MODE_BID), ask = MarketInfo(sym, MODE_ASK);
   if(bid <= 0.0)
      return("null");
   int digits = (int)MarketInfo(sym, MODE_DIGITS);
   int tf = (InpChartTf > 0) ? InpChartTf : PERIOD_M5;
   datetime bar0 = iTime(sym, tf, 0);
   string tfName = (tf < 60) ? "M" + IntegerToString(tf) : (tf < 1440) ? "H" + IntegerToString(tf / 60) : "D1";
   string json = "{\"symbol\":" + JStr(sym) + ",\"tf\":" + JStr(tfName)
      + ",\"digits\":" + IntegerToString(digits) + ",\"bid\":" + JNum(bid, digits) + ",\"ask\":" + JNum(ask, digits)
      + ",\"gmt_offset\":" + IntegerToString(g_serverOffset);
   double tickSize = MarketInfo(sym, MODE_TICKSIZE);
   json += ",\"tick_value\":" + JNum(MarketInfo(sym, MODE_TICKVALUE), 6) + ",\"tick_size\":" + JNum(tickSize, 8)
      + ",\"server_time\":" + IntegerToString((long)TimeCurrent())
      + ",\"day\":[" + JNum(iHigh(sym, PERIOD_D1, 1), digits) + "," + JNum(iLow(sym, PERIOD_D1, 1), digits)
      + "," + JNum(iClose(sym, PERIOD_D1, 1), digits) + "]"
      + ",\"range\":[" + JNum(iHigh(sym, PERIOD_D1, 0), digits) + "," + JNum(iLow(sym, PERIOD_D1, 0), digits) + "]"
      + ",\"atr\":" + JNum(iATR(sym, PERIOD_D1, 14, 1), digits)
      + ",\"stop_out\":" + IntegerToString(AccountStopoutLevel())
      + ",\"so_mode\":" + IntegerToString(AccountStopoutMode());
   bool newBars = (sym != g_chartSym || bar0 != g_chartBar || GetTickCount() - g_chartAt >= 30000);
   if(newBars || OrdersHistoryTotal() != g_closedCount)
     {
      // closed orders of this symbol inside the chart window, newest first (markers on the chart)
      int shown = (int)MathMin(InpChartBars, 200);
      datetime since = iTime(sym, tf, shown - 1);
      string list = "";
      int m = 0;
      for(int h = OrdersHistoryTotal() - 1; h >= 0 && m < 60; h--)
        {
         if(!OrderSelect(h, SELECT_BY_POS, MODE_HISTORY) || OrderType() > OP_SELL || OrderSymbol() != sym
            || OrderCloseTime() < since)
            continue;
         list += (m > 0 ? "," : "") + "[" + IntegerToString((long)OrderCloseTime()) + "," + JNum(OrderClosePrice(), digits)
            + "," + IntegerToString(OrderType()) + "," + JNum(OrderLots(), 2)
            + "," + JNum(OrderProfit() + OrderSwap() + OrderCommission(), 2) + "]";
         m++;
        }
      g_closedJson  = "[" + list + "]";
      g_closedCount = OrdersHistoryTotal();
     }
   json += ",\"closed\":" + g_closedJson;
   if(newBars)
     {
      int n = (int)MathMin(MathMin(InpChartBars, 200) + 19, iBars(sym, tf));
      if(n >= 2 && bar0 > 0)
        {
         string bars = "";
         for(int k = n - 1; k >= 0; k--)
            bars += (k < n - 1 ? "," : "") + "[" + IntegerToString((long)iTime(sym, tf, k))
               + "," + JNum(iOpen(sym, tf, k), digits) + "," + JNum(iHigh(sym, tf, k), digits)
               + "," + JNum(iLow(sym, tf, k), digits) + "," + JNum(iClose(sym, tf, k), digits) + "]";
         json += ",\"bars\":[" + bars + "]";
         g_chartSym = sym;
         g_chartBar = bar0;
         g_chartAt  = GetTickCount();
        }
     }
   json += ObjectsJson(sym, tf, (datetime)iTime(sym, tf, (int)MathMin(MathMin(InpChartBars, 200), iBars(sym, tf)) - 1));
   return(json + "}");
  }

//+------------------------------------------------------------------+
//| Lines, texts and arrows on the chart of `sym` (e.g. drawn by the  |
//| trading EA), so the Pi can draw them too. READ-ONLY: only Object- |
//| Get* calls, nothing on any chart is created, changed or removed.  |
//+------------------------------------------------------------------+
string Col(long c) { return(IntegerToString(c == CLR_NONE ? -1 : c)); }

string ObjectsJson(string sym, int tf, datetime since)
  {
   // the chart of this symbol with the most objects (normally the one the trading EA runs on)
   long best = -1;
   int most = -1;
   for(long id = ChartFirst(); id >= 0; id = ChartNext(id))
     {
      if(ChartSymbol(id) != sym)
         continue;
      int n = ObjectsTotal(id, 0, -1);
      if(n > most || (n == most && ChartPeriod(id) == tf))
        {
         most = n;
         best = id;
        }
     }
   g_objInfo = "\"obj_charts\":" + IntegerToString(best >= 0) + ",\"obj_total\":" + IntegerToString(most);
   if(best < 0)
      return("");
   string items = "", labels = "";
   int count = 0;
   for(int i = 0; i < most && StringLen(items) + StringLen(labels) < 28000; i++)
     {
      string nm = ObjectName(best, i, 0, -1);
      if(nm == "")
         continue;
      long frames = ObjectGetInteger(best, nm, OBJPROP_TIMEFRAMES);   // 0 when MT4 does not say
      if(frames != 0 && (frames & OBJ_PERIOD_M1) == 0 && frames != OBJ_ALL_PERIODS)
         continue;
      int type = (int)ObjectGetInteger(best, nm, OBJPROP_TYPE);
      long colour = ObjectGetInteger(best, nm, OBJPROP_COLOR);
      string text = JStr(ObjectGetString(best, nm, OBJPROP_TEXT));
      datetime t1 = (datetime)ObjectGetInteger(best, nm, OBJPROP_TIME, 0);
      datetime t2 = (datetime)ObjectGetInteger(best, nm, OBJPROP_TIME, 1);
      double p1 = ObjectGetDouble(best, nm, OBJPROP_PRICE, 0), p2 = ObjectGetDouble(best, nm, OBJPROP_PRICE, 1);
      int digits = (int)MarketInfo(sym, MODE_DIGITS);
      string it = "";
      if(type == OBJ_HLINE)
         it = "[\"h\"," + JNum(p1, digits) + "," + Col(colour) + "," + IntegerToString(ObjectGetInteger(best, nm, OBJPROP_STYLE)) + "," + text + "]";
      else if(type == OBJ_VLINE && t1 >= since)
         it = "[\"v\"," + IntegerToString((long)t1) + "," + Col(colour) + "]";
      else if(type == OBJ_TREND && MathMax(t1, t2) >= since)
         it = "[\"t\"," + IntegerToString((long)t1) + "," + JNum(p1, digits) + "," + IntegerToString((long)t2) + "," + JNum(p2, digits)
            + "," + Col(colour) + "," + IntegerToString(ObjectGetInteger(best, nm, OBJPROP_STYLE))
            + "," + IntegerToString(ObjectGetInteger(best, nm, OBJPROP_RAY_RIGHT)) + "]";
      else if(type == OBJ_RECTANGLE && MathMax(t1, t2) >= since)
         it = "[\"r\"," + IntegerToString((long)t1) + "," + JNum(p1, digits) + "," + IntegerToString((long)t2) + "," + JNum(p2, digits)
            + "," + Col(colour) + "]";
      else if(type == OBJ_TEXT && t1 >= since)
         it = "[\"x\"," + IntegerToString((long)t1) + "," + JNum(p1, digits) + "," + text + "," + Col(colour)
            + "," + IntegerToString(ObjectGetInteger(best, nm, OBJPROP_ANCHOR)) + "]";
      else if((type == OBJ_ARROW || type == OBJ_ARROW_UP || type == OBJ_ARROW_DOWN || type == OBJ_ARROW_BUY
               || type == OBJ_ARROW_SELL) && t1 >= since)
        {
         int code = (int)ObjectGetInteger(best, nm, OBJPROP_ARROWCODE);
         if(type == OBJ_ARROW_UP || type == OBJ_ARROW_BUY)    code = 233;
         if(type == OBJ_ARROW_DOWN || type == OBJ_ARROW_SELL) code = 234;
         it = "[\"a\"," + IntegerToString((long)t1) + "," + JNum(p1, digits) + "," + IntegerToString(code) + "," + Col(colour) + "]";
        }
      else if(type == OBJ_LABEL || type == OBJ_BUTTON || type == OBJ_EDIT)
        {
         string tx = ObjectGetString(best, nm, OBJPROP_TEXT);
         StringTrimLeft(tx);
         StringTrimRight(tx);
         if(tx != "")
            labels += (labels == "" ? "" : ",") + "[" + IntegerToString(ObjectGetInteger(best, nm, OBJPROP_XDISTANCE))
               + "," + IntegerToString(ObjectGetInteger(best, nm, OBJPROP_YDISTANCE))
               + "," + IntegerToString(ObjectGetInteger(best, nm, OBJPROP_CORNER)) + "," + JStr(tx) + "," + Col(colour) + "]";
         continue;
        }
      if(it == "")
         continue;
      items += (count > 0 ? "," : "") + it;
      count++;
     }
   g_objInfo += ",\"obj_sent\":" + IntegerToString(count) + ",\"obj_bytes\":" + IntegerToString(StringLen(items) + StringLen(labels));
   string all = ",\"objects\":[" + items + "],\"labels\":[" + labels + "]";
   if(all == g_objJson && GetTickCount() - g_objAt < 60000)
      return("");                                  // unchanged: the Pi keeps the last ones
   g_objJson = all;
   g_objAt   = GetTickCount();
   return(all);
  }

//+------------------------------------------------------------------+
string BuildJson()
  {
   double margin = AccountMargin();
   double equity = AccountEquity();
   double marginLevel = (margin > 0.0) ? equity / margin * 100.0 : 0.0;

   string acc = "{"
      + "\"login\":"        + IntegerToString(AccountNumber())
      + ",\"name\":"        + JStr(AccountName())
      + ",\"server\":"      + JStr(AccountServer())
      + ",\"company\":"     + JStr(AccountCompany())
      + ",\"currency\":"    + JStr(AccountCurrency())
      + ",\"leverage\":"    + IntegerToString(AccountLeverage())
      + ",\"balance\":"     + JNum(AccountBalance(), 2)
      + ",\"equity\":"      + JNum(equity, 2)
      + ",\"margin\":"      + JNum(margin, 2)
      + ",\"free_margin\":" + JNum(AccountFreeMargin(), 2)
      + ",\"margin_level\":"+ JNum(marginLevel, 2)
      + ",\"profit\":"      + JNum(AccountProfit(), 2)
      + "}";

   // Only things this EA can verify about the terminal itself.
   string term = "{"
      + "\"connected\":"      + JBool(IsConnected())
      + ",\"trade_allowed\":" + JBool((bool)TerminalInfoInteger(TERMINAL_TRADE_ALLOWED))
      + ",\"build\":"         + IntegerToString(TerminalInfoInteger(TERMINAL_BUILD))
      + "}";

   string orders = "";
   int count = 0, capyOrders = 0;
   double capyProfit = 0.0;
   int total = OrdersTotal();
   for(int i = 0; i < total; i++)
     {
      if(!OrderSelect(i, SELECT_BY_POS, MODE_TRADES))
         continue;
      double p = OrderProfit() + OrderSwap() + OrderCommission();
      if(InpCapybaraMagic >= 0 && OrderMagicNumber() == InpCapybaraMagic)
        {
         capyOrders++;
         capyProfit += p;
        }
      if(count >= InpMaxOrders)
         continue;
      int digits = (int)MarketInfo(OrderSymbol(), MODE_DIGITS);
      if(count > 0) orders += ",";
      orders += "{"
         + "\"ticket\":"      + IntegerToString(OrderTicket())
         + ",\"symbol\":"     + JStr(OrderSymbol())
         + ",\"type\":"       + IntegerToString(OrderType())
         + ",\"lots\":"       + JNum(OrderLots(), 2)
         + ",\"open_price\":" + JNum(OrderOpenPrice(), digits)
         + ",\"sl\":"         + JNum(OrderStopLoss(), digits)
         + ",\"tp\":"         + JNum(OrderTakeProfit(), digits)
         + ",\"profit\":"     + JNum(p, 2)
         + ",\"magic\":"      + IntegerToString(OrderMagicNumber())
         + ",\"open_time\":"  + IntegerToString((long)OrderOpenTime())
         + "}";
      count++;
     }

   // Capybara status is ALWAYS "UNVERIFIED": MT4 offers no reliable API to
   // see whether another EA on another chart is running. Magic-number order
   // counts are evidence of past activity, not proof that it is running now.
   string capy = "{"
      + "\"status\":\"UNVERIFIED\""
      + ",\"magic_filter\":" + IntegerToString(InpCapybaraMagic)
      + ",\"magic_orders\":" + IntegerToString(capyOrders)
      + ",\"magic_profit\":" + JNum(capyProfit, 2)
      + "}";

   string mon = "{"
      + "\"version\":\"1.45\""
      + ",\"interval\":" + IntegerToString((int)MathCeil(InpFastMs / 1000.0))
      + ",\"orders_total\":" + IntegerToString(total)
      + ",\"stats_magic\":" + IntegerToString(InpStatsMagic)
      + (g_objInfo != "" ? "," + g_objInfo : "")
      + "}";

   return("{"
      + "\"v\":1"
      + ",\"sent_at\":"     + IntegerToString((long)TimeGMT())
      + ",\"server_time\":" + IntegerToString((long)TimeCurrent())
      + ",\"monitor\":"     + mon
      + ",\"account\":"     + acc
      + ",\"terminal\":"    + term
      + ",\"capybara\":"    + capy
      + ",\"today\":"       + TodayJson()
      + ",\"chart\":"       + ChartJson()
      + ",\"orders\":["     + orders + "]"
      + "}");
  }

//+------------------------------------------------------------------+
void SendSnapshot()
  {
   g_lastOrders  = OrdersTotal();
   g_lastBalance = AccountBalance();
   g_lastSend    = GetTickCount();
   string json = BuildJson();

   char data[];
   char result[];
   string resultHeaders;
   int len = StringToCharArray(json, data, 0, WHOLE_ARRAY, CP_UTF8);
   if(len > 0)
      ArrayResize(data, len - 1);   // drop the trailing '\0'

   string headers = "Content-Type: application/json\r\n"
                    + "X-API-Key: " + g_apiKey + "\r\n";

   ResetLastError();
   int status = WebRequest("POST", InpUrl, headers, InpTimeoutMs, data, result, resultHeaders);

   if(status == -1)
     {
      int err = GetLastError();
      if(err == 4060 && !g_warnedUrl)
        {
         Alert("MonitorEA: add the Pi URL to Tools > Options > Expert Advisors > Allow WebRequest");
         g_warnedUrl = true;
        }
      LogFailure("WebRequest failed, err=" + IntegerToString(err));
      return;
     }
   if(status != 200)
     {
      LogFailure("HTTP " + IntegerToString(status) + ": " + CharArrayToString(result));
      return;
     }
   if(g_failStreak > 0)
      Print("MonitorEA: connection to Pi restored after ", g_failStreak, " failures");
   g_failStreak = 0;
  }

//+------------------------------------------------------------------+
void LogFailure(string msg)
  {
   g_failStreak++;
   // Log 1st failure, then every 12th, so the journal is not flooded.
   if(g_failStreak == 1 || g_failStreak % 12 == 0)
      Print("MonitorEA: ", msg, " (streak ", g_failStreak, ")");
  }
//+------------------------------------------------------------------+
