import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { Api } from '../api';
import { errText } from '../components/sizing-panel';
import { fmtNum, fmtR, timeAgo } from '../format';
import { AdaptState, ForwardResult, FwdStats, MlGroup, MlRecord } from '../models';

/** Live forward test: shadow trades for every stop-buffer / exit variant, graded only on the live market. */
@Component({
  selector: 'app-live-test-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head row between">
      <h1>Live test · stops &amp; exits on the live market</h1>
      <button class="btn" (click)="load()">Refresh</button>
    </div>
    <p class="muted intro">
      Every time a new candle closes on live data, the engine's setup is paper-traded under each stop buffer (0.1 / 0.2 / 0.3 / 0.5 ATR) and both
      exit styles. Each variant holds one position per instrument, like a trader following it. Entry is the <b>open of the next candle</b> (the fill
      you would really get), fees come off every trade, and news blackouts and blown-out spreads are respected. Old or imported history is never
      used. Nothing is sent to a broker.
    </p>
    @if (err()) { <p class="neg">{{ err() }}</p> }
    @if (ml(); as m) {
      <div class="card">
        <h2>Filter model vs the rules (information only)</h2>
        <p class="muted small">A win probability for every setup the rules produce, learned from the shadow trades. It never
          changes a verdict, a size or a gate: it is shown on the panel for you to judge. Each shadow trade gets its
          probability when it opens, from a model that has not seen its outcome; the record below uses only those trades.
          "Filter keeps" = the setups it rated at or above the average win rate.</p>
        <table>
          <tr><th></th><th>Trained on</th><th>Scored</th><th>Rules alone</th><th>Filter keeps</th><th>Filter skips</th><th>Skill</th><th></th></tr>
          @for (x of [['Crypto, metals, forex, stocks', m.chart], ['India index options', m.india]]; track $index) {
            <tr>
              <td>{{ x[0] }}</td>
              <td class="num">{{ $any(x[1]).trained }} / {{ $any(x[1]).minTrain }}</td>
              <td class="num">{{ $any(x[1]).scored }}</td>
              <td class="num">{{ grp($any(x[1]).rulesOnly) }}</td>
              <td class="num">{{ grp($any(x[1]).filterKeeps) }}</td>
              <td class="num">{{ grp($any(x[1]).filterSkips) }}</td>
              <td class="num">{{ $any(x[1]).skill != null ? ($any(x[1]).skill * 100).toFixed(0) + '%' : '–' }}</td>
              <td class="small" [class.pos]="$any(x[1]).helps">{{ $any(x[1]).verdict }}</td>
            </tr>
          }
        </table>
        @for (x of [['Crypto / forex', m.chart], ['India', m.india]]; track $index) {
          @if ($any(x[1]).effects.length) {
            <p class="muted small">{{ x[0] }}, what moves the probability most:
              @for (e of $any(x[1]).effects; track e.name) {
                <span [class.pos]="e.w > 0" [class.neg]="e.w < 0">{{ e.name }} {{ e.w > 0 ? '▲' : '▼' }}</span>{{ $last ? '' : ' · ' }}
              }
            </p>
          }
        }
      </div>
    }
    @if (ad(); as a) {
      <div class="card">
        <div class="row between">
          <h2>Adaptive learning {{ a.enabled ? '· on' : '· off' }}</h2>
          <span class="muted small">{{ a.t ? 'last learned ' + timeAgo(a.t) : 'waiting for the first closed live trade' }}
            <button class="btn small" (click)="relearn()">Re-learn now</button></span>
        </div>
        <p class="muted small">Learns the moment a live shadow trade closes, but only <b>changes</b> the model on strong evidence:
          a stop/exit variant takes over an instrument after {{ a.rules?.minSwitch ?? 30 }}+ closed live trades, a positive average R, and
          {{ (a.rules?.pSwitch ?? 0.9) * 100 }}% probability of beating the one in use. Confluence weights are re-learned from the probe track
          (every setup that passed the hard gates, whatever its score) after {{ a.rules?.minProbe ?? 60 }}+ closed probe trades.
          @if (!a.enabled) { Switched off on Account &amp; Risk: results are still collected, but plans use your settings. }</p>
        @if (instList(a).length) {
          <table class="tbl">
            <thead><tr><th>Instrument</th><th>In force</th><th>Your settings</th><th>Since</th><th>Why</th></tr></thead>
            <tbody>
              @for (x of instList(a); track x.label) {
                <tr><td>{{ x.label }}</td><td [class.pos]="x.active !== x.configured"><b>{{ name(x.active) }}</b></td><td>{{ name(x.configured) }}</td>
                  <td>{{ timeAgo(x.since) }}</td><td class="small">{{ x.reason }}</td></tr>
              }
            </tbody>
          </table>
        }
        <h3>Confluence weights · {{ a.probeTrades ?? 0 }} closed probe trades{{ a.weights ? ' · learned weights in use' : '' }}</h3>
        @if (a.weightEdges?.length) {
          <table class="tbl">
            <thead><tr><th>Check</th><th class="num">Passed</th><th class="num">Failed</th><th class="num">Live edge (R)</th><th class="num">After shrinkage</th><th class="num">Default</th><th class="num">Learned</th></tr></thead>
            <tbody>
              @for (e of a.weightEdges; track e.key) {
                <tr><td>{{ e.key }}</td><td class="num">{{ e.passed }}</td><td class="num">{{ e.failed }}</td>
                  <td class="num">{{ e.edge != null ? fmtR(e.edge) : '–' }}</td><td class="num">{{ e.shrunk != null ? fmtR(e.shrunk) : '–' }}</td>
                  <td class="num">{{ e.base }}</td><td class="num" [class.pos]="e.learned > e.base" [class.neg]="e.learned < e.base">{{ e.learned }}</td></tr>
              }
            </tbody>
          </table>
        } @else { <p class="muted small">No probe trades have closed yet.</p> }
        @if (a.calibration?.length) {
          <p class="small">Live score calibration (probe trades):
            @for (c of a.calibration; track c.band) { <span class="cal">{{ c.band }}: {{ c.trades }} · {{ c.avgR != null ? fmtR(c.avgR) : '–' }}</span> }</p>
        }
        @if (a.log.length) {
          <h3>Change log</h3>
          <table class="tbl">
            <thead><tr><th>When</th><th>Instrument</th><th>What</th><th>From → to</th><th>Evidence</th></tr></thead>
            <tbody>
              @for (l of logDesc(a); track l.t + l.instrument + l.what) {
                <tr><td>{{ timeAgo(l.t) }}</td><td>{{ l.instrument }}</td><td>{{ l.what }}</td><td>{{ l.from }} → {{ l.to }}</td><td class="small">{{ l.why }}</td></tr>
              }
            </tbody>
          </table>
        }
        <button class="btn small" (click)="resetAdapt()">Forget what was learned</button>
      </div>
    }
    @if (r(); as r) {
      @if (!r.enabled) { <p class="warn-t">The live test is switched off on the server (TSA_FORWARD=0).</p> }
      <div class="card">
        <div class="row between">
          <h2>All instruments</h2>
          <span class="muted small">{{ totalClosed() }} closed · {{ r.active.length }} open{{ since() ? ' · since ' + since() : '' }}</span>
        </div>
        @if (totalClosed() === 0 && r.active.length === 0) {
          <p class="muted">No live shadow trades yet. They start when an instrument with a live feed (or the browser extension) closes a candle
            while the engine has a TAKE / CONSIDER setup. Keep the backend running during market hours.</p>
        }
        <table class="tbl">
          <thead><tr><th>Variant</th><th class="num">Closed</th><th class="num">Open</th><th class="num">Win rate</th><th class="num">Avg R (net)</th>
            <th class="num">Total R</th><th class="num">Profit factor</th><th class="num">Max DD (R)</th><th class="num">Avg cost (R)</th></tr></thead>
          <tbody>
            @for (v of r.variants; track v) {
              @let s = r.overall[v];
              <tr><td>{{ name(v) }}</td><td class="num">{{ s.closed }}</td><td class="num">{{ s.open }}</td><td class="num">{{ pct(s.winRatePct) }}</td>
                <td class="num" [class.pos]="(s.avgR ?? 0) > 0" [class.neg]="(s.avgR ?? 0) < 0">{{ fmtR(s.avgR) }}</td>
                <td class="num">{{ fmtR(s.totalR) }}</td><td class="num">{{ s.profitFactor != null ? s.profitFactor.toFixed(2) : '–' }}</td>
                <td class="num">{{ s.maxDrawdownR.toFixed(1) }}</td><td class="num">{{ s.avgCostR != null ? s.avgCostR.toFixed(2) : '–' }}</td></tr>
            }
          </tbody>
        </table>
        <p class="muted small">A variant is recommended for an instrument only after both it and your current setup have {{ r.minTrades }}+ closed live
          trades, and it beats the current one on average R and total R after costs. Until then, treat these numbers as early and noisy.</p>
      </div>

      @for (p of r.perInstrument; track p.id) {
        <div class="card">
          <div class="row between"><h2>{{ p.label }}</h2><span class="muted small">your current setup: <b>{{ name(p.current) }}</b></span></div>
          <table class="tbl">
            <thead><tr><th>Variant</th><th class="num">Closed</th><th class="num">Open</th><th class="num">Win rate</th><th class="num">Avg R (net)</th><th class="num">Total R</th><th class="num">Max DD (R)</th></tr></thead>
            <tbody>
              @for (v of r.variants; track v) {
                @let s = p.variants[v];
                <tr [class.cur]="v === p.current"><td>{{ name(v) }}{{ v === p.current ? ' (current)' : '' }}</td><td class="num">{{ s.closed }}</td><td class="num">{{ s.open }}</td>
                  <td class="num">{{ pct(s.winRatePct) }}</td><td class="num" [class.pos]="(s.avgR ?? 0) > 0" [class.neg]="(s.avgR ?? 0) < 0">{{ fmtR(s.avgR) }}</td>
                  <td class="num">{{ fmtR(s.totalR) }}</td><td class="num">{{ s.maxDrawdownR.toFixed(1) }}</td></tr>
              }
            </tbody>
          </table>
          <p class="small" [class.pos]="p.recommendation.variant">{{ p.recommendation.reason }}</p>
          @if (p.recommendation.variant; as v) {
            <p class="small">To switch: set this instrument's stop buffer to {{ v.split('|')[0] }} ATR in its <b>Setup</b>, and the exit style to
              {{ v.endsWith('managed') ? 'Managed' : 'Single target' }} on <b>Account &amp; Risk</b>.</p>
          }
          <button class="btn small" (click)="reset(p.id, p.label)">Reset this instrument's live test</button>
        </div>
      }

      @if (r.active.length) {
        <div class="card">
          <h2>Open shadow trades</h2>
          <table class="tbl">
            <thead><tr><th>Instrument</th><th>Variant</th><th>Side</th><th>Issued</th><th class="num">Entry</th><th class="num">Stop</th><th class="num">Target</th><th>Status</th></tr></thead>
            <tbody>
              @for (t of r.active; track t.id) {
                <tr><td>{{ t.label }}</td><td>{{ name(t.variant) }}</td><td [class.pos]="t.direction === 'LONG'" [class.neg]="t.direction === 'SHORT'">{{ t.direction }}</td>
                  <td>{{ timeAgo(t.issued_at) }}</td><td class="num">{{ t.entry != null ? fmtNum(t.entry) : t.variant === 'stop:limit' ? 'limit ' + fmtNum(t.ref_price) : 'next open' }}</td><td class="num">{{ fmtNum(t.stop) }}</td>
                  <td class="num">{{ fmtNum(t.exits === 'managed' ? t.tp1 : t.target) }}{{ t.exits === 'managed' ? ' / ' + fmtNum(t.tp2) : '' }}</td><td>{{ t.status }}</td></tr>
              }
            </tbody>
          </table>
        </div>
      }

      @if (r.stopStyles; as ss) {
        <div class="card">
          <h2>Stop hunts: which stop survives them</h2>
          <p class="muted small">Every top-down setup is shadow-traded three ways at the same moment.
            <b>1m swing</b>: the tight stop the panel shows now; a wick through it is a loss.
            <b>15m extreme</b>: the stop beyond the 15m tap/sweep extreme, cut early only when a 5m candle <i>closes</i> beyond it
            (same money risk, so a smaller position). <b>Limit + 15m</b>: the same, entered on a limit in the 5m FVG/OB instead of at market.
            <b>Hunted</b> = of the losing trades, how many saw price go on to TP1 before a 5m close broke the 15m extreme: stopped out of a
            setup that then worked. Judge it after {{ r.minTrades }}+ closed trades each.</p>
          <table class="tbl">
            <thead><tr><th>Stop style</th><th class="num">Closed</th><th class="num">Open</th><th class="num">Win rate</th><th class="num">Avg R (net)</th>
              <th class="num">Total R</th><th class="num">Max DD (R)</th><th class="num">Hunted</th><th class="num">Fill rate</th></tr></thead>
            <tbody>
              @for (row of styleRows(ss); track row[0]) {
                @let s = $any(row[1]);
                <tr><td>{{ row[0] }}</td><td class="num">{{ s.closed }}</td><td class="num">{{ s.open }}</td><td class="num">{{ pct(s.winRatePct) }}</td>
                  <td class="num" [class.pos]="(s.avgR ?? 0) > 0" [class.neg]="(s.avgR ?? 0) < 0">{{ fmtR(s.avgR) }}</td>
                  <td class="num">{{ fmtR(s.totalR) }}</td><td class="num">{{ s.maxDrawdownR.toFixed(1) }}</td>
                  <td class="num" [title]="s.hunted + ' of ' + s.huntChecked + ' checked losses'">{{ s.huntChecked ? s.hunted + '/' + s.huntChecked + ' (' + pct(s.huntedPct) + ')' : '–' }}</td>
                  <td class="num">{{ row[0].startsWith('Limit') ? pct(s.fillRatePct) : '–' }}</td></tr>
              }
            </tbody>
          </table>
          @if (r.huntedOverall?.huntChecked) {
            <p class="small">Across all your buffer/exit variants on top-down setups: {{ r.huntedOverall!.hunted }} of {{ r.huntedOverall!.huntChecked }}
              losses ({{ pct(r.huntedOverall!.huntedPct) }}) were stop hunts.</p>
          }
        </div>
      }

      @if (r.recent.length) {
        <div class="card">
          <h2>Recently closed</h2>
          <table class="tbl">
            <thead><tr><th>Instrument</th><th>Variant</th><th>Side</th><th>Closed</th><th class="num">Entry</th><th class="num">Exit</th><th>Result</th><th class="num">R (net)</th></tr></thead>
            <tbody>
              @for (t of r.recent; track t.id) {
                <tr><td>{{ t.label }}</td><td>{{ name(t.variant) }}</td><td>{{ t.direction }}</td><td>{{ t.closed_t ? timeAgo(t.closed_t) : '–' }}</td>
                  <td class="num">{{ fmtNum(t.entry) }}</td><td class="num">{{ fmtNum(t.exit) }}</td>
                  <td [title]="t.exit_reason ?? ''">{{ t.status === 'void' ? 'void (gapped past stop/target)' : t.status === 'unfilled' ? 'limit not filled' : t.status }}{{ t.exit_reason && t.status !== 'unfilled' ? ' · early exit' : '' }}{{ t.hunted ? ' · hunted' : '' }}</td>
                  <td class="num" [class.pos]="(t.r_net ?? 0) > 0" [class.neg]="(t.r_net ?? 0) < 0">{{ t.r_net != null ? fmtR(t.r_net) : '–' }}</td></tr>
              }
            </tbody>
          </table>
        </div>
      }
      <button class="btn" (click)="reset(undefined, 'all instruments')">Reset the whole live test</button>
    }
  `,
  styles: `
    .intro { max-width: 900px; margin-top: -6px; }
    tr.cur td { font-weight: 600; }
    .cal { margin-left: 12px; white-space: nowrap; }
    .card { margin-bottom: 14px; }
  `,
})
export class LiveTestPage {
  private api = inject(Api);
  r = signal<ForwardResult | null>(null);
  ad = signal<AdaptState | null>(null);
  ml = signal<{ chart: MlRecord; india: MlRecord } | null>(null);
  err = signal('');
  protected readonly fmtR = fmtR;
  protected readonly fmtNum = fmtNum;
  protected readonly timeAgo = timeAgo;

  totalClosed = computed(() => Object.values(this.r()?.overall ?? {}).reduce((a, s: FwdStats) => a + s.closed, 0));
  since = computed(() => {
    const ts = Object.values(this.r()?.overall ?? {}).map((s) => s.since).filter((x): x is number => x != null);
    return ts.length ? new Date(Math.min(...ts)).toLocaleDateString() : '';
  });

  constructor() {
    this.load();
    const t = setInterval(() => !document.hidden && this.load(), 30000);
    inject(DestroyRef).onDestroy(() => clearInterval(t));
  }

  async load() {
    try {
      const [r, a, m] = await Promise.all([this.api.forward(), this.api.adapt(), this.api.ml().catch(() => null)]);
      this.r.set(r);
      this.ad.set(a);
      this.ml.set(m);
      this.err.set('');
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  grp(g: MlGroup): string {
    return g.trades ? `${g.trades} · ${(g.winRatePct ?? 0).toFixed(0)}% · ${g.avgR != null ? (g.avgR >= 0 ? '+' : '') + g.avgR.toFixed(2) : '–'}R` : '–';
  }

  styleRows(ss: Record<string, FwdStats>): [string, FwdStats][] {
    return ([['1m swing (in use)', ss['swing']], ['15m extreme, close exit', ss['structure']], ['Limit + 15m extreme', ss['limit']]] as [string, FwdStats][])
      .filter((r) => !!r[1]);
  }

  name(v: string) {
    if (v.startsWith('stop:')) return { 'stop:swing': 'stop: 1m swing', 'stop:structure': 'stop: 15m extreme', 'stop:limit': 'stop: limit + 15m' }[v] ?? v;
    const [b, ex] = v.split('|');
    return `${b} ATR · ${ex === 'managed' ? 'managed' : 'single target'}`;
  }

  instList(a: AdaptState) { return Object.values(a.instruments ?? {}); }
  logDesc(a: AdaptState) { return [...a.log].reverse().slice(0, 30); }

  async relearn() {
    try { this.ad.set(await this.api.adapt(true)); } catch (e) { this.err.set(errText(e)); }
  }

  async resetAdapt() {
    if (!confirm('Forget everything learned (variant choices, learned weights, change log)? Live shadow trades are kept, so it will re-learn from them.')) return;
    try { await this.api.resetAdapt(); this.ad.set(await this.api.adapt(true)); } catch (e) { this.err.set(errText(e)); }
  }

  pct(x: number | null | undefined) { return x == null ? '–' : x.toFixed(0) + '%'; }

  async reset(id: number | undefined, label: string) {
    if (!confirm(`Delete the live-test history for ${label}? This cannot be undone.`)) return;
    try {
      await this.api.resetForward(id);
      await this.load();
    } catch (e) {
      this.err.set(errText(e));
    }
  }
}
