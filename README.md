# Trade Signal Assistant

A decision-support desk for trading and investing. It **tells you what to do and why. It never places orders**, and
it needs **no paid or external market-data API**: prices come from whatever trading site you already have open (via
the Chrome extension) or from CSV files you import.

Two modes, switched at the top of the dashboard:

- **Trading**: multi-timeframe SMC/ICT trade plans with RSI, EMA, volume and order-book confirmation, position
  sizing from your account and risk appetite, a risk desk that enforces your rules, and journals for you and for the model.
- **Investing**: fundamental analysis of stocks you enter. It covers 10-year history, quality checks, Piotroski F-score,
  Altman Z, a DCF + Graham valuation and a margin-of-safety verdict (INVEST / ACCUMULATE / WATCHLIST / HOLD / WATCH / AVOID).

```
 Any trading site ──► Chrome extension ──► Python backend (FastAPI + SQLite) ──► Angular dashboard
   price, volume,      • candles 1×/s         • resample 1m→1D, SMC/ICT, MTF      • Trading: plan, charts, order
   order book          • in-page plan panel   • trade plan + confluence score       flow, backtest, account, journal
                       • alerts               • sizing, risk desk, journals      • Investing: stock list, verdict,
 CSV (OHLCV / annual financials) ───────────► • fundamentals + valuation           valuation, history charts
```

| Folder | What | Tech |
|---|---|---|
| `extension/` | Reads price / volume / order book from any site, floating plan panel, sends data to the backend | Chrome MV3, plain JS |
| `backend/` | API, storage, analysis engines, tests | Python 3.11+, FastAPI, SQLite |
| `frontend/` | Dashboard | Angular 22 (standalone, signals, zoneless) |

## Run it

**1. Backend** (port 8000)
```powershell
cd backend
python -m venv .venv
.venv\Scripts\pip install -r requirements.txt     # includes tzdata, needed on Windows for kill-zone times
.venv\Scripts\uvicorn app.main:app --port 8000
```
If you ran an older version, run the `pip install` line again and **restart the backend** so the new routes load (the
existing `data\signals.db` is migrated automatically). Optional demo data: `.venv\Scripts\python scripts\seed_demo.py`.

**Keys and settings live in `backend\.env`** (git-ignored; `backend\.env.example` documents every key). Restart the
backend after editing it. Real environment variables override `.env`.

| Key | Needed for | Default |
|---|---|---|
| `TSA_FUNDAMENTALS_PROVIDER` | Fetching fundamentals by symbol (`yfinance`) | `yfinance` |
| `SEC_USER_AGENT` | SEC EDGAR asks tools to identify themselves, e.g. `YourName you@example.com` | generic tool name |
| `UPSTOX_ACCESS_TOKEN` | Optional. Upstox history works without it | empty |
| `DHAN_CLIENT_ID`, `DHAN_ACCESS_TOKEN` | Dhan history (required). Token from web.dhan.co → *Access DhanHQ APIs* | empty |
| `MT5_PATH`, `MT5_LOGIN`, `MT5_PASSWORD`, `MT5_SERVER` | Optional. Empty = use the account the open MT5 terminal is logged in to | empty |
| `MT5_UTC_OFFSET_HOURS` | Only if automatic broker server-time detection is wrong | auto |
| `OANDA_API_TOKEN`, `OANDA_ENV` | OANDA history (`practice` or `live`) | empty, `practice` |
| `OKX_BASE_URL` | Only if www.okx.com is blocked where you are | www.okx.com |
| `TSA_AUTO_UPDATE` | `0` turns off all live feeds | `1` |
| `BINANCE_BASE_URL` | Only if api.binance.com is blocked where you are: `https://data-api.binance.vision` | api.binance.com |
| `TSA_CALENDAR_URL` | Economic calendar feed | Forex Factory weekly JSON |
| `TSA_DB` | Database file | `backend\data\signals.db` |

**2. Dashboard** (port 4300; `/api` is proxied to `localhost:8000`)
```powershell
cd frontend
npm install
npm start
```
Open http://localhost:4300

**3. Extension**
1. `chrome://extensions` → **Developer mode** → **Load unpacked** → select `extension/`.
2. Open your trading page and reload it. In the panel's **Settings** (click the extension icon to open the panel), check that the backend URL is `http://localhost:8000` and the dashboard URL is `http://localhost:4300`.
3. In the panel: **Pick price** → click the live price. Optional: **Add volume** (click the volume figure, cumulative
   or per-bar), and **Add order book** (click the bids list, then the asks list).
4. The panel leads with the **trade plan**: verdict, entry, stop-loss, target (TP1/TP2) and the **position size** from
   your account's risk rules, in units and, for gold / silver / FX pairs without a Setup, standard lots (100 oz,
   5,000 oz, 100,000 units). Set your balance, risk % and leverage on *Account & Risk*, and for broker lots the lot
   size / point value in the instrument's *Setup*. The quick indicator read is folded away: it changes every candle
   and is not a trade signal. Badge and desktop alerts follow the plan (a newly confirmed setup, or its end), never
   single candles.
5. Bad readings are filtered. A price far from the current one (another quote shown for a moment, the day's change
   such as "-17.09") is ignored unless it repeats on 3 readings in a row. The backend drops or clips candles that
   don't fit their neighbours, and rejects grossly wrong incoming ones. Syncs are sent in order, so a history reset
   can't be overtaken by a stray candle. Plans whose stop is more than 10× ATR (or 25 % of price) away are blocked as
   "levels look wrong".

To try it without a platform, open `extension/demo/demo.html` (simulated price, volume and order book). For `file://`
pages enable **Allow access to file URLs** on the extension's details page.

## Login

Turn login on before the app is reachable from anywhere but your own PC. Add to `backend/.env` and restart the backend:

```
TSA_USER=admin
TSA_PASSWORD=<a long password, 10+ characters>
TSA_JWT_SECRET=<output of: python -c "import secrets; print(secrets.token_urlsafe(48))">
```

With `TSA_PASSWORD` empty the app stays open, as before. Keep `.env` private: it holds the password in plain text (it is git-ignored; on a server, `chmod 600`).

- **Password:** compared in constant time on the server.
- **Sessions:** JWTs (HS256) with `sub`, `iat`, `nbf`, `exp`, `jti`, `iss` and `aud` claims; only HS256 is accepted. They last `TSA_SESSION_DAYS` (default 7). The signing key mixes `TSA_JWT_SECRET` with the password, so a new password signs every device out. **Sign out** revokes that token.
- **Dashboard:** the token is an `HttpOnly`, `SameSite=Strict` cookie (`Secure` over HTTPS) that page scripts can't read. Every page goes to `/login` until you sign in, and an expired session sends you back there.
- **Extension:** the panel shows a **Sign in** card when the backend asks for it. Its token is kept in `chrome.storage.local` for that backend URL only and sent as `Authorization: Bearer`.
- **API:** every `/api` call except `/api/health` and `/api/auth/*` returns 401 without a session; `/docs` and `/openapi.json` are switched off.
- **Lockout:** after 8 wrong attempts in 15 minutes, sign-in is blocked for 5 minutes.
- **Headers:** every response also sends `X-Frame-Options: DENY`, `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`.

Forgot the password? It is in `backend/.env`; change it there and restart (every device is signed out).

## Getting history quickly

**Pages watched with the extension load their own history automatically.** The top-down engine needs about 5 days of
candles (30 closed 4H candles) before it can judge a setup, so when a page is short of history, or has gaps from when
the tab was closed, the backend works out the market from the page title and address and loads the missing candles in
the background: Binance then Yahoo for crypto; OANDA, your MT5 terminal, then Yahoo for gold, silver and forex; Upstox
for NIFTY / BANKNIFTY; Yahoo futures for US30 / NAS100 / S&P 500. A source is used only if its price is within 2 % of
the page's; the rest of the difference (spot vs futures, broker vs exchange) is measured on the candles both have and the
loaded candles are shifted by it, so levels line up with the page. Candles the page sent are never replaced. The panel
shows which source was used, or why none matched. Each chart page keeps its own history, even on sites that show every
market at the same spot. `TSA_BACKFILL=0` turns this off.

For instruments you analyse on the dashboard without the extension, **load history first** (Instruments page → *Load price history*):

| Source | Markets | Key | Depth (examples) | Symbol examples |
|---|---|---|---|---|
| Yahoo Finance | Global stocks, indices, FX, crypto | none | 1m: 7 days · 5–30m: 60 days · 1h: 2 years · 1D: 10 years | `INFY.NS`, `^NSEI`, `AAPL`, `EURUSD=X` |
| Binance | Crypto | none | 1m: 60 days · 15m: 2 years | `BTCUSDT`, `ETHUSDT` |
| Upstox | NSE / BSE / MCX | none (token optional) | minute data from 2022 · daily 10 years | `INFY`, `BSE:INFY`, `NIFTY 50` |
| Dhan | NSE / BSE / MCX | `DHAN_CLIENT_ID` + `DHAN_ACCESS_TOKEN` | intraday 5 years · daily since listing | `INFY`, `BSE:INFY`, `NIFTY` |
| **MetaTrader 5** | Forex, metals, indices, crypto CFDs at **Exness, Vantage, IC Markets, Pepperstone, XM** or any MT5 broker | your logged-in MT5 terminal | as many bars as the terminal holds | exactly as in Market Watch: `EURUSDm` (Exness), `XAUUSD`, `US30`, `BTCUSD` |
| OANDA | Forex, metals, index CFDs | `OANDA_API_TOKEN` (free practice account) | years | `EUR_USD`, `EURUSD`, `XAU_USD` |
| Bybit | Crypto perpetuals and spot | none | 1m: 60 days · 15m: 2 years | `BTCUSDT`, `spot:ETHUSDT` |
| OKX | Crypto | none | 1m: 7 days · 1h: 2 years | `BTC-USDT`, `ETH-USDT-SWAP` |
| Coinbase | Crypto | none | 1m: 14 days · 1h: 5 years | `BTC-USD` |
| Kraken | Crypto | none | last 720 candles only | `XBTUSD` |

Loading the same symbol and timeframe again adds to the existing instrument. Contract details are filled in from the
source when available. MT5 gives exact lot step, minimum lot, point value in your account currency and the current
spread, so forex/CFD sizing is in **lots** and matches your broker. Set your account's **leverage** on *Account & Risk*,
or the margin cap will limit position size.

### Live charts

With **Keep it live** ticked (default), the instrument becomes a live feed. New candles are pulled as each one closes,
the plan is rebuilt, and while a chart is open the **forming candle updates in real time** (● LIVE next to the price).
Each source is polled only as fast as it allows: MT5 every second, exchanges and OANDA every 2–3 s, Upstox/Dhan 4–5 s,
Yahoo 10 s. Instruments watched through the extension are live too; the extension sends its forming candle every second.
Turn a feed off in the instrument's *Setup* tab.

### MetaTrader 5 (Exness, Vantage and other forex/CFD brokers)

These brokers don't publish data APIs; their data comes through the MT5 terminal. On Windows:
1. Install MetaTrader 5 from your broker and log in (a demo account works).
2. `cd backend` then `.venv\Scripts\pip install MetaTrader5`, then restart the backend.
3. In *Load price history* choose **MetaTrader 5** and type the symbol exactly as it appears in Market Watch.

The app only reads prices and contract specs; it never sends orders. Keep the terminal running for live feeds.
Broker server time is converted to UTC automatically (Exness runs on UTC, Vantage on UTC+2/+3); set
`MT5_UTC_OFFSET_HOURS` in `.env` if needed. Web terminals (Exness Terminal, MT5 WebTrader) can also be watched with the
extension when the price is shown as page text; MT5 desktop is more reliable.

### CSV import

For anything else, import a CSV (Instruments page → *Import CSV*). Columns (header names are matched loosely; `,` `;` tab or `|` separated):

```
time,open,high,low,close,volume        # time = unix seconds/ms or ISO date-time; or separate date + time columns
```
Most platforms and TradingView (*Export chart data*) produce a compatible file. The candle interval is inferred.
Use the smallest timeframe you trade (e.g. 1m or 5m). Higher timeframes are built from it, and each timeframe needs about 30 candles.

## Trading mode: how a plan is built

**Top-down engine (default).** Each timeframe has one job, and all of them use closed candles only:

| Role | Default | What it decides |
|---|---|---|
| Bias | 4h | Which side to trade: structure + EMA trend. Neutral means no trade. With fewer than 30 closed 4h candles it reads 1h and says so. |
| Levels | 15m | Where to trade: price must tap a 15m order block / FVG in the bias direction, or sweep 15m liquidity or a key level (PDL/PDH, Asia range, PWL/PWH). Targets are the opposite 15m/4h liquidity. |
| Confirmation | 5m | A 5m CHoCH / BOS in the bias direction **after** that tap or sweep: the level held. |
| Entry | 1m | After the 5m break, a pullback (into the 5m FVG/OB, or a 1m counter-move) and a 1m break back in the bias direction. |

The panel shows this as a ladder (✓ done, … waiting, ○ not reached yet). While any rung is waiting the verdict is
WAIT, and you are not in a trade, so waiting on the 5m cannot cost you anything. Once you are in, the **exits run on
1m**, so a sudden reversal gets you out before the full stop:

* a 1m candle **closes** through the pullback low (longs) / high (shorts) the entry came from (at least 1 ATR from
  entry, so normal 1m noise doesn't trigger it). A wick alone does not count.
* a 1m **crash candle**: a candle of 2.5× ATR or more that closes against you.
* an opposite **5m CHoCH**.
* the hard stop, beyond the 15m tap/sweep extreme plus a hunt-proof buffer.

Any of these shows **EXIT NOW** on the dashboard and the extension (red badge and notification). The live forward test
applies the same exits to its shadow trades, so the Live test page measures them. Set the four timeframes, or switch
back to the *Classic* engine, in *Account → Manipulation guards & exits*. The Scanner (1h Yahoo data) and the Lab
always use the classic engine.

**Stop and targets (top-down).** By default the stop sits just beyond the **1m pullback swing** the entry came
from (*Stop placement: 1m pullback swing*), at least 1 ATR from entry, plus a buffer of 0.3 × the 5m ATR. That's
about a third of the risk of a stop beyond the 15m sweep, so a bigger position for the same money, but it gets hit
more often. The 15m extreme is still where the *idea* dies: after a 1m stop-out you can re-enter on a new trigger.
TP1 is the nearest liquidity (take partials). TP2 is the next **external** pool: the 15m range extreme, 4h
liquidity, or the previous day's / week's high or low. A choppy 5m lowers the score but no longer blocks
a setup (a sweep-and-reverse always looks choppy). Major FX pairs are never blocked as "thin" because a free 1m feed
gives one price per candle; you get a note to use a broker feed instead.

**Stop hunts on the short timeframes.** A tight 1m stop is exactly where the market likes to sweep: price wicks
through it, stops you out, then runs to the target the plan named. Three things handle this:

- *Stopped, but still valid* (panel and dashboard). After a stop-out the panel no longer just says "setup ended". As
  long as no 5m candle has *closed* beyond the 15m tap/sweep extreme, it says the 15m setup is still valid, that the
  stop was only a wick, and that you should re-enter only on a **new** 1m trigger with fresh size (no averaging down,
  no blind re-entry). If price then reaches TP1 it says so: *Stop hunt*. A desktop alert fires on the stop-out.
- *Three stop styles, tested live side by side.* Every top-down setup is shadow-traded three ways at the same moment:
  **1m swing** (the tight stop the panel shows today; a wick through it is a loss), **15m extreme with a close exit**
  (stop beyond the 15m extreme; cut early only when a 5m candle *closes* beyond it, so a wick-and-reclaim doesn't stop
  you; same money risk means a smaller position), and **limit + 15m extreme** (the same, entered on a limit in the
  5m FVG/OB instead of at market; it waits 30 entry candles and counts as *unfilled* if price leaves without it).
- *Hunted rate.* After every losing top-down shadow trade, price is watched for 20 more 5m candles. If it reaches TP1
  before a 5m candle closes beyond the 15m extreme, the loss is counted as **hunted**. The *Live test* page shows,
  per stop style: win rate, average R after costs, total R, drawdown, hunted (x of y losses) and the limit fill rate.

The panel keeps showing the 1m swing stop (the *Stop placement* setting is unchanged). Once each style has 30+ closed
live trades, switch only if another style beats it on average R and total R after costs; a lower hunted rate alone
isn't enough, because the wider stop also means a smaller position and smaller R per win.

**Stable signals (classic engine).** Plans run on closed candles of at least 5 minutes (*Plan timeframe at least*). Extension
1-minute candles are combined and the forming candle is ignored, so a plan can only change when a candle closes. A new
TAKE / CONSIDER must survive 2 candle closes (*Confirm a new setup over closes*) before it is shown; until then it
shows as *Forming 1/2*. Once shown, the setup and its levels are **locked**. The lock ends on the stop, the target, an
opposite CHoCH, an opposite TAKE, or 20 candles without either. A dip in score or one candle reading differently
does not end it; the panel shows that fresh read next to the locked setup. A plan also needs a higher-timeframe view:
with only base-timeframe data it says how many more candles are needed. Instruments without a fee in *Setup* are
charged a typical cost for their market (gold 0.006 %, silver 0.02 %, FX 0.005 %, crypto 0.075 %, Indian stocks
0.03 %, Indian indices 0.01 % per side) instead of the account default.

1. **Multi-timeframe read** (1m, 5m, 15m, 1h, 4h, 1D as far as your data allows): structure (BOS / CHoCH), EMA trend,
   RSI, relative volume, premium/discount per timeframe.
2. **SMC/ICT on the execution timeframe**: order blocks, fair-value gaps, liquidity (BSL/SSL, equal highs/lows),
   sweeps, the dealing range with OTE (62–79 %), and New York kill zones.
3. **ICT key levels**: previous day / week high and low (PDH/PDL, PWH/PWL), the Asian range (20:00–00:00 New York),
   the NY midnight open, the daily open (17:00 NY roll) and the London open. They are liquidity targets for TP1/TP2, a raid
   of PDL/PWL/Asia low (or the highs, for shorts) counts as a sweep, and they're drawn on the charts.
4. **Confluence checklist** (default weights: HTF bias 20, LTF structure 15, POI 15, zone 10, sweep 10, regime 10, OTE /
   RSI / EMA / volume / order flow / kill zone / NY-midnight-open side 5 each). The score is passed weight ÷ available
   weight. *Lab* can tune these weights (see below).
5. **Hard gates**: no trade if the higher timeframes disagree, there is no POI, sweep or OTE, R:R is below your minimum,
   the LTF breaks against the bias, or the market is choppy.
6. **Verdict**: **TAKE** (≥ 70) · **CONSIDER** (≥ 55) · **NO TRADE** · **WAIT**. Each plan gives the entry, a stop beyond
   the structure, targets at liquidity, and a management plan (take 50 % at TP1, move the stop to breakeven, trail, time stop).

**Sizing** (in the plan tab): it asks for your emotional state, conviction and upcoming news, then computes quantity from
your risk %, the stop distance, lot size, margin/leverage and fees. Set lot size and tick value per instrument in
*Setup*.

**Charts** use TradingView [Lightweight Charts](https://github.com/tradingview/lightweight-charts): candlesticks with
volume, EMAs, order-block/FVG boxes, structure and liquidity levels, and the plan's entry/stop/targets as price lines.
Scroll to zoom, drag to pan. Lightweight Charts is Apache-2.0 licensed; its attribution logo must stay visible.

**How a verdict is judged** (three layers, shown under the plan's levels):
1. **Reward/risk after costs.** The round-trip fee (the instrument's *Setup* fee %, otherwise the account default) is
   converted to R and subtracted before the minimum-R:R gate; TP1 is used only if it still clears the gate net of costs.
   The plan shows the costs in R and the net R:R, and warns when costs take 0.2R or more.
2. **Evidence.** A TAKE/CONSIDER is checked against graded history for its score band (55–70, 70–85, 85–100): this
   instrument's live plan journal if it has 20+ graded plans in the band, else all instruments with 30+. Only live
   results count; replayed history (the Lab) is never used as evidence. If that band has averaged below 0R, the verdict becomes NO TRADE. The
   journal keeps logging the engine's own verdict (shown as *Engine said …*), so a paused band keeps being measured
   and recovers when its results do. Until there is enough history the plan says how many graded setups it still needs.
3. **Headwinds.** A high-impact release within 2 h, market-context warnings (COT extremes, the dollar against the trade,
   high VIX), crypto flow warnings (crowded funding, CVD divergence, falling open interest) and volatility in the top 20 %
   each count once. Two or more turn a TAKE into a CONSIDER.

**Manipulation guards** (settings on *Account & Risk → Manipulation guards*). The SMC/ICT method already treats a
stop hunt as the setup (a sweep of sell-side liquidity before a long). These guards stop you from becoming the next
hunt's liquidity:
- **Hunt-proof stops**: the stop sits 0.3 ATR (or 3× the normal spread, whichever is larger) beyond the structure
  that invalidates the idea. It is then pushed past any pool of resting stops near it: equal lows/highs, swing
  liquidity, previous day/week extremes, the Asian range and round numbers (spacing scales with volatility: 0.005 on
  EURUSD 15m, 1000 on BTC). The stop only ever moves further out, R:R is judged on the wider stop, and the plan says
  what was avoided.
- **Spoofing filter** (crypto books): every wall is aged across snapshots. Walls count only after resting 30 s, and walls
  near price that vanish untouched are logged as pulled. The order-flow check uses the imbalance of proven walls, and
  2+ pulled walls on your side in 10 min fail it with a warning. A background sampler snapshots crypto instruments with
  live feeds every 15 s, so this works with no page open.
- **Spike guard**: a candle with log-volume z ≥ 4 and range ≥ 2.5 ATR, with no scheduled release for the instrument's
  currencies around it, blocks new setups for 10 candles (pump, liquidation cascade, thin book pushed). Wicks ≥ 3 ATR
  add a warning and count as a headwind.
- **Thin markets**: blocked when the median daily traded value is below 1M USD (crypto, US stocks) or ₹5 crore
  (Indian stocks), or when 25 %+ of recent candles never moved. It only applies where volume is real traded quantity
  (Yahoo, exchanges, Upstox, Dhan; not MT5 tick volume).
- **Live spread** (MT5 tick vs its per-bar spread history; OANDA bid/ask candles; order-book snapshots once 20 are
  collected): blocked while the spread is 2×+ normal, warned at 1.5×. FX/CFD plans also warn around the 17:00 New York
  rollover.
- **Gaps and circuits**: the plan measures how far session opens have jumped (90th percentile) and warns when that is
  bigger than your stop. *Size* then gives a gap-safe quantity for holding through a session break, and Friday
  sessions warn about the weekend gap. Indian stocks warn within 1 % of a 5/10/20 % price band and block at it (the
  stock's actual band isn't fetched; 2 % band stocks aren't recognised).
- The scanner and the Lab run the same guards. The Lab uses your stop buffer, so walk-forward results reflect it.

What it can't see: insider or operator activity, block deals, wash trading inside exchange volume, and spot-price
manipulation. Fixed risk per trade and the daily loss lock are what limit the damage there.

**Speed**: plans are cached per instrument for 30 s and rebuilt as soon as the candles, order book, order flow, account
or settings change, so dashboard polling doesn't re-run the engine. Higher timeframes are resampled from the recent
tail only, the SMC pass re-checks only zones that are still live, and New York session times are cached per hour.
On 20,000 one-minute candles a full plan build fell from about 260 ms to 155 ms; a cached plan costs nothing.

**Economic calendar** (*Calendar*): this week's releases from the free Forex Factory feed, refreshed at most hourly
(their feed blocks frequent polling). Each instrument watches the currencies in its symbol (EURUSD → EUR, USD; crypto
and Indian markets → USD, since Forex Factory has no INR events). Override per instrument in *Setup*. By default sizing
is **blocked from 30 min before to 15 min after a high-impact release** (change it on *Account & Risk*), and the plan
tab lists the next 24 hours of releases.

**Crypto order flow** (plan and *Order flow* tabs): for crypto instruments the app reads public Binance endpoints
(falling back to Bybit), with no keys. It shows the L2 book within ±0.5 % of price (imbalance and the largest walls),
CVD from taker-buy volume with price/CVD divergence, perpetual funding and open-interest change. These feed the order-flow
check and add warnings: crowded funding, CVD divergence, and open interest dropping during a move. Results are cached
for 15 s. Disable with `TSA_ORDERFLOW=0`.

**Market context** (*Markets*, and a card on each plan): daily DXY, VIX, the US 10-year yield, gold, the S&P 500 and
WTI from Yahoo, plus **CFTC Commitments of Traders** for 17 markets (large-speculator net position, weekly change, and
the 3-year COT index). The plan warns when your trade joins a crowded extreme (COT index ≥ 90 / ≤ 10), when the
dollar trend opposes your USD exposure, and when VIX ≥ 25 on long risk trades. Data is refreshed in the background
(markets every 30 min, COT every 12 h). Disable with `TSA_CONTEXT=0`.

**News reaction**: every calendar event the app sees is stored. The news card then shows how *this* instrument moved
15 min, 1 h and 4 h after each release type, in ATR multiples, and the typical 1-hour range next to upcoming releases.
History builds up from the day you start running the app. Forex Factory's free feed has no "actual" values, so the
beat/miss split only appears for events where you entered an actual. **Manual events** (*Calendar → Your own events*)
cover what Forex Factory doesn't (RBI policy, India CPI, budget, earnings) and get the same stand-aside window. Indian
instruments now watch **INR + USD**.

**Scanner** (*Scanner*): runs the full plan engine over a watchlist (up to 60 symbols, any data source) and lists the
TAKE / CONSIDER setups by score, with the reason the others failed. *Open* loads the symbol as a live instrument. It
comes with FX majors and gold, crypto, indices, and NIFTY large-caps watchlists, all editable. Each watchlist can set
its own cost % for the after-cost R:R gate (empty = account default); the R:R column's tooltip shows the cost in R.

**Live test** (*Live test*): the place to decide on stops and exits. Every time a candle closes on **live** data
(an imported or stale history never counts), the engine's setup is paper-traded under each stop buffer (0.1 / 0.2 /
0.3 / 0.5 ATR) with both exit styles: 8 variants. Each holds one shadow position per instrument, like a trader
following it. Entry is the open of the next candle (the fill you'd really get; if it gaps past the stop or target the
trade is void), fees come off every trade, and news blackouts and blown-out spreads are respected. The page shows each
variant's live win rate, average R after costs, total R and drawdown, overall and per instrument, plus open and
recently closed shadow trades. A variant is recommended for an instrument only when it and your current setup both
have 30+ closed live trades and it beats the current one on average and total R. Nothing is sent to a broker. Turn it
off on *Account & Risk* (or `TSA_FORWARD=0`). **Exit style** (*Account & Risk*): *Managed* (half at TP1, stop to
breakeven, rest to TP2, time stop) or *Single target*; the plan's management notes follow it.

**Adaptive learning** (*Live test*, toggle on *Account & Risk*): the model keeps learning from the live market only.
It re-learns the moment a live shadow trade closes, but changes behaviour only on strong evidence. Reacting to noise
makes a strategy worse, not better.
- *Stop buffer and exit style per instrument*: a variant takes over once it has 30+ closed live trades, a positive
  average R after costs and a 90 % probability of beating the one in use (difference in mean R, normal approximation,
  variance floored at 0.5R²). Switching back needs the same proof, so it doesn't flip-flop. Changing your own settings
  restarts learning from them. Plans show *Adaptive: using …* when a learned choice is in force.
- *Confluence weights*: a probe track paper-trades every setup that passes the hard gates, whatever its score, and
  records which checks passed. Learning only from trades the model already liked would just confirm its bias. After
  60+ closed probe trades, each check's live edge (average R when it passed minus when it failed, shrunk toward zero
  by sample size) scales its weight between 0.25× and 2× of your base weights. The page also shows live score
  calibration.
- Every change goes into a change log with its evidence. *Forget what was learned* starts over (shadow trades are
  kept). Turning adaptive learning off keeps collecting results while plans use your settings.

**Lab** (*Lab*, research only: past data can look better than live trading; decide from the Live test): walk-forward validation. It rebuilds the plan bar by bar on your stored history and charges each trade
its round-trip fee (the instrument's *Setup* fee %, otherwise the account default) plus slippage. It then splits
the setups into chronological folds, tunes weights on earlier folds and tests them on the next one. It reports
out-of-sample results before and after costs, score calibration (do higher scores really do better?), and each check's
standalone edge. It recommends tuned weights only with 30+ out-of-sample trades, positive expectancy after costs, and
improvement over the current weights. Applied weights are used everywhere (plans, scanner, backtests); *Reset* restores
the defaults. **Set realistic fees first**: the 0.05 % account default is a stock-broker fee, and on 15-minute FX it
alone costs about 0.7R per trade.
- **Stop-buffer study** (tick *Stop-buffer study*): rebuilds every plan with the stop 0.1 / 0.2 / 0.3 / 0.5 ATR beyond
  the invalidating structure and walk-forward tests which suits each instrument (folds are equal slices of calendar
  time, so every buffer is judged on the same market). It runs about 4× longer. Its verdict is research: confirm on the
  Live test, then set the buffer in the instrument's *Setup*.
- **Exits**: *Single target* grades each trade all-or-nothing at the plan's target. *Managed* grades it the way the
  plan's management notes say: half off at TP1 with the stop moved to breakeven, the rest to TP2, and a time stop when
  price hasn't got half-way to TP1 within 20 candles. Trailing behind swings isn't simulated, so managed results are
  slightly conservative on trending runs.

**Practice** (*Practice*): replay mode. You see a random past chart without the plan, call LONG / SHORT / no trade
(keys L / S / N), then the engine's plan and both outcomes are revealed. It keeps score of your R against the
engine's and how often you agree.

**Risk desk** (*Account & Risk*): daily loss lock, max trades per day, a cool-down after N losses in a row, drawdown
throttling (half risk at 5 %, quarter at 10 %), an open-risk cap and max open trades. Tilted states (FOMO, revenge, angry, tired,
bored) block sizing, and anxious or euphoric states halve it. The banner at the top shows the desk status.
- **Currency / asset exposure**: open trades are netted by risk per currency (long EURUSD + long GBPUSD = short USD
  twice; BTCUSDT = long BTC, short USD). A new trade that pushes one currency's net risk past *max net risk per currency*
  (default 2 %) is blocked; one that offsets exposure is noted.
- **Tilt detection** from behaviour, not self-report. A trade opened within 10 min of a losing close is a revenge
  trade; risk 1.3× above your typical risk right after a loss is a size-up; 3 trades in 60 min is overtrading; trades
  outside the kill zones (non-crypto) are also flagged. Points in 24 h: revenge 2, size-up 2, overtrading 1, off-session
  0.5. A score of 2+ halves risk and 4+ locks trading for 2 h. New trades are also blocked inside the revenge window, and
  raising risk % right after a loss is refused. All thresholds are editable.

**Journals**: *Journal* records your trades (emotion, plan adherence, mistakes) and shows what your edge actually is.
The model journal grades every plan the engine issued against what price did next, and *Backtest* replays history
causally. Trust a verdict band only after it has **30+ graded plans** with positive expectancy.
The **weekly review** (top of *Journal*, with ← → to move between weeks) breaks the week down by setup, session,
instrument and emotion. It lists every rule break (broke plan, engine said NO TRADE, revenge, size-up, overtrading,
traded around a high-impact release, traded while tilted, logged mistakes), compares clean trades with rule-breaking
ones, and names the one thing to fix next week.

### Indian stocks and stock options: intraday only

The Trading tab treats Indian markets as intraday (Account & Risk → *Indian markets intraday only*):

- **Timeframes:** 15m bias → 5m levels → 3m confirm → 1m entry, with candles starting at 9:15 IST. Crypto, metals
  and forex keep 4h / 15m / 5m / 1m. Both sets are editable.
- **Entry window:** new setups only 9:25–14:45 IST on market days. Outside it a setup is shown, but as NO TRADE.
- **15:15 exit:** setups, forward-test trades, the plan journal and terminal stock trades are all closed at 15:15.
  Nothing is carried overnight.
- **Today's limit:** each setup shows how far price realistically travels before 15:15 (1m ATR × √minutes left,
  capped by the average daily range). When TP1 or TP2 lies beyond it, the setup is still shown, with today's limit
  (exit near it or at 15:15) and the full targets marked as an overnight hold: your choice, with gap risk.
- **TP1 alert:** when TP1 trades you get a Telegram alert (take half, stop to breakeven). A trade that then comes
  back to the entry ends as *closed at breakeven*, not as a stop-out or a stop hunt.
- **Intraday checks (scored):** VWAP side, opening-range break, today's open, CPR, previous-day high/low in the way,
  strength vs NIFTY (BANKNIFTY for bank stocks), daily trend. New York session checks (kill zone, midnight open,
  Power of 3) are not used on the NSE.
- **Stock options:** ATM and one-ITM to buy, priced for the hours left before 15:15.
- **Benchmarks:** the stock scan keeps NIFTY and BANKNIFTY live, which the strength check needs.

Swing and long-term ideas belong to the Investing tab.

### Crypto, gold and forex watch

Like the NIFTY stock scan, the main 24-hour markets stay loaded as live 1m instruments while the backend runs, so
their setups are analysed and alerted (Telegram, the panel) without opening a chart (`marketwatch.py`, switch on
Account & Risk → *Watch crypto, gold and forex*):

| Market | Source |
|---|---|
| BTC, ETH | Binance (live) |
| EURUSD, GBPUSD, USDJPY | Yahoo (about a minute behind) |
| XAUUSD, XAGUSD | MT5 or OANDA, only when set in `backend/.env` |

Yahoo has no spot gold, only ~10-minute-delayed futures, which is too late (and at the wrong price) for 1m entries,
so gold and silver wait for MT5 or OANDA. Markets you already follow on a live 1m feed are not loaded twice.

## The panel: everything in one place

Clicking the extension icon opens or hides the panel on the page; there is no separate popup. Everything is shown open
in it (no collapsed sections): the plan with entry, stop-loss, target and how much to trade, **Why this call**, the indicator snapshot, then sign-in,
account, trade terminal, open trades, your results and settings. Sign-in, account, terminal and settings sit in an
extension page embedded in the panel, so what you type there (the password especially) can't be read by the trading
site's scripts. Nothing here places an order. The terminal is your account's mirror: the trades you enter there move
the balance.

Drag the title bar to move the panel. Drag its left, right or bottom edge, or a bottom corner (the grip at
bottom right), to resize it; the size is remembered, and double-clicking an edge resets it. The content scrolls inside.

1. **Accounts, one per currency**: **USD** for crypto, metals, forex and US markets, **INR** for Indian stocks,
   indices and options (each market's trades, size, margin and risk desk use its own account, so USD and INR P&L never
   mix; a forex pair quoted in another currency, e.g. EURJPY, is not converted). Each account has its own balance,
   leverage and risk %; the risk rules and the minimum R:R are shared. Enter each account's starting balance, currency,
   leverage, risk % per trade and minimum R:R. From then on the
   balance is live: every trade closed in the terminal adds its P&L after fees (deleting a closed trade entered by
   mistake takes it back out). Below it: **equity** (balance + open P&L), **margin used** and **free margin**
   (notional / leverage; a bought option blocks its full premium; a sold option the margin you give, else an estimate),
   **today's P&L**, and the risk desk's state. The risk desk (daily loss limit, max open trades, cool-down after
   losses, tilt, drawdown throttle, open-risk cap) counts terminal trades, so the safe size and the blockers on the
   panel follow what your account is actually doing. For the minimum R:R (at least 1:3; the default is 3). The
   engine then only issues setups whose final target pays at least that much **after fees and spread**. The nearer
   TP1 is used only if it clears the minimum by itself; otherwise the target is the first external liquidity pool
   (15m range extreme, 4h highs/lows, previous day/week high/low, or a chart pattern's measured move) that does.
2. **This page**: the setup on the open chart (top of the panel), with the **safe size** for your account: units / lots,
   the money at risk, and the widest stop your smallest tradable size allows. If the plan's stop is wider than that, the
   panel says the trade does not fit your account.
3. **Trade terminal**, for every market. *This chart*: BUY/SELL, entry, lots (or units), stop and target on the
   watched instrument (crypto, forex, metals, stocks, indices); *Use engine setup* fills in the plan. *Indian option*:
   symbol (NIFTY, BANKNIFTY, RELIANCE ...), strike, CE/PE, expiry (empty = nearest), premium entry, stop, target and
   lots; or press **I took this** on an option card in the India panel (entry at the live ask, the card's stop and
   T2). A trade that needs more than the free margin is refused, as a broker would. One that breaks a risk rule is
   still recorded (it mirrors what you did), with the rule it broke.
4. **Open trades**: live P&L in money and R, a stop→target bar and an **Exit** button. Chart trades use the page's
   live price and close when a candle reaches the stop or target (if one candle touches both, the stop is assumed).
   Option trades use the option's last traded price from its chain (the stored 3-minute snapshots plus a live read
   while the terminal is open), close at the stop / target on those prices, and at 15:15 IST unless *Close terminal
   option trades at 15:15* is off (Account & Risk). Between snapshots a brief touch of the stop can be missed.
5. **Journal and learning**: each trade stores the engine's verdict, score, checks and chart patterns at the moment you
   opened it, plus how far it went for you (MFE) and against you (MAE). Results are split into trades *with* the
   engine and *against* it, and **by setup** (top-down OB / FVG ..., index option sweep / breakout / market, stock
   option ...); the panel shows your record on the current setup next to the signal. **You vs the signal**: your fill
   against the signal's entry (in R), and once the forward test's shadow trade of the same setup closes, your R next
   to its R: the gap is execution (late entries, early manual exits), not the model. Results with rules kept vs
   broken are shown side by side. Closed chart trades feed the same weight learning as the live forward test, so the
   checks that actually preceded your winners gain weight; option trades feed the records and the comparison (the
   index-options read has no learned weights yet).

**Phone alerts (Telegram).** Every new setup and every exit can be sent to your phone by your own Telegram bot
(free). Set up: message @BotFather, `/newbot`, put the token in `backend/.env` as `TELEGRAM_BOT_TOKEN`, restart the
backend, send your bot any message, then **Account & Risk > Phone alerts > Link Telegram** and **Send test alert**.
A setup alert carries the direction, entry, stop, TP1 / TP2 and R:R, the size for your account (and any risk rule
blocking it), the checks that passed (why it should work) and the important ones that failed, the live evidence
(this score band's live win rate and average R, the filter model's probability, your own record on the setup) and
the warnings (news, spread ...). India calls carry the index plan, the ATM / ITM strikes with premiums, stop, targets
and lots, the suggested strike and why, and the votes for and against. Exits: target, stopped, exit now,
invalidated, stopped-but-still-valid, stop hunt. Each is sent once. Switches on Account & Risk: alerts on/off,
chart setups, India calls, CONSIDER setups too, exits. Alerts come only while the backend runs: chart setups for
instruments with a live feed (or a watched page), India calls from the NIFTY / BANKNIFTY chain poller during market
hours. Advice only: nothing is traded.

**NIFTY 50 + BANKNIFTY stock scan.** While the backend runs, every NIFTY 50 and NIFTY BANK stock (59 today; the
lists come from NSE's published constituent files each day, a built-in copy if NSE can't be reached) is kept as a
live instrument on 1m Upstox candles and gets the full top-down analysis, the setup lock and the forward test. It
polls each stock every 2 minutes, in market hours only (09:15-15:30 IST, weekdays), with one request each, well
inside Upstox's free limits; the first start loads about 25 days of 1m history per stock (a few minutes). A confirmed
setup is sent to Telegram with the stock option to buy (strike, premium zone, stop, targets, lots, why that strike).
Switch: Account & Risk > *Scan NIFTY 50 + BANKNIFTY stocks* (or `TSA_NSE_WATCH=0` in `.env`).

**Filter model (information only).** Next to each setup the panel shows a win probability from a small model
(`ml.py`, logistic regression, plain Python). It learns from the forward test's shadow trades: the probe track for
crypto, metals, forex and stocks (every setup that passed the hard gates, whatever its score) and the options forward
test for India. Inputs: which checks passed (the OI / VWAP / ... votes for India), score, reward : risk, session or
time of day, market, direction, and for India the entry style and strike. It needs 40 closed shadow trades before the
first fit. Each new shadow trade stores the probability the model gave it when it opened (from a model that had not
seen its outcome), and the Live test page compares, on those trades only, the rules alone with the setups the filter
rates at or above the average win rate and the ones it rates below. Until it has 30 such trades, and while it isn't
beating the rules, the panel says so. It never changes a verdict, a size or a gate.

**Chart patterns** are part of the plan. On the bias and levels timeframes the engine detects double tops/bottoms,
head & shoulders (and inverse), triangles, flags and range breakouts on volume. A confirmed pattern agreeing with the
trade (within 12 bars) scores a check, and its measured move can become the target. A confirmed pattern pointing the
other way blocks the trade.

## SMC / ICT concepts the engine uses

| Concept | Where it is used |
|---|---|
| Market structure: swings, BOS, CHoCH | 4h bias, 5m confirmation, 1m entry trigger |
| Order blocks, FVGs, **breaker blocks**, **inverse FVGs**, **BPRs**, **unicorns** (breaker + FVG) | 15m points of interest (POI) price must tap; 5m zones for the entry pullback |
| Consequent encroachment (50% of an FVG), stacked zones | "High-grade POI" check |
| Liquidity: swing highs/lows, equal highs/lows, sweeps, PDH/PDL, PWH/PWL, Asia and **London session** ranges | 15m sweep check, stop placement (stops go beyond pools), targets |
| **Inducement** (the first pullback swing taken on the way into the POI) | Inducement check |
| **Displacement** (large-bodied break or one that leaves an FVG) | Displacement check on the 5m break |
| Premium / discount, OTE 62–79% | Zone and OTE checks |
| Kill zones and **Silver Bullet** hours (03–04, 10–11, 14–15 NY) | Kill zone check |
| NY midnight open, **Power of 3 / Judas swing** | Midnight open and PO3 checks |
| **SMT divergence** (BTC↔ETH, gold↔silver, EUR/USD↔GBP/USD, NIFTY↔BANKNIFTY) | SMT check, when the partner market is also loaded as an instrument |
| **NDOG / NWOG** opening gaps | Targets (gap CE and far edge) |
| **Quasimodo (QM)** reversal | Chart patterns (with double tops, H&S, triangles, flags, breakouts) |

An opposite-side order block, breaker, unicorn, BPR or inverse FVG sitting between entry and TP1 adds a warning to
take partials before it. Every check has a weight that the adaptive layer tunes from graded live and paper trades.

**Why this call** (on-page panel): the exact reasons behind the verdict on screen.
- One line with the decision and the rule that produced it: TAKE = score ≥ 70 and no blockers; CONSIDER = 55–69;
  NO TRADE = a ⛔ blocker (it overrides any score) or a score below 55; WAIT = the step still missing.
- Every blocker, then the checks **for** the trade (with the points each earned), **against / missing** (points not
  earned), and **not counted** (no data, so they don't affect the score), then the warnings.
- If risk or track-record rules changed the engine's verdict (e.g. TAKE → CONSIDER), it says so.
- While a setup is locked, the reasons are the ones it **confirmed on** (saved with the setup), so they always match
  the call shown. The latest candle's own read is shown next to them.
- Before all four steps are done there is no score yet; the section shows the points collected so far.

**Approaching-level alert**: while the plan waits for price to reach its 15m level, the panel shows a banner, plays a
short chime and sends a desktop notification when price comes within half an ATR of the zone, and again when price
trades into it (wait for the confirmation break; the touch alone is not an entry). It re-arms after price moves 1 ATR
away. Sound and notifications follow the extension's notification setting.

The dashboard chart also draws breakers, inverse FVGs, BPRs, unicorns (nearest one per side) and the NDOG / NWOG gaps
(grey).

## Options (India)

*Options (India)* in the nav covers NIFTY, BANKNIFTY, FINNIFTY, MIDCPNIFTY, SENSEX, BANKEX and every NSE stock with
options. The **chart decides whether and which way**; the option chain, IV, theta and expiry decide **which contract**.

* **Underlying.** The index or stock is loaded as a normal live instrument (1m Upstox candles, no token needed), so it
  gets the full top-down plan (4h → 15m → 5m → 1m), the setup lock, and the live test. Chart patterns are read on
  closed 15m and 1h candles: double top / bottom, head & shoulders and inverse, ascending / descending / symmetrical
  triangles, flags, and range breakouts on volume. Only a pattern that has *closed* through its trigger line counts.
* **Option chain** from the **NSE website** (the public option chain, no account needed). If NSE refuses (it blocks
  automated traffic at times) and `UPSTOX_ACCESS_TOKEN` is set, Upstox is used instead. The page reads:
  * PCR (OI and volume), max pain, and the call and put **OI walls**.
  * Fresh writing near the money (put writing = support, call writing = resistance).
  * Build-up at the ATM strike (long / short build-up, short covering, long unwinding).
  * ATM IV, put/call skew, and the expected move priced by the ATM straddle.
* **IV.** Cheap / normal / expensive versus the underlying's realised volatility (IV ÷ realised), and IV rank once
  20 days of ATM IV are stored.
* **Theta & expiry.** A table of the contract's premium at every remaining session close and through expiry day
  (09:15 → 15:20) if price and IV stay put, so you can see decay accelerate. Notes cover slow decay with 5+ days left,
  accelerating decay at 2–4 days, expiry-day gamma, OTM options heading to zero, not holding bought OTM options past
  13:30 on expiry day, and the weekend theta on Friday. Expiries are taken as 15:30 IST, when trading stops.
* **The trade.**
  * With a TAKE/CONSIDER on the chart and normal or cheap IV, it suggests buying a ~0.6-delta (slightly in-the-money)
    option. With expensive IV or one day left, it suggests a **debit spread** instead: sell the strike at the chart
    target, or at the OI wall if that comes first.
  * The premium stop and target are the option's value when the *underlying* reaches the chart's stop and target,
    after the theta paid while waiting. Lots are sized to your per-trade risk.
  * Also shown: breakeven at expiry, theta in ₹ per lot per day, and max loss and max profit.
* **Checklist.**
  * The chart setup and premium reward/risk ≥ 1.5 after theta are required.
  * Also checked: patterns don't contradict, writers' positioning agrees, no OI wall before the target, IV suits the
    structure, enough time to expiry, and the fundamentals verdict for stock options (fetch the stock in Investing
    first). Index candles have no volume, so options volume stands in.
  * Two or more disagreements mean WAIT.

Lot sizes and expiries come from the Upstox instrument list (public). Advice only: no orders are placed.

### Intraday OI flow (option-chain snapshots)
During market hours (Mon–Fri 9:15–15:30 IST) the backend stores the option chain every 3 minutes for the nearest
expiry of NIFTY and BANKNIFTY (ATM ± 15 strikes; set `TSA_OI_SYMBOLS` to change the list, `TSA_OI_POLL=0` to turn
it off). Snapshots older than 10 days are deleted. From today's snapshots, `GET /api/options/{symbol}/flow` compares
now with 5, 15 and 30 minutes ago:

  * **Writing near the money:** put OI added minus call OI added at ATM ± 5 strikes (put writers = support = bullish).
  * **Wall shifts:** the biggest put-OI strike below price and call-OI strike above it, and whether they moved.
  * **PCR and ATM straddle trend,** and the build-up at ATM ± 2 strikes.
  * **Bias:** bull / bear / neutral, driven by the 5m and 15m windows (30m only confirms), with the reasons.
  * **Walled:** price boxed between a strong put wall and a strong call wall that aren't retreating, the box no wider
    than about three times one session's expected move (ATM straddle ÷ √days to expiry), and the straddle not rising.
    Buying CE or PE inside the box mostly pays time decay.

The options analysis adds "Intraday OI flow agrees" and "Price not walled" to its checklist. The flow needs a few
minutes of snapshots each morning before it has anything to say.

### Intraday index bias (NIFTY, BANKNIFTY …)
Index options are intraday trades on the index's own read, not the 4h-based plan used for crypto and forex.
`GET /api/options/{symbol}/bias` scores these checks on 1m–15m data (regular session 9:15–15:30 only):

| Check | Weight | Reads |
|---|---|---|
| Option writers (OI flow) | 20 | the 5/15/30-minute OI flow above |
| Futures vs VWAP | 15 | near-month futures price vs its VWAP (index candles have no volume) |
| Futures OI build-up | 12 | last 15 min: long / short build-up, short covering, long unwinding |
| Opening range | 12 | 5m close beyond the 9:15–9:30 high / low |
| 5m / 15m structure | 12 / 10 | BOS / CHoCH (SMC) |
| CPR | 8 | price above the CPR top / below the bottom (narrow CPR = trend day likely) |
| SMT vs partner index | 8 | NIFTY ↔ BANKNIFTY: one makes a new session high/low, the other doesn't |
| 3m momentum | 6 | EMA 9 / 21 |
| Previous day levels | 6 | above PDH / below PDL / side of PDC |
| India VIX | 5 | change vs yesterday's close (±3 %) |

Score = weighted votes over the checks that have data (−100…+100). BULLISH ≥ +30, BEARISH ≤ −30. It also gives an
index-level entry, a stop beyond the nearest level at least 0.6 ATR(5m) away, and targets at the next levels ≥ 1R and
≥ 2R. No new trades before 9:30 (opening range forming) or after 14:45; exit by 15:15. When price is walled the read
says so and no option buy is suggested. Futures, India VIX and the partner index come from Upstox public candles.

For index options the options analysis now uses this bias (not the top-down plan) for the direction and the levels
the premium entry / stop / target are priced from.

### Ranges, sweeps and the setup lock (India)
A read can be right about the direction and still lose at market: when the index is stuck in a range, the obvious
stops sit just beyond the range's low and high, and the market usually takes them before it moves.

  * **Range detection** (on the index's own 5m candles, not only the OI walls): 8+ closed 5m candles (40 min) within
    2.5 × the 5m ATR. For index options a slow grind inside that band counts as a range too: a bought option loses to
    theta while the index crawls. (The detector can also require back-and-forth, i.e. little net drift and the closes
    crossing the middle of the band, which is the right test where theta doesn't apply; the index read doesn't use it.)
    The panel and the Options page show the range and its state.
  * **Entry style** (*Account & Risk → India entry style*). **Market** (default, the original behaviour): enter at the
    current price whenever the read has a direction; inside a range you get a warning that the entry is exposed to the
    sweep. **Range**: inside a range there is no market entry. You get in one of two ways:
    - *Sweep:* price takes the range edge **against** the read (below the low for a long), a 5m candle closes back
      inside within 3 candles, then a 1m candle closes beyond the high (low) of the three before it, within 30 min.
      Entry at that close, stop beyond the sweep's wick, TP1 the far side of the range (partials), TP2 the next level
      beyond it (or a range's width), which must pay 1.5R+.
    - *Breakout:* two 5m closes beyond the edge **with** the read, then a retest of the edge (within an hour) that
      closes back outside it. Stop back inside the range, targets a range's width on.

    A setup seen more than 10 minutes after its trigger is a missed entry: it is not chased. A range that breaks
    against the read means no trade. Outside a range the market entry stands.
  * **The lock.** The read is rebuilt every refresh and a market entry is always "the current price", so without a
    lock a dip toward the stop just re-anchors the plan lower. Now, once a setup is confirmed (a market entry must hold
    its direction into the next 5m candle first: "forming"; a sweep / breakout is its own confirmation), its entry,
    stop, T1, T2 and suggested strike are fixed. The verdict reads **TRADE** for 5 minutes, then **HOLD**; the latest
    read is shown beside it but a dip in the score does not end it. It ends on the stop (after T1, the stop is the
    entry), T2, a 5m close back through the setup's structure (the sweep's wick / the broken edge), the read giving
    the opposite trade, 15:15, or two hours without T1, and the panel says which (with an alert).
  * **After a stop-out** on a sweep / breakout: *Stopped, but still valid* while no 5m candle has closed beyond the
    structure (re-enter only on a new trigger with fresh size), then *Stop hunt* if the index reaches T1 anyway.

### Strikes: ATM and ITM to buy, hedged spreads to sell
For index options `GET /api/options/{symbol}` returns a `menu` (shown as "Strikes" on the Options page):

  * **Buy:** the ATM and the one-strike-ITM option on the bias side (CE when bullish, PE when bearish). Each is priced
    at the index plan's levels with Black-Scholes and the strike's own IV (anchored to its market price): the premium
    zone to buy at when the index is at the entry, the premium stop (index at the stop), T1 / T2 (index at its targets,
    after the theta paid while waiting), R:R on premium, lots for your per-trade risk, cost per lot, theta per lot per
    hour, and a liquidity check (bid-ask ≤ 2.5 % of the premium, some volume / OI).
    The suggested one is ITM on expiry day, when IV is expensive or when ATM is illiquid; otherwise whichever pays more
    on premium to T2.
  * **Sell (always hedged, defined risk):** when price is **walled**, a bear call spread at the call wall and a bull put
    spread at the put wall (together an iron condor); the verdict becomes "SELL (walled)" and nothing is bought.
    With a direction, the selling version of the same view: a bull put spread below the stop (bullish) or a bear call
    spread above it (bearish). Each shows the credit, max loss, the index level that stops it, the loss there, and how
    much decays by 15:15 after the bid-ask cost (which is small far from expiry; it says so).
  * Outside trade hours the menu is still built from the latest read and marked **preview**; the verdict stays NO TRADE.

### India mode in the extension panel
On a NIFTY / BANKNIFTY / FINNIFTY / MIDCPNIFTY / SENSEX / BANKEX chart (any site: TradingView's free chart works well,
as do Kite and Upstox) the panel detects the index from the site label, page title or URL and switches to
**India options**:

  * The verdict (TRADE / HOLD / WAIT / NO TRADE / SELL (walled), "preview" outside trade hours) and the headline;
    a locked setup with its minutes and R so far, or "stopped, but still valid"; the range and the entry style.
  * The ATM and ITM buy cards (premium zone, stop, T1 / T2, R:R, lots, theta per hour) with the suggested one
    highlighted, and the hedged spreads to sell.
  * Index bias and OI-flow state, WALLED with the two walls when price is boxed.
  * "Why": every bias check with its vote and weight, then the option checklist.
  * Key levels: PDH / PDL / PDC, CPR, the opening range, the futures VWAP and the call / put walls. If the
    page shows the futures (e.g. TradingView `NIFTY1!`) instead of the index, the levels are shifted by the basis.
  * Chips to force an index or turn India mode off for the site. It refreshes every 30 s and notifies once when a new
    TRADE or SELL (walled) call appears. The generic crypto / forex plan is still there, collapsed, below.

### Forward test of the index-options read (live, real premiums)
After each chain snapshot during market hours the backend runs the options read for NIFTY and BANKNIFTY. A live
TRADE records **both** the ATM and the ITM card as shadow trades (so the two can be compared, ★ = the suggested one);
a SELL (walled) records each hedged spread.

  * Exits follow the card, on the index's 1m candles: stop at the index stop; half off at T1 and the rest's stop moves
    to the index entry; the rest at T2; everything out by 15:15. A candle touching both stop and target counts as the
    stop. Spreads exit on a 5m close beyond their stop level, else at 15:15.
  * Prices are real: entry = the ask at the signal (spreads: short bid − long ask); exits = the option's last traded
    price in the first snapshot at or after the exit (≤ 7 min later). Only a strike missing from the snapshot is priced
    with Black-Scholes, and the trade is marked "model price".
  * **Entry styles:** every read is recorded as *market* (enter now) and as *range* (sweep / breakout retest, else
    market) whenever each would trade, whichever style your panel uses, one running set per style per index. Range
    trades also exit on a 5m close back through their structure. **Hunted** counts bought options stopped at their
    stop after which the index still reached T1 the same day (before a 5m close beyond the structure). The Options
    page shows both styles side by side: switch the panel to *Range* only if it beats *Market* on average R and ₹ per
    lot after 30+ closed trades each.
  * `GET /api/options/forward` (and the Options page's "Forward test" card): win rate, average / total R and ₹ per lot,
    overall, for the suggested strike only, and per index × buy ATM / buy ITM / walled spreads; the last trades.
    `DELETE /api/options/forward` clears it. `TSA_OPT_FORWARD=0` turns recording off.

## Investing mode

Add a stock in one of these ways:
- **Fetch by symbol** (`INFY.NS`, `RELIANCE.BO`, `AAPL`). *Auto* uses **SEC EDGAR** for US tickers (10–15 years of
  audited 10-K figures, with stock splits restated) and **Yahoo Finance** for everything else (about 4 years). When a
  company reports in a different currency from its share price (Infosys reports in USD, trades in INR), statements are
  converted at today's rate and the stock page says so.
- **Screener.in Excel** (Indian stocks, 10 years). On screener.in open the company → *Export to Excel*, then upload the
  file. Amounts stay in Rs crore. Capex is estimated from the change in net block + CWIP + depreciation.
- **CSV** (works offline). Download the template from the page. Use one row per fiscal year, 5–10 years. Required columns:
  `year, revenue, net_income, equity, shares_outstanding`. Optional columns (more checks run when present):
  `operating_income, eps, interest_expense, depreciation, operating_cash_flow, capex, dividends_paid, total_assets,
  total_liabilities, current_assets, current_liabilities, total_debt, cash, retained_earnings`. Use the same units
  throughout. You can add a price-history CSV (`date, close`), and tick *Bank/NBFC/insurer* to skip the debt and liquidity tests.

Yahoo data is unofficial and sometimes incomplete; check key numbers against the annual report. Banks, NBFCs and
insurers are judged on ROE ≥ 12 % and ROA ≥ 1 % and valued on justified P/B; the debt, liquidity, cash-flow and
Piotroski tests are skipped because they don't apply to lenders.

Each stock page also has:
- a **DCF sensitivity grid** (discount rate ±2 % × growth ±4 %), with cells green when they're 25 %+ above the price;
- **Peers**: enter peer symbols (or it uses your saved stocks in the same sector) to compare P/E, P/B, EV/EBITDA, ROE,
  margins, growth, leverage and yield against the peer median;
- **Quarterly trend** from Yahoo (only the last ~5 quarters, in the reporting currency): revenue and profit YoY/QoQ
  and operating margin;
- **Ownership**: insider/promoter and institutional holding from Yahoo. Promoter **pledge isn't available** from Yahoo;
  enter it (and the previous promoter %) from the NSE/BSE shareholding pattern. Pledge ≥ 10 % or a falling promoter
  stake is flagged.

**Portfolio** (*Investing → Portfolio*): enter holdings (quantity, average price, optional target weight). It shows
value in your base currency (with FX conversion), P&L, weights, sector weights, concentration (top 1 / top 3 and
effective number of positions) and estimated dividend income. Rebalancing hints flag positions above the position or
sector limit, drift from target weights, AVOID or overvalued large positions, and under-weight INVEST/ACCUMULATE
stocks. The dividend calendar shows upcoming ex-dates and the usual payout months. Nothing is linked to a broker.

Valuation assumptions (required return, terminal growth, margin of safety, risk-free rate, growth cap) are editable on
the Investing page. *Save & re-value all* re-scores every stock you have saved.

### When to buy: weekly / daily timing

Fundamentals say *what* to own. The timing read (`invest_timing.py`, about 5 years of daily Yahoo candles, fetched
once a day) says *when* to buy it:

- **Trend (weekly):** price vs a rising or falling 30-week average, plus weekly higher lows.
  - Stage 2 uptrend: the only stage to add money in.
  - Stage 4 downtrend: avoid.
  - Sideways: a base. Buy the breakout above the prior 26 weeks, or the bottom of the base.
- **Strength:** 6- and 12-month return vs NIFTY 50 (S&P 500 for US stocks).
- **Stretch:** more than 30% over the 200-day or 12% over the 50-day average means wait.
- **Buy zone:** between the 50-day and 30-week averages.
- **Plan:**
  - 3 tranches through the zone, sized from the stock's currency account (one balance for trading and investing)
    and your Portfolio max-position %;
  - the thesis is wrong on a weekly close below the last weekly higher low;
  - target at intrinsic value.
- **Combined verdict:** BUY NOW, BUY A STARTER, GOOD BUSINESS WAIT, GOOD BUSINESS DOWNTREND, WATCHLIST, HOLD / WATCH
  or AVOID. Fundamentals come first: weak fundamentals are never rescued by a chart.
- **Telegram:** once a day after 16:00 IST, a stock that *newly* becomes BUY NOW / BUY A STARTER is alerted
  (switch: *Long-term buy-zone alerts*).

## Limitations

- Background tabs are throttled by Chrome, so keep the trading tab open (another window is fine).
- Prices inside iframes or canvas-only charts can't be picked. Import CSV instead.
- A >15 % price jump resets the in-page history (symbol switch); use *Clear history* for smaller switches.
- The extension's order book is a snapshot every 3 s from what the page shows. Full depth, CVD and funding come only for
  crypto, from Binance/Bybit public data.
- COT is weekly and lags by 3 days; Yahoo market data is unofficial. Release-reaction stats need weeks of stored
  calendar history before they mean anything.
- Walk-forward results are only as good as the history you load: a few hundred setups is a small sample.
- Nothing here guarantees profit. The app filters for higher-quality setups and keeps losses small. It can't remove risk.

## Tests

```powershell
cd backend;   .venv\Scripts\python -m pytest -q      # engines, API, investing, Python↔JS parity
cd extension; node test\price.test.js                 # price parsing across number formats
```
