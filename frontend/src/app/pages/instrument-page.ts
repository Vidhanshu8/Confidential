import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, input, signal } from '@angular/core';
import { NgTemplateOutlet } from '@angular/common';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { Api } from '../api';
import { CandleChart, PlanLine } from '../chart/candle-chart';
import { Chart, ChartLevel, ChartZone, Marker } from '../chart/chart';
import { ContextCard } from '../components/context-card';
import { FlowCard } from '../components/flow-card';
import { NewsCard } from '../components/news-card';
import { OrderBookCard } from '../components/orderbook-card';
import { SizingPanel } from '../components/sizing-panel';
import { CsvImport, SpecEditor } from '../components/spec-and-import';
import { TradePlanCard } from '../components/trade-plan';
import { actionClass, actionIcon, candleLabel, fmtNum, fmtPct, fmtR, fmtTime, verdictClass } from '../format';
import { BacktestResult, InstrumentDetail, LiveCandle, ModelStats, NewsReaction, PlanRow, SignalRow } from '../models';

type Tab = 'plan' | 'charts' | 'flow' | 'test' | 'setup';

@Component({
  selector: 'app-instrument-page',
  imports: [RouterLink, FormsModule, NgTemplateOutlet, Chart, CandleChart, NewsCard, ContextCard, FlowCard, TradePlanCard, SizingPanel,
    OrderBookCard, SpecEditor, CsvImport],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <a routerLink="/" class="back">← All instruments</a>
    @if (error()) {
      <div class="card warn">{{ error() }}</div>
    }

    @if (d(); as d) {
      <div class="head">
        <div>
          <h1>{{ d.instrument.label }}</h1>
          <div class="muted">
            {{ d.instrument.host }} · {{ candleLabel(d.instrument.candle_sec) }} base candles · {{ d.totalCandles }} stored
            · last {{ fmtNum(lv()?.candle?.c ?? d.analysis.price) }}
            @if (lv(); as l) {
              @if (l.live) {
                <span class="live" [title]="'Forming candle from ' + l.source + ', updated ' + ((l.ageMs ?? 0) / 1000).toFixed(0) + 's ago'">● LIVE</span>
              } @else if (l.error) {
                <span class="neg" [title]="l.error">○ live feed error</span>
              }
            }
            @if (d.feed?.error) { <span class="neg" [title]="d.feed!.error!">· feed error: {{ d.feed!.error }}</span> }
            @if (d.instrument.url) {
              · <a [href]="d.instrument.url" target="_blank" rel="noopener">open page ↗</a>
            }
          </div>
        </div>
        @if (d.plan; as p) {
          <span class="pill big" [class]="'pill big ' + verdictClass(p.verdict, p.direction)">{{ p.verdict }}{{ p.direction && (p.verdict === 'TAKE' || p.verdict === 'CONSIDER') ? ' · ' + p.direction : '' }} · {{ p.score }}</span>
        }
      </div>

      <nav class="tabs">
        @for (t of tabs; track t.id) {
          <button [class.on]="tab() === t.id" (click)="tab.set(t.id)">{{ t.label }}</button>
        }
      </nav>

      @switch (tab()) {
        @case ('plan') {
          @if (d.plan; as p) {
            <app-trade-plan [plan]="p" />
            @if (d.series.t.length > 1) {
              <div class="card">
                <h2>Chart · {{ candleLabel(d.instrument.candle_sec) }}{{ planLines().length ? ' · plan levels' : '' }}</h2>
                <app-candle-chart
                  [series]="d.series"
                  [emas]="emaLines()"
                  [zones]="zones()"
                  [levels]="ictLevels()"
                  [planLines]="planLines()"
                  [live]="lv()?.candle ?? null"
                  [height]="320"
                  ariaLabel="Candles with the trade plan's entry, stop and targets and ICT key levels"
                />
                @if (ictLevels().length) {
                  <p class="muted small">Faint lines: ICT key levels ({{ ictNames() }}). Previous day/week extremes and the Asian range are liquidity targets; the NY midnight open splits the day into premium and discount.</p>
                }
              </div>
            }
            <app-flow-card [instrumentId]="d.instrument.id" />
            @if (p.news; as n) {
              <app-news-card [news]="n" [reaction]="reaction()" />
            }
            <app-context-card [instrumentId]="d.instrument.id" />
            <app-sizing-panel [plan]="p" [instrumentId]="d.instrument.id" [label]="d.instrument.label" />
          } @else {
            <p class="muted">No data yet.</p>
          }
        }

        @case ('charts') {
          @if (d.series.t.length > 1) {
            <div class="card">
              <div class="chart-head">
                <h2>Price · {{ candleLabel(d.instrument.candle_sec) }}</h2>
                <span class="row">
                  <label class="muted"><input type="checkbox" [(ngModel)]="showSmc" /> SMC overlays</label>
                  <label class="muted"><input type="checkbox" [(ngModel)]="showIct" /> ICT key levels</label>
                </span>
              </div>
              <app-candle-chart
                [series]="d.series"
                [emas]="emaLines()"
                [zones]="showSmc ? zones() : []"
                [levels]="(showSmc ? levels() : []).concat(showIct ? ictLevels() : [])"
                [markers]="markers()"
                [planLines]="planLines()"
                [live]="lv()?.candle ?? null"
                [height]="440"
                ariaLabel="Candlestick chart with EMAs, volume and SMC overlays"
              />
              <p class="muted small">
                Scroll to zoom, drag to pan. Blue boxes are bullish order blocks and FVGs, red boxes bearish. Dotted lines: BOS/CHoCH levels,
                buy-side (BSL) and sell-side (SSL) liquidity, equal highs/lows (EQH/EQL) and range equilibrium (EQ).
                {{ hasVolume() ? 'Volume bars sit along the bottom. ' : '' }}▲/▼ mark indicator-signal flips.
              </p>
            </div>
            <div class="two">
              <div class="card">
                <h2>RSI {{ d.settings.rsiPeriod }}</h2>
                <app-chart
                  [t]="d.series.t"
                  [lines]="[{ name: 'RSI', values: d.series.rsi, color: 'var(--series-1)' }]"
                  [refLines]="[
                    { value: d.settings.rsiHigh, label: 'overbought ' + d.settings.rsiHigh },
                    { value: d.settings.rsiLow, label: 'oversold ' + d.settings.rsiLow }
                  ]"
                  [yMin]="0" [yMax]="100" [height]="150" ariaLabel="RSI"
                />
              </div>
              <div class="card">
                <h2>MACD (12, 26, 9)</h2>
                <app-chart
                  [t]="d.series.t"
                  [lines]="[
                    { name: 'MACD', values: d.series.macd, color: 'var(--series-1)', width: 1.5 },
                    { name: 'Signal', values: d.series.macdSignal, color: 'var(--series-2)', width: 1.5 }
                  ]"
                  [bars]="{ name: 'Histogram (+ / −)', values: d.series.macdHist }"
                  [height]="150" ariaLabel="MACD"
                />
              </div>
            </div>
            <div class="card">
              <h2>Quick indicator read</h2>
              <p>
                <span [class]="'pill ' + actionClass(d.analysis.action)">{{ actionIcon(d.analysis.action) }} {{ d.analysis.action }}</span>
                <span class="muted"> score {{ d.analysis.score > 0 ? '+' : '' }}{{ d.analysis.score }}. This is the simple EMA/RSI/MACD/Bollinger vote the extension panel shows; the trade plan above is the full analysis.</span>
              </p>
              <ul class="reasons">
                @for (r of d.analysis.reasons; track r.text) {
                  <li [class]="r.pts > 0 ? 'pos' : r.pts < 0 ? 'neg' : 'neu'">{{ r.pts > 0 ? '▲' : r.pts < 0 ? '▼' : '•' }} {{ r.text }}</li>
                }
              </ul>
            </div>
          } @else {
            <p class="muted">Not enough candles to chart yet.</p>
          }
        }

        @case ('flow') {
          <app-flow-card [instrumentId]="d.instrument.id" [showUnavailable]="true" />
          <app-orderbook-card [book]="d.orderbook" />
        }

        @case ('test') {
          <div class="card">
            <div class="bt-head">
              <h2>Backtest the trade-plan engine</h2>
              <label class="muted">Candles <input type="number" min="20" max="2000" [(ngModel)]="evals" /></label>
              <label class="muted">Take
                <select [(ngModel)]="minVerdict"><option value="CONSIDER">CONSIDER + TAKE</option><option value="TAKE">TAKE only</option></select>
              </label>
              <button class="btn primary" (click)="runPlanBacktest()" [disabled]="pbLoading()">{{ pbLoading() ? 'Running… (~10s)' : 'Run' }}</button>
            </div>
            <p class="muted small">
              Rebuilds the plan at every candle using only past data, enters at market, and exits at the plan's stop or target (stop is assumed first
              if both are touched in one candle). Results are in R (multiples of the amount risked), before fees and slippage.
            </p>
            @if (pbErr()) { <p class="neg">{{ pbErr() }}</p> }
            @if (pb(); as b) {
              <ng-container *ngTemplateOutlet="statsTpl; context: { $implicit: b.stats }" />
              <div class="scroll">
                <table class="tbl">
                  <thead><tr><th>Time</th><th>Side</th><th>Verdict</th><th>Score</th><th>Entry</th><th>Stop</th><th>Target</th><th>Result</th></tr></thead>
                  <tbody>
                    @for (t of b.trades; track t.t) {
                      <tr>
                        <td>{{ fmtTime(t.t, true) }}</td><td>{{ t.direction }}</td><td>{{ t.verdict }}</td><td>{{ t.score }}</td>
                        <td>{{ fmtNum(t.entry) }}</td><td>{{ fmtNum(t.stop) }}</td><td>{{ fmtNum(t.target) }}</td>
                        <td [class]="(t.r ?? 0) > 0 ? 'pos' : (t.r ?? 0) < 0 ? 'neg' : ''">{{ t.status }} {{ fmtR(t.r) }}</td>
                      </tr>
                    }
                  </tbody>
                </table>
              </div>
            }
          </div>

          <div class="card">
            <h2>Live plan journal (auto-graded)</h2>
            <p class="muted small">Every TAKE/CONSIDER plan the engine produces for this instrument is logged and graded on later candles. This is the model's real track record.</p>
            @if (pj(); as j) {
              <ng-container *ngTemplateOutlet="statsTpl; context: { $implicit: j.stats }" />
              <div class="scroll">
                <table class="tbl">
                  <thead><tr><th>Time</th><th>Side</th><th>Score</th><th>Entry</th><th>Stop</th><th>Target</th><th>Status</th></tr></thead>
                  <tbody>
                    @for (t of j.plans; track t.id) {
                      <tr>
                        <td>{{ fmtTime(t.t, true) }}</td><td>{{ t.direction }}</td><td>{{ t.score }}</td>
                        <td>{{ fmtNum(t.entry) }}</td><td>{{ fmtNum(t.stop) }}</td><td>{{ fmtNum(t.target) }}</td>
                        <td [class]="(t.r ?? 0) > 0 ? 'pos' : (t.r ?? 0) < 0 ? 'neg' : ''">{{ t.status }} {{ t.status !== 'open' ? fmtR(t.r) : '' }}</td>
                      </tr>
                    } @empty {
                      <tr><td colspan="7" class="muted">No plans logged yet.</td></tr>
                    }
                  </tbody>
                </table>
              </div>
            }
          </div>

          <div class="card">
            <div class="bt-head">
              <h2>Indicator-only backtest</h2>
              <label class="muted">Fee per side % <input type="number" min="0" max="5" step="0.01" [(ngModel)]="fee" /></label>
              <button class="btn" (click)="runBacktest()" [disabled]="btLoading()">{{ btLoading() ? 'Running…' : 'Run' }}</button>
            </div>
            @if (bt(); as b) {
              <p>
                Strategy {{ fmtPct(b.stats.totalReturnPct) }} vs buy &amp; hold {{ fmtPct(b.stats.buyHoldPct) }} · {{ b.stats.trades }} trades ·
                win rate {{ b.stats.winRatePct != null ? b.stats.winRatePct.toFixed(0) + '%' : '–' }} · max drawdown {{ fmtPct(-b.stats.maxDrawdownPct) }}
              </p>
            }
          </div>

          <div class="card">
            <h2>Indicator signal history</h2>
            <div class="scroll">
              <table class="tbl">
                <thead><tr><th>Time</th><th>Signal</th><th>Score</th><th>Price</th></tr></thead>
                <tbody>
                  @for (s of signals(); track s.id) {
                    <tr><td>{{ fmtTime(s.t, true) }}</td><td><span [class]="'pill ' + actionClass(s.action)">{{ actionIcon(s.action) }} {{ s.action }}</span></td><td>{{ s.score }}</td><td>{{ fmtNum(s.price) }}</td></tr>
                  }
                </tbody>
              </table>
            </div>
          </div>
        }

        @case ('setup') {
          <app-spec-editor [instrumentId]="d.instrument.id" [spec]="d.instrument.spec" />
          <app-csv-import [instrumentId]="d.instrument.id" (imported)="load()" />
          <div class="card">
            <h2>Danger zone</h2>
            <button class="btn danger" (click)="remove()">Delete instrument and all its data</button>
          </div>
        }
      }
    } @else if (!error()) {
      <p class="muted">Loading…</p>
    }

    <ng-template #statsTpl let-s>
      <div class="tiles">
        <div class="tile"><span class="muted">Closed trades</span><b>{{ s.trades }}</b></div>
        <div class="tile"><span class="muted">Win rate</span><b>{{ s.winRatePct != null ? s.winRatePct.toFixed(0) + '%' : '–' }}</b></div>
        <div class="tile"><span class="muted">Avg per trade</span><b>{{ fmtR(s.avgR) }}</b></div>
        <div class="tile"><span class="muted">Total</span><b>{{ fmtR(s.totalR) }}</b></div>
        <div class="tile"><span class="muted">Max drawdown</span><b>{{ s.maxDrawdownR ? '−' + s.maxDrawdownR.toFixed(1) + 'R' : '–' }}</b></div>
      </div>
      @if (bandKeys(s).length) {
        <table class="tbl narrow">
          <thead><tr><th>Confluence score</th><th>Trades</th><th>Win rate</th><th>Avg</th></tr></thead>
          <tbody>
            @for (k of bandKeys(s); track k) {
              <tr><td>{{ k }}</td><td>{{ s.byScore[k].trades }}</td><td>{{ s.byScore[k].winRatePct.toFixed(0) }}%</td><td>{{ fmtR(s.byScore[k].avgR) }}</td></tr>
            }
          </tbody>
        </table>
      }
      @if (s.trades < 30) {
        <p class="muted small">Under 30 trades: too few to trust. Keep collecting before drawing conclusions.</p>
      }
    </ng-template>
  `,
  styles: `
    .back { color: var(--text-secondary); text-decoration: none; font-size: 13px; }
    .head { display: flex; justify-content: space-between; align-items: center; gap: 12px; margin: 8px 0 12px; }
    .head h1 { margin: 0 0 4px; }
    .head a { color: var(--accent); }
    .pill.big { font-size: 14px; padding: 5px 12px; }
    .live { color: var(--good-text); font-weight: 700; font-size: 12px; margin-left: 6px; animation: pulse 2s ease-in-out infinite; }
    @keyframes pulse { 50% { opacity: .45; } }
    @media (prefers-reduced-motion: reduce) { .live { animation: none; } }
    .tabs { display: flex; gap: 4px; border-bottom: 1px solid var(--border); margin-bottom: 14px; flex-wrap: wrap; }
    .tabs button { background: none; border: 0; color: var(--text-secondary); padding: 8px 14px; cursor: pointer; font: inherit; border-bottom: 2px solid transparent; }
    .tabs button.on { color: var(--text-primary); border-bottom-color: var(--accent); }
    .chart-head { display: flex; justify-content: space-between; align-items: baseline; gap: 12px; flex-wrap: wrap; }
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    @media (max-width: 900px) { .two { grid-template-columns: 1fr; } }
    .reasons { list-style: none; padding: 0; margin: 0; }
    .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(130px, 1fr)); gap: 10px; margin: 10px 0; }
    .tile { background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px; padding: 10px; display: flex; flex-direction: column; gap: 2px; }
    .tile b { font-size: 18px; font-variant-numeric: tabular-nums; }
    .bt-head { display: flex; align-items: center; gap: 14px; flex-wrap: wrap; }
    .bt-head h2 { margin: 0; flex: 1; }
    .bt-head input { width: 80px; margin-left: 6px; }
    .scroll { max-height: 360px; overflow: auto; }
    .small { font-size: 12px; }
    .narrow { max-width: 520px; margin-bottom: 8px; }
  `,
})
export class InstrumentPage {
  private api = inject(Api);
  private router = inject(Router);

  id = input.required<string>();
  /** Optional ?tab= query param for deep links (bound via withComponentInputBinding). */
  tabParam = input<string | undefined>(undefined, { alias: 'tab' });
  tab = signal<Tab>('plan');
  protected readonly tabs: { id: Tab; label: string }[] = [
    { id: 'plan', label: 'Trade plan' },
    { id: 'charts', label: 'Charts' },
    { id: 'flow', label: 'Order flow' },
    { id: 'test', label: 'Backtest & journal' },
    { id: 'setup', label: 'Setup' },
  ];

  d = signal<InstrumentDetail | null>(null);
  /** Forming candle (extension or data feed); polled while a chart is on screen. */
  lv = signal<LiveCandle | null>(null);
  private liveBusy = false;
  signals = signal<SignalRow[]>([]);
  error = signal('');
  bt = signal<BacktestResult | null>(null);
  btLoading = signal(false);
  pb = signal<{ trades: PlanRow[]; stats: ModelStats } | null>(null);
  pbLoading = signal(false);
  pbErr = signal('');
  pj = signal<{ plans: PlanRow[]; stats: ModelStats } | null>(null);
  fee = 0.05;
  evals = 300;
  minVerdict: 'TAKE' | 'CONSIDER' = 'CONSIDER';
  showSmc = true;
  showIct = true;
  reaction = signal<NewsReaction | null>(null);

  /** ICT key levels near price (the far ones only compress the price axis). */
  ictLevels = computed<ChartLevel[]>(() => {
    const d = this.d();
    const kl = d?.plan?.keyLevels ?? [];
    const price = this.lv()?.candle?.c ?? d?.analysis.price;
    const atrish = price ? Math.abs(price) * 0.03 : Infinity;
    return kl
      .filter((k) => k.key !== 'dailyOpen' && (!price || Math.abs(k.price - price) <= atrish))
      .map((k) => ({ value: k.price, label: k.label, kind: 'neutral' as const }));
  });
  ictNames = computed(() => this.ictLevels().map((l) => l.label).join(', '));

  hasVolume = computed(() => (this.d()?.series.v ?? []).some((v) => v));

  emaLines = computed(() => {
    const d = this.d();
    if (!d) return [];
    return [
      { name: 'EMA ' + d.settings.emaFast, values: d.series.emaFast, color: 'var(--series-2)' },
      { name: 'EMA ' + d.settings.emaSlow, values: d.series.emaSlow, color: 'var(--series-3)' },
    ];
  });

  /** Entry / stop / targets, only when the engine actually proposes a trade. */
  planLines = computed<PlanLine[]>(() => {
    const p = this.d()?.plan;
    if (!p || (p.verdict !== 'TAKE' && p.verdict !== 'CONSIDER')) return [];
    const out: PlanLine[] = [];
    if (p.entry != null) out.push({ price: p.entry, label: 'Entry', kind: 'entry' });
    if (p.stop != null) out.push({ price: p.stop, label: 'Stop', kind: 'stop' });
    if (p.tp1 != null) out.push({ price: p.tp1, label: 'TP1', kind: 'target' });
    if (p.tp2 != null && p.tp2 !== p.tp1) out.push({ price: p.tp2, label: 'TP2', kind: 'target' });
    else if (p.target != null && p.target !== p.tp1) out.push({ price: p.target, label: 'Target', kind: 'target' });
    return out;
  });

  markers = computed<Marker[]>(() => {
    const d = this.d();
    if (!d) return [];
    const side = (a: string | undefined) => (a?.includes('BUY') ? 'buy' : a?.includes('SELL') ? 'sell' : null);
    const out: Marker[] = [];
    d.series.action.forEach((a, i) => {
      const k = side(a);
      if (k && k !== side(d.series.action[i - 1])) out.push({ index: i, kind: k, label: a });
    });
    return out.slice(-30); // recent flips only; older ones are clutter
  });

  /** Only the zones nearest to price (2 per kind and side). Everything else is noise on the chart. */
  zones = computed<ChartZone[]>(() => {
    const d = this.d();
    const sm = d?.plan?.smc;
    if (!d || !sm) return [];
    const price = d.analysis.price ?? 0;
    const dist = (z: { lo: number; hi: number }) => (price < z.lo ? z.lo - price : price > z.hi ? price - z.hi : 0);
    const pick = <T extends { lo: number; hi: number; dir: 'bull' | 'bear' }>(arr: T[] | undefined, n = 2) =>
      (['bull', 'bear'] as const).flatMap((side) => (arr ?? []).filter((z) => z.dir === side).sort((a, b) => dist(a) - dist(b)).slice(0, n));
    const as = (label: string) => (z: { t: number; lo: number; hi: number; dir: 'bull' | 'bear' }): ChartZone =>
      ({ fromT: z.t, lo: z.lo, hi: z.hi, kind: z.dir, label: `${label} ${z.dir === 'bull' ? '▲' : '▼'}` });
    const ict = d.plan?.ict;
    const gaps: ChartZone[] = (['ndog', 'nwog'] as const).flatMap((k) => {
      const g = ict?.[k];
      return g ? [{ fromT: g.t, lo: g.lo, hi: g.hi, kind: 'neutral' as const, label: k.toUpperCase() }] : [];
    });
    return [
      ...pick(sm.orderBlocks).map(as('OB')),
      ...pick(sm.fvgs).map(as('FVG')),
      ...pick(sm.breakers, 1).map(as('Breaker')),
      ...pick(sm.ifvgs, 1).map(as('IFVG')),
      ...pick(sm.bprs, 1).map(as('BPR')),
      ...pick(sm.unicorns, 1).map(as('Unicorn')),
      ...gaps,
    ];
  });

  levels = computed<ChartLevel[]>(() => {
    const sm = this.d()?.plan?.smc;
    if (!sm) return [];
    const L: ChartLevel[] = sm.events.slice(-2).map((e) => ({ value: e.level, label: `${e.type} ${e.dir === 'bull' ? '↑' : '↓'}`, kind: e.dir, fromT: e.fromT }));
    sm.bsl.slice(0, 1).forEach((v) => L.push({ value: v, label: 'BSL', kind: 'neutral' }));
    sm.ssl.slice(0, 1).forEach((v) => L.push({ value: v, label: 'SSL', kind: 'neutral' }));
    sm.equalHighs.slice(-1).forEach((v) => L.push({ value: v, label: 'EQH', kind: 'neutral' }));
    sm.equalLows.slice(0, 1).forEach((v) => L.push({ value: v, label: 'EQL', kind: 'neutral' }));
    if (sm.range) L.push({ value: sm.range.eq, label: 'EQ 50%', kind: 'neutral' });
    return L;
  });

  protected readonly fmtNum = fmtNum;
  protected readonly fmtPct = fmtPct;
  protected readonly fmtR = fmtR;
  protected readonly fmtTime = fmtTime;
  protected readonly candleLabel = candleLabel;
  protected readonly actionClass = actionClass;
  protected readonly actionIcon = actionIcon;
  protected readonly verdictClass = verdictClass;
  protected bandKeys = (s: ModelStats) => Object.keys(s.byScore ?? {});

  constructor() {
    queueMicrotask(() => {
      const t = this.tabParam();
      if (t && this.tabs.some((x) => x.id === t)) this.tab.set(t as Tab);
      this.load();
    });
    queueMicrotask(() => this.loadReaction());
    const rt = setInterval(() => this.loadReaction(), 300000);
    inject(DestroyRef).onDestroy(() => clearInterval(rt));
    const t = setInterval(() => this.load(), 5000);
    const lt = setInterval(() => this.pollLive(), 1500); // the backend throttles each source to what it allows
    inject(DestroyRef).onDestroy(() => { clearInterval(t); clearInterval(lt); });
  }

  private get numId() {
    return Number(this.id());
  }

  private failures = 0;

  async load() {
    const [d, s, pj] = await Promise.allSettled([
      this.api.instrument(this.numId, 600),
      this.api.signals(this.numId),
      this.api.planJournal(this.numId),
    ]);
    if (s.status === 'fulfilled') this.signals.set(s.value);
    if (pj.status === 'fulfilled') this.pj.set(pj.value);
    if (d.status === 'fulfilled') {
      this.d.set(d.value);
      this.failures = 0;
      this.error.set('');
      return;
    }
    const status = (d.reason as { status?: number }).status;
    if (status === 404) {
      this.d.set(null);
      this.error.set('Instrument not found (it may have been deleted).');
      return;
    }
    // Keep showing the last good data; only complain if the backend stays unreachable.
    if (++this.failures >= 3 || !this.d()) this.error.set('Cannot reach the backend. Showing the last data received.');
  }

  async loadReaction() {
    try {
      this.reaction.set(await this.api.newsReaction(this.numId));
    } catch {
      /* optional */
    }
  }

  async pollLive() {
    if (this.liveBusy || document.hidden || !this.d() || (this.tab() !== 'plan' && this.tab() !== 'charts')) return;
    this.liveBusy = true;
    try {
      this.lv.set(await this.api.live(this.numId));
    } catch {
      /* keep the last live candle; the 5s reload reports connectivity problems */
    } finally {
      this.liveBusy = false;
    }
  }

  async runBacktest() {
    this.btLoading.set(true);
    try {
      this.bt.set(await this.api.backtest(this.numId, Number(this.fee) || 0));
    } finally {
      this.btLoading.set(false);
    }
  }

  async runPlanBacktest() {
    this.pbLoading.set(true);
    this.pbErr.set('');
    try {
      this.pb.set(await this.api.planBacktest(this.numId, Number(this.evals) || 300, this.minVerdict));
    } catch (e: unknown) {
      this.pbErr.set((e as { error?: { detail?: string } }).error?.detail ?? 'Backtest failed.');
    } finally {
      this.pbLoading.set(false);
    }
  }

  async remove() {
    if (!confirm('Delete this instrument and all its stored candles, signals and plans?')) return;
    await this.api.deleteInstrument(this.numId);
    this.router.navigate(['/']);
  }
}
