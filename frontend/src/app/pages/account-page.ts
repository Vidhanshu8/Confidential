import { ChangeDetectionStrategy, Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { errText } from '../components/sizing-panel';
import { fmtMoney, fmtR } from '../format';
import { Account, Desk, MarketWatch, ModelStats, NseWatch, Outlook, TgStatus } from '../models';

@Component({
  selector: 'app-account-page',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Account &amp; risk</h1></div>
    <p class="muted intro">
      Professionals decide how much they can lose before they think about how much they can make. Set these once and
      the app sizes every trade, enforces your limits, and locks you out when your rules say stop.
    </p>

    @if (a(); as acc) {
      <p class="muted small">
        One account per currency: <b>USD</b> for crypto, metals and forex, <b>INR</b> for Indian stocks, indices and
        options. Each has its own balance, leverage and risk %; the rules below are shared.
        @for (x of accs(); track x.currency) {
          <button class="btn small" [class.primary]="x.currency === acc.currency" (click)="load(x.currency)">{{ x.currency }} {{ fmtMoney(x.balance, x.currency) }}</button>
        }
        @if (accs().length < 2) {
          <button class="btn small" (click)="load(acc.currency === 'INR' ? 'USD' : 'INR')">Add {{ acc.currency === 'INR' ? 'USD' : 'INR' }} account</button>
        }
      </p>
      <div class="grid">
        <div class="card">
          <h2>{{ acc.currency }} account</h2>
          <label>Account balance <input type="number" min="0" step="any" [(ngModel)]="acc.balance" /></label>
          <p class="muted small">Trades you close in the extension's trade terminal (and the trader journal) move this balance; the risk desk counts them.</p>
          <label>Currency <input [(ngModel)]="acc.currency" maxlength="10" /></label>
          <label title="1 = cash, no leverage">Leverage available <input type="number" min="1" step="any" [(ngModel)]="acc.leverage" /></label>
          <label title="Cap on the margin a single position may use">Max position size, % of account <input type="number" min="1" max="100" [(ngModel)]="acc.maxPositionPct" /></label>
          <label>Default fee % per side <input type="number" min="0" step="0.01" [(ngModel)]="acc.feePct" /></label>
          @if (acc.peakBalance) {
            <p class="muted small">Peak balance {{ fmtMoney(acc.peakBalance, acc.currency) }} (used for drawdown throttling).
              <button class="btn small" (click)="resetPeak()">Reset peak to current</button></p>
          }
        </div>
        <div class="card">
          <h2>Phone alerts (Telegram)</h2>
          <p class="muted small">Every new setup (levels, size, why it should work, the evidence) and every exit, sent to
            your phone by your own Telegram bot. Advice only: nothing is traded. Alerts come only while the backend runs.</p>
          @if (tg(); as t) {
            @if (!t.token) {
              <ol class="small">
                <li>In Telegram, message <b>&#64;BotFather</b>, send <code>/newbot</code>, pick a name. It replies with a token.</li>
                <li>Put it in <code>backend/.env</code> as <code>TELEGRAM_BOT_TOKEN=…</code> and restart the backend.</li>
                <li>Open your new bot in Telegram and send it any message, then come back and press Link.</li>
              </ol>
            } @else if (!t.chat) {
              <p class="small">Bot token found. Send your bot any message in Telegram (e.g. /start), then:</p>
            } @else {
              <p class="small pos">Linked{{ t.chatName ? ' to ' + t.chatName : '' }} · {{ t.sent }} sent{{ t.failed ? ' · ' + t.failed + ' failed' : '' }}</p>
            }
            @if (t.lastError) { <p class="small neg">Last error: {{ t.lastError }}</p> }
            <div class="row">
              <button class="btn small" [disabled]="!t.token" (click)="tgLink()">{{ t.chat ? 'Re-link' : 'Link Telegram' }}</button>
              <button class="btn small" [disabled]="!t.chat" (click)="tgTest()">Send test alert</button>
            </div>
          }
          @if (tgMsg()) { <p class="small" [class.neg]="!tgOk()">{{ tgMsg() }}</p> }
          <label title="The NIFTY 50 and NIFTY BANK stocks are analysed live (1m Upstox candles, every 2 minutes in market hours) and a setup is alerted with the stock option to buy.">
            Scan NIFTY 50 + BANKNIFTY stocks <input type="checkbox" [(ngModel)]="acc.nseWatch" /></label>
          @if (nse(); as n) {
            <p class="muted small">Stock scan: {{ n.enabled === false ? 'off' : n.ready + ' of ' + n.total + ' stocks live' }}{{ n.listSource ? ' · list from ' + n.listSource : '' }}{{
              objectKeys(n.errors).length ? ' · not loaded: ' + objectKeys(n.errors).join(', ') : '' }}</p>
          }
          <label title="BTC, ETH (Binance, live), gold and silver (MT5 or OANDA when set up), EURUSD, GBPUSD, USDJPY (Yahoo): kept loaded on 1m candles so their setups are analysed and alerted around the clock. Markets you already follow live are not loaded twice.">
            Watch crypto, gold and forex <input type="checkbox" [(ngModel)]="acc.marketWatch" /></label>
          @if (mw(); as m) {
            <p class="muted small">Market watch: {{ m.enabled === false ? 'off' : objectKeys(m.ready).length + ' of ' + m.markets.length + ' live' + (objectKeys(m.ready).length ? ' (' + objectKeys(m.ready).join(', ') + ')' : '') }}
              @for (k of objectKeys(m.skipped); track k) { <br />{{ k }}: {{ m.skipped[k] }} }
              @for (k of objectKeys(m.errors); track k) { <br /><span class="neg">{{ k }}: {{ m.errors[k] }}</span> }</p>
          }
          <label>Alerts on <input type="checkbox" [(ngModel)]="acc.tgEnabled" /></label>
          <label>Crypto, metals, forex, stocks setups <input type="checkbox" [(ngModel)]="acc.tgChart" /></label>
          <label>India index-options calls <input type="checkbox" [(ngModel)]="acc.tgIndia" /></label>
          <label title="Off: only TAKE setups (the strongest)">Include CONSIDER setups <input type="checkbox" [(ngModel)]="acc.tgConsider" /></label>
          <label title="Target, stop, exit now, invalidated, stopped-but-valid, stop hunt">Exits and setup ends <input type="checkbox" [(ngModel)]="acc.tgExits" /></label>
          <label title="Investing: once a day after 16:00 IST, a stock on your Investing list that newly becomes BUY NOW / BUY A STARTER (good fundamentals, weekly uptrend, price in its buy zone)">Long-term buy-zone alerts (Investing) <input type="checkbox" [(ngModel)]="acc.tgInvest" /></label>
          <p class="muted small">Save the page to apply the switches.</p>
        </div>

        <div class="card">
          <h2>Risk appetite</h2>
          <div class="presets">
            @for (k of presetKeys; track k) {
              <button class="btn" [class.primary]="acc.riskAppetite === k" (click)="applyPreset(acc, k)">{{ k }}</button>
            }
            <button class="btn" [class.primary]="acc.riskAppetite === 'custom'" (click)="acc.riskAppetite = 'custom'">custom</button>
          </div>
          <label>Risk per trade, % of account <input type="number" min="0.05" max="10" step="0.05" [(ngModel)]="acc.riskPct" (ngModelChange)="acc.riskAppetite = 'custom'" /></label>
          <label>Max daily loss, % <input type="number" min="0.5" max="50" step="0.5" [(ngModel)]="acc.maxDailyLossPct" (ngModelChange)="acc.riskAppetite = 'custom'" /></label>
          <label>Minimum reward : risk <input type="number" min="0.5" max="20" step="0.1" [(ngModel)]="acc.minRR" (ngModelChange)="acc.riskAppetite = 'custom'" /></label>
          <label>Max open trades <input type="number" min="1" max="50" [(ngModel)]="acc.maxOpenTrades" (ngModelChange)="acc.riskAppetite = 'custom'" /></label>
        </div>

        <div class="card">
          <h2>Profit expectations</h2>
          <label>Monthly target, % <input type="number" min="0" step="0.5" [(ngModel)]="acc.monthlyTargetPct" /></label>
          <label title="Used until the journal has 20+ of your trades">Expected win rate, % <input type="number" min="1" max="99" [(ngModel)]="acc.expectedWinRatePct" /></label>
          <label>Trades per month <input type="number" min="1" [(ngModel)]="acc.tradesPerMonth" /></label>
        </div>

        <div class="card">
          <h2>Discipline rules</h2>
          <label>Max trades per day <input type="number" min="1" [(ngModel)]="acc.maxTradesPerDay" /></label>
          <label>Cool-down after N losses in a row <input type="number" min="1" [(ngModel)]="acc.cooldownAfterLosses" /></label>
          <label>Cool-down length, minutes <input type="number" min="0" [(ngModel)]="acc.cooldownMinutes" /></label>
          <label>Max total open risk, % <input type="number" min="0.5" step="0.5" [(ngModel)]="acc.maxOpenRiskPct" /></label>
          <label>Halve risk at drawdown ≥ % <input type="number" min="1" [(ngModel)]="acc.drawdownThrottle1Pct" /></label>
          <label>Quarter risk at drawdown ≥ % <input type="number" min="1" [(ngModel)]="acc.drawdownThrottle2Pct" /></label>
          <label title="Uses the economic calendar (Forex Factory). Block new trades around high-impact releases for the instrument's currencies.">
            Block trades around high-impact news <input type="checkbox" class="chk" [(ngModel)]="acc.newsGate" />
          </label>
          <label>News window: minutes before <input type="number" min="0" max="720" [(ngModel)]="acc.newsBeforeMin" /></label>
          <label>News window: minutes after <input type="number" min="0" max="720" [(ngModel)]="acc.newsAfterMin" /></label>
        </div>

        <div class="card">
          <h2>Exposure &amp; tilt guards</h2>
          <label title="Net risk on one currency or asset across open trades. Long EURUSD + long GBPUSD = short USD twice.">
            Max net risk per currency / asset, % <input type="number" min="0.5" step="0.5" [(ngModel)]="acc.maxCurrencyRiskPct" /></label>
          <label title="A trade opened this soon after a losing trade closed is flagged as a revenge trade, and new trades are blocked until it passes.">
            Revenge window after a loss, minutes <input type="number" min="0" [(ngModel)]="acc.revengeMinutes" /></label>
          <label title="Risk on a trade right after a loss above this multiple of your typical risk counts as sizing up on tilt.">
            Size-up after loss flag at ×<input type="number" min="1" step="0.1" [(ngModel)]="acc.sizeUpAfterLossX" /></label>
          <label>Overtrading: trades within the window <input type="number" min="2" [(ngModel)]="acc.overtradeCount" /></label>
          <label>Overtrading window, minutes <input type="number" min="5" [(ngModel)]="acc.overtradeWindowMin" /></label>
          <label title="High tilt score (e.g. a revenge trade at bigger size) locks trading for this long after the last flagged trade.">
            Tilt lock-out, minutes <input type="number" min="0" [(ngModel)]="acc.tiltLockMinutes" /></label>
          <p class="muted small">Tilt score over 24h: revenge 2, size-up after loss 2, overtrading 1, outside sessions 0.5. 2+ halves your risk; 4+ locks trading.</p>
        </div>

        <div class="card">
          <h2>Manipulation guards &amp; exits</h2>
          <label title="The stop sits this many ATRs beyond the structure that invalidates the idea (at least 3× the spread), and is pushed past equal highs/lows, previous day/week extremes, the Asian range and round numbers near it.">
            Stop buffer beyond structure, × ATR <input type="number" min="0" max="3" step="0.05" [(ngModel)]="acc.stopBufferAtr" /></label>
          <label title="Block new setups for 10 candles after an abnormal volume burst (z ≥ 4) with a range ≥ 2.5 ATR and no scheduled release: pumps, liquidation cascades, a thin book being pushed.">
            Stand aside after unexplained spikes <input type="checkbox" class="chk" [(ngModel)]="acc.spikeGuard" /></label>
          <label title="Average daily traded value below this blocks USD-quoted crypto and US stocks as too thin. 0 turns it off.">
            Min daily traded value, USD <input type="number" min="0" step="100000" [(ngModel)]="acc.minTurnoverUsd" /></label>
          <label title="Same for Indian stocks, in rupees (5 crore = 50,000,000). 0 turns it off.">
            Min daily traded value, INR <input type="number" min="0" step="1000000" [(ngModel)]="acc.minTurnoverInr" /></label>
          <label title="MT5 / OANDA / order-book instruments: stand aside while the live spread is this many times its normal level (rollover, news, thin liquidity).">
            Block when spread exceeds normal by × <input type="number" min="1" max="50" step="0.5" [(ngModel)]="acc.maxSpreadX" /></label>
          <label title="Managed: half off at TP1, stop to breakeven, rest to TP2, time stop. Single target: hold the whole position to the plan's target. The plan's management notes follow this; the Live test shows which works better for you.">
            Exit style <select [(ngModel)]="acc.exitStyle"><option value="managed">Managed (TP1 + breakeven + TP2)</option><option value="target">Single target</option></select></label>
          <label title="Let live shadow-trade results switch each instrument's stop buffer / exit style (only on strong evidence: 30+ live trades, 90% confidence) and re-learn the confluence weights from live probe trades. Every change is logged on the Live test page.">
            Adaptive learning from live results <input type="checkbox" class="chk" [(ngModel)]="acc.adaptive" /></label>
          <label title="Top-down: bias, levels, confirmation and entry timeframes (default 4h / 15m / 5m / 1m; Indian markets 15m / 5m / 3m / 1m), with 1m exits for fast reversals. Classic: one plan timeframe with higher-timeframe bias (the Scanner and Lab always use classic).">
            Engine <select [(ngModel)]="acc.engine"><option value="topdown">Top-down SMC/ICT (bias → levels → confirm → entry)</option><option value="classic">Classic (single plan timeframe)</option></select></label>
          @if (acc.engine !== 'classic') {
            <label title="Each timeframe has one job. All use closed candles only.">Timeframes (crypto, metals, forex):
              bias <select [(ngModel)]="acc.tfBias">@for (o of tfOpts; track o[0]) { @if (o[0] >= 3600) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select>
              levels <select [(ngModel)]="acc.tfLevels">@for (o of tfOpts; track o[0]) { @if (o[0] >= 300 && o[0] <= 14400) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select>
              confirm <select [(ngModel)]="acc.tfConfirm">@for (o of tfOpts; track o[0]) { @if (o[0] <= 3600) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select>
              entry <select [(ngModel)]="acc.tfEntry">@for (o of tfOpts; track o[0]) { @if (o[0] <= 900) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select></label>
            <label title="Indian stocks and indices (the NIFTY 50 / BANKNIFTY stock scan, stock options, Indian charts) trade one 9:15-15:30 session, so they use intraday timeframes, with candles starting at 9:15. A 4h bias barely moves within a day and blocks most intraday setups. Index options keep their own intraday read.">Indian markets:
              bias <select [(ngModel)]="acc.tfBiasIndia">@for (o of tfOpts; track o[0]) { @if (o[0] >= 300 && o[0] <= 14400) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select>
              levels <select [(ngModel)]="acc.tfLevelsIndia">@for (o of tfOpts; track o[0]) { @if (o[0] >= 180 && o[0] <= 3600) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select>
              confirm <select [(ngModel)]="acc.tfConfirmIndia">@for (o of tfOpts; track o[0]) { @if (o[0] <= 900) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select>
              entry <select [(ngModel)]="acc.tfEntryIndia">@for (o of tfOpts; track o[0]) { @if (o[0] <= 300) {<option [ngValue]="o[0]">{{ o[1] }}</option>} }</select></label>
            <label title="Trading tab: Indian stocks, stock options and index charts are intraday only. No new setups outside the entry window; every setup, forward-test trade and terminal stock trade is closed at the exit time; targets must be reachable before it. Long-term ideas are on the Investing tab.">
              Indian markets intraday only <input type="checkbox" [(ngModel)]="acc.indiaIntraday" /></label>
            @if (acc.indiaIntraday !== false) {
              <label>Indian entries from <input type="time" [ngModel]="hm(acc.indiaFromMin, 565)" (ngModelChange)="acc.indiaFromMin = mins($event)" />
                to <input type="time" [ngModel]="hm(acc.indiaToMin, 885)" (ngModelChange)="acc.indiaToMin = mins($event)" />
                · exit all at <input type="time" [ngModel]="hm(acc.indiaExitMin, 915)" (ngModelChange)="acc.indiaExitMin = mins($event)" /> IST</label>
            }
          }
          @if (acc.engine !== 'classic') {
            <label title="1m swing: the stop sits just beyond the 1m pullback the entry came from (about a third of the risk, so bigger size for the same money, but hit more often). 15m extreme: beyond the 15m tap/sweep, with 1m early exits. The Live test runs both.">
              Stop placement <select [(ngModel)]="acc.topdownStop"><option value="swing">1m pullback swing (tight)</option><option value="structure">15m tap/sweep extreme (wide)</option></select></label>
          }
          <label title="India index options. Market: enter at the current price whenever the index read has a direction. Range: inside a range, wait for a sweep of the range edge against the read and a 5m close back inside (then a 1m break), or a breakout and its retest; outside a range it enters like Market. The options live test runs both.">
            India entry style <select [(ngModel)]="acc.indiaEntry"><option value="market">Market (enter now)</option><option value="range">Range: sweep / breakout retest</option></select></label>
          <label title="Option trades you enter in the extension's terminal: closed at 15:15 IST on their option price, as the India read tells you. Turn off if you hold options overnight.">
            Close terminal option trades at 15:15 <input type="checkbox" [(ngModel)]="acc.optionsIntraday" /></label>
          <label title="Classic engine only. Plans are built on closed candles of at least this timeframe. Shorter candles (e.g. 1-minute candles from the browser extension) are combined, and the forming candle is ignored, so a plan can only change when a candle closes.">
            Plan timeframe at least <select [(ngModel)]="acc.planMinTfSec"><option [ngValue]="60">1 min</option><option [ngValue]="300">5 min</option><option [ngValue]="900">15 min</option><option [ngValue]="3600">1 hour</option></select></label>
          <label title="Classic engine only (top-down confirms with the 5m break itself). A new TAKE / CONSIDER must appear on this many consecutive candle closes before it is shown as actionable. Once shown, the setup and its levels stay locked until the stop, the target, an opposite CHoCH, an opposite TAKE, or 20 candles without either.">
            Confirm a new setup over closes <input type="number" min="1" max="5" [(ngModel)]="acc.confirmCandles" /></label>
          <label title="Paper-trade every stop-buffer / exit variant on live data (Live test page). Nothing is sent to a broker.">
            Run the live forward test <input type="checkbox" class="chk" [(ngModel)]="acc.forwardTest" /></label>
          <p class="muted small">Also always on: spoofed-wall filter on crypto books, abnormal-wick and circuit-limit warnings, gap-risk sizing, rollover and weekend warnings.</p>
        </div>
      </div>
      <div class="actions">
        <button class="btn primary" (click)="save(acc)">Save</button>
        @if (msg()) { <span [class]="ok() ? 'pos' : 'neg'">{{ msg() }}</span> }
      </div>

      @if (out(); as o) {
        <div class="card">
          <h2>Reality check</h2>
          <div class="tiles">
            <div class="tile"><span class="muted">Risk per trade</span><b>{{ fmtMoney(o.riskPerTrade, acc.currency) }}</b></div>
            <div class="tile"><span class="muted">Daily loss limit</span><b>{{ fmtMoney(o.dailyLossLimit, acc.currency) }}</b></div>
            <div class="tile"><span class="muted">Break-even win rate at {{ acc.minRR }}R</span><b>{{ o.breakevenWinRatePct.toFixed(0) }}%</b></div>
            <div class="tile"><span class="muted">Expectancy / trade</span><b [class]="o.expectancyR > 0 ? 'pos' : 'neg'">{{ fmtR(o.expectancyR) }}</b>
              <span class="muted small">at {{ o.winRateUsedPct.toFixed(0) }}% win rate ({{ o.winRateSource }})</span></div>
            <div class="tile"><span class="muted">Expected month</span><b [class]="o.expectedMonthlyPct >= 0 ? 'pos' : 'neg'">{{ o.expectedMonthlyPct.toFixed(1) }}%</b>
              <span class="muted small">target {{ acc.monthlyTargetPct }}%</span></div>
            <div class="tile"><span class="muted">Likely losing streak</span><b>{{ o.likelyLosingStreak ?? '–' }} in a row</b>
              <span class="muted small">≈ {{ o.drawdownAfterStreakPct?.toFixed(1) }}% drawdown</span></div>
          </div>
          @if (o.tradesNeededForTarget) {
            <p>To reach {{ acc.monthlyTargetPct }}% a month you need about <b>{{ o.tradesNeededForTarget.toFixed(0) }}</b> trades at this expectancy.</p>
          }
          @for (n of o.notes; track n) {
            <div class="flag amber">{{ n }}</div>
          }
          <p class="muted small">
            Expectancy assumes every winner reaches your minimum R:R and every loser is −1R. Losing streaks are normal even with an edge;
            plan your size so the likely streak doesn't hurt.
          </p>
        </div>
      }

      @if (desk(); as d) {
        <div class="card">
          <h2>Risk desk right now</h2>
          <p><b [class]="d.level === 'green' ? 'pos' : d.level === 'red' ? 'neg' : ''">{{ d.canTrade ? 'Clear to trade' : 'Trading locked' }}</b>
            · today {{ fmtMoney(d.todayPnl, acc.currency) }} of −{{ fmtMoney(d.dailyLossLimit, acc.currency) }} allowed
            · {{ d.consecutiveLosses }} losses in a row · drawdown {{ d.drawdownPct.toFixed(1) }}% · risk multiplier ×{{ d.riskMultiplier }}</p>
          @for (r of d.reasons; track r) { <div class="flag" [class]="d.canTrade ? 'flag amber' : 'flag red'">{{ r }}</div> }
          @if (d.tilt; as t) {
            <p class="small">Tilt score (24h): <b [class]="t.level === 'high' ? 'neg' : t.level === 'mild' ? 'warn-t' : 'pos'">{{ t.score }} · {{ t.level }}</b>
              @for (x of t.recent; track x.id) { <span class="muted"> · {{ x.label }}: {{ x.flags.join(', ') }}</span> }</p>
          }
          @if (d.exposure?.length) {
            <h3>Net exposure across open trades (risk-weighted)</h3>
            <table class="tbl">
              <thead><tr><th>Currency / asset</th><th class="num">Net risk</th><th class="num">% of account</th><th>From</th></tr></thead>
              <tbody>
                @for (x of d.exposure!; track x.asset) {
                  <tr>
                    <td><b>{{ x.asset }}</b> {{ x.net > 0 ? 'long' : x.net < 0 ? 'short' : 'flat' }}</td>
                    <td class="num">{{ fmtMoney(x.net, acc.currency) }}</td>
                    <td class="num" [class.neg]="abs(x.netPct ?? 0) > acc.maxCurrencyRiskPct">{{ x.netPct !== null ? (x.netPct > 0 ? '+' : '') + x.netPct.toFixed(2) + '%' : '–' }}</td>
                    <td class="small muted">@for (t of x.trades; track $index) { <span>{{ t.label }} ({{ t.side }}) </span> }</td>
                  </tr>
                }
              </tbody>
            </table>
            <p class="muted small">Positive = the book gains if that currency/asset rises. Long EURUSD and long GBPUSD both make you short USD: one idea, double risk.</p>
          }
        </div>
      }

      @if (model(); as m) {
        <div class="card">
          <h2>Model track record (all instruments)</h2>
          <p>{{ m.trades }} graded plans · win rate {{ m.winRatePct != null ? m.winRatePct.toFixed(0) + '%' : '–' }} · avg {{ fmtR(m.avgR) }} · total {{ fmtR(m.totalR) }}</p>
        </div>
      }
    } @else {
      <p class="muted">Loading…</p>
    }
  `,
  styles: `
    .intro { max-width: 820px; margin-top: -6px; }
    h3 { font-size: 13px; color: var(--text-secondary); margin: 12px 0 4px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 12px; }
    label { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin: 8px 0; font-size: 13px; }
    label input { width: 130px; }
    label input.chk { width: 18px; height: 18px; }
    .presets { display: flex; gap: 6px; margin-bottom: 6px; flex-wrap: wrap; }
    .presets .btn { text-transform: capitalize; }
    .actions { display: flex; gap: 12px; align-items: center; margin-bottom: 12px; }
    .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 10px; margin: 8px 0; }
    .tile { background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px; padding: 10px; display: flex; flex-direction: column; gap: 2px; }
    .tile b { font-size: 18px; font-variant-numeric: tabular-nums; }
    .flag { margin-top: 8px; padding: 6px 10px; border-radius: 6px; font-size: 13px; }
    .flag.red { background: rgba(220, 60, 61, .12); color: var(--critical-text); }
    .flag.amber { background: rgba(251, 179, 21, .10); color: var(--warning); }
    .small { font-size: 12px; } .btn.small { padding: 2px 8px; font-size: 12px; }
  `,
})
export class AccountPage {
  private api = inject(Api);
  a = signal<Account | null>(null);
  hm(m: number | undefined, dflt: number): string {
    const v = m ?? dflt;
    return `${String(Math.floor(v / 60)).padStart(2, '0')}:${String(v % 60).padStart(2, '0')}`;
  }
  mins(s: string): number {
    const [h, m] = (s || '0:0').split(':').map(Number);
    return h * 60 + (m || 0);
  }
  tfOpts: [number, string][] = [[60, '1m'], [180, '3m'], [300, '5m'], [900, '15m'], [1800, '30m'], [3600, '1h'], [14400, '4h'], [86400, '1D']];
  presets = signal<Record<string, Partial<Account>>>({});
  out = signal<Outlook | null>(null);
  desk = signal<Desk | null>(null);
  model = signal<ModelStats | null>(null);
  msg = signal('');
  ok = signal(true);
  protected presetKeys = ['conservative', 'moderate', 'aggressive'] as const;
  protected readonly fmtMoney = fmtMoney;
  protected abs = Math.abs;
  protected readonly fmtR = fmtR;

  constructor() {
    this.load();
  }

  accs = signal<{ currency: string; balance: number }[]>([]);
  tg = signal<TgStatus | null>(null);
  nse = signal<NseWatch | null>(null);
  mw = signal<MarketWatch | null>(null);
  protected objectKeys = Object.keys;
  tgMsg = signal('');
  tgOk = signal(true);

  async loadTg() {
    try { this.tg.set(await this.api.telegram()); } catch { /* backend offline */ }
    try { this.nse.set(await this.api.nseWatch()); } catch { /* backend offline */ }
    try { this.mw.set(await this.api.marketWatch()); } catch { /* backend offline */ }
  }

  async tgLink() {
    try { this.tg.set(await this.api.telegramLink()); this.tgOk.set(true); this.tgMsg.set('Linked: check Telegram for the confirmation.'); }
    catch (e) { this.tgOk.set(false); this.tgMsg.set(errText(e)); }
  }

  async tgTest() {
    try { this.tg.set(await this.api.telegramTest()); this.tgOk.set(true); this.tgMsg.set('Sent: check your phone.'); }
    catch (e) { this.tgOk.set(false); this.tgMsg.set(errText(e)); }
  }

  async load(currency?: string) {
    const r = await this.api.account(currency);
    this.a.set({ ...r.account });
    this.accs.set((r.accounts ?? []).filter((x) => x.balance > 0));
    this.presets.set(r.presets);
    this.refreshOutlook();
    this.loadTg();
  }

  async refreshOutlook() {
    try {
      const o = await this.api.outlook(this.a()?.currency);
      this.out.set(o.outlook);
      this.desk.set(o.desk);
      this.model.set(o.modelStats);
    } catch {
      /* backend offline */
    }
  }

  applyPreset(acc: Account, k: 'conservative' | 'moderate' | 'aggressive') {
    Object.assign(acc, this.presets()[k] ?? {}, { riskAppetite: k });
    this.a.set({ ...acc });
  }

  async save(acc: Account) {
    try {
      const saved = await this.api.saveAccount({ ...acc });
      try { this.nse.set(await this.api.nseWatchSync()); } catch { /* backend offline */ }
      try { this.mw.set(await this.api.marketWatchSync()); } catch { /* backend offline */ }
      await this.load(saved.currency);
      this.ok.set(true);
      this.msg.set('Saved ✓');
      this.refreshOutlook();
    } catch (e) {
      this.ok.set(false);
      this.msg.set(errText(e));
    }
  }

  async resetPeak() {
    const r = await this.api.resetPeak(this.a()?.currency);
    this.a.set({ ...r });
    this.refreshOutlook();
  }
}
