import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { fmtR, timeAgo } from '../format';
import { Instrument, Job, SimStats, ValidationResult } from '../models';

const CHECK_LABELS: Record<string, string> = {
  htf: 'Higher-timeframe bias', ltf: 'Base structure (BOS/CHoCH)', zone: 'Premium / discount', ote: 'OTE zone', poi: 'Order block / FVG',
  sweep: 'Liquidity sweep / key-level raid', rsi: 'RSI not stretched', ema: 'EMA side', volume: 'Volume on the break', book: 'Order flow',
  killzone: 'Kill zone', regime: 'Not choppy', levels: 'NY midnight open side',
};

/** Walk-forward validation of the plan engine, score calibration and confluence-weight tuning. */
@Component({
  selector: 'app-lab-page',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Model lab · walk-forward validation</h1></div>
    <p class="muted intro">
      Does the score mean anything? This replays the engine bar by bar on your stored history (no look-ahead), charges every trade its
      fees and slippage, and checks out of sample: weights are tuned on earlier data and tested on later data the tuner never saw.
      Only apply tuned weights when they beat the current ones out of sample.
    </p>
    <p class="warn-t small intro">Research only: these results come from past data and can look better than live trading.
      Decide on stops and exits from the <a href="/live-test">Live test</a>, which grades shadow trades on the live market only.</p>

    <div class="card">
      <h2>Run</h2>
      <div class="insts">
        @for (i of instruments(); track i.id) {
          <label><input type="checkbox" [checked]="sel().has(i.id)" (change)="toggle(i.id)" /> {{ i.label }} <span class="muted small">({{ i.candle_count }})</span></label>
        }
      </div>
      <div class="row">
        <label>Bars per instrument <input type="number" [(ngModel)]="evals" min="100" max="5000" class="w80" /></label>
        <label>Every <input type="number" [(ngModel)]="step" min="1" max="20" class="w60" /> bars</label>
        <label>Slippage per side % <input type="number" [(ngModel)]="slip" min="0" max="2" step="0.005" class="w80" /></label>
        <label>Folds <input type="number" [(ngModel)]="folds" min="2" max="8" class="w60" /></label>
        <label title="Also rebuild the plans at stop buffers 0.1 / 0.2 / 0.3 / 0.5 ATR and walk-forward test which suits each instrument. About 4× slower.">
          <input type="checkbox" [(ngModel)]="tuneStops" /> Stop-buffer study</label>
        <label title="Target: all-or-nothing at the plan's target. Managed: what the plan tells you to do — half off at TP1 and the stop to breakeven, the rest to TP2, and a time stop after 20 candles without getting half-way to TP1.">
          Exits <select [(ngModel)]="exits"><option value="target">Single target</option><option value="managed">Managed (TP1 + BE + TP2)</option></select></label>
        <button class="btn primary" (click)="run()" [disabled]="running() || !sel().size">{{ running() ? 'Running…' : 'Run validation' }}</button>
      </div>
      <p class="muted small">Fees come from each instrument's Setup (fee %) or your account default. Tick an instrument with 300+ candles; more history = more trustworthy results.</p>
      @if (job(); as j) {
        @if (j.state === 'running') {
          <div class="progress"><i [style.width.%]="j.total ? (100 * j.done) / j.total : 3"></i></div>
          <span class="muted small">{{ j.done }}/{{ j.total }} plans · {{ j.message }}</span>
        } @else if (j.state === 'error') { <p class="neg">{{ j.error }}</p> }
      }
    </div>

    @if (res(); as r) {
      <div class="card">
        <div class="row between">
          <h2>Out-of-sample result</h2>
          <span class="muted small">{{ r.candidates }} candidate setups · {{ r.settings.exits === 'managed' ? 'managed exits' : 'single-target exits' }} · run {{ timeAgo(r.t) }}</span>
        </div>
        <table class="tbl">
          <thead><tr><th>Weights</th><th class="num">Trades</th><th class="num">Win rate</th><th class="num">Avg R (net)</th><th class="num">Total R</th><th class="num">Profit factor</th><th class="num">Max DD (R)</th></tr></thead>
          <tbody>
            <tr><td>Current, before costs</td>
              <td class="num">{{ r.outOfSample.currentGross.trades }}</td><td class="num">{{ pct(r.outOfSample.currentGross.winRatePct) }}</td>
              <td class="num">{{ fmtR(r.outOfSample.currentGross.avgR) }}</td><td class="num">{{ fmtR(r.outOfSample.currentGross.totalR) }}</td>
              <td class="num">{{ pf(r.outOfSample.currentGross) }}</td><td class="num">{{ r.outOfSample.currentGross.maxDrawdownR.toFixed(1) }}</td></tr>
            <tr><td><b>Current, after costs</b></td>
              <td class="num">{{ r.outOfSample.current.trades }}</td><td class="num">{{ pct(r.outOfSample.current.winRatePct) }}</td>
              <td class="num">{{ fmtR(r.outOfSample.current.avgR) }}</td><td class="num">{{ fmtR(r.outOfSample.current.totalR) }}</td>
              <td class="num">{{ pf(r.outOfSample.current) }}</td><td class="num">{{ r.outOfSample.current.maxDrawdownR.toFixed(1) }}</td></tr>
            <tr><td><b>Tuned, after costs</b></td>
              <td class="num">{{ r.outOfSample.tuned.trades }}</td><td class="num">{{ pct(r.outOfSample.tuned.winRatePct) }}</td>
              <td class="num">{{ fmtR(r.outOfSample.tuned.avgR) }}</td><td class="num">{{ fmtR(r.outOfSample.tuned.totalR) }}</td>
              <td class="num">{{ pf(r.outOfSample.tuned) }}</td><td class="num">{{ r.outOfSample.tuned.maxDrawdownR.toFixed(1) }}</td></tr>
          </tbody>
        </table>
        <p [class]="r.recommendApply ? 'pos' : 'warn-t'">{{ r.recommendApply ? '✓' : '✗' }} {{ r.recommendReason ?? (r.recommendApply ? 'Tuned weights beat the current ones out of sample.' : 'Keep the current weights.') }}</p>
        @if (costHeavy(); as c) {
          <p class="warn-t small">⚠ Costs average {{ c.toFixed(2) }}R per trade. If an instrument's fee % is a placeholder, set the real spread/commission in its Setup tab
            (FX majors are typically 0.005–0.01% per side, crypto 0.02–0.1%) and run again.</p>
        }
        <h3>Per fold (each tested on data the tuner never saw)</h3>
        <table class="tbl">
          <thead><tr><th>Fold</th><th class="num">Train setups</th><th class="num">Test setups</th><th class="num">Current: trades / avg R</th><th class="num">Tuned: trades / avg R</th></tr></thead>
          <tbody>
            @for (f of r.folds; track f.fold) {
              <tr><td>{{ f.fold }}</td><td class="num">{{ f.trainCandidates }}</td><td class="num">{{ f.testCandidates }}</td>
                <td class="num">{{ f.default.trades }} / {{ fmtR(f.default.avgR) }}</td><td class="num">{{ f.tuned.trades }} / {{ fmtR(f.tuned.avgR) }}</td></tr>
            }
          </tbody>
        </table>
        <h3>Per instrument (current weights, after costs)</h3>
        <table class="tbl">
          <thead><tr><th>Instrument</th><th class="num">Setups</th><th class="num">Fee % / side</th><th class="num">Avg cost (R)</th><th class="num">Trades</th><th class="num">Win rate</th><th class="num">Avg R</th><th class="num">Total R</th></tr></thead>
          <tbody>
            @for (p of r.perInstrument; track p.id) {
              <tr><td>{{ p.instrument }}</td><td class="num">{{ p.candidates }}</td><td class="num">{{ p.feePct }}</td>
                <td class="num" [class.neg]="(p.avgCostR ?? 0) > 0.25">{{ p.avgCostR != null ? p.avgCostR.toFixed(2) : '–' }}</td><td class="num">{{ p.current.trades }}</td>
                <td class="num">{{ pct(p.current.winRatePct) }}</td><td class="num">{{ fmtR(p.current.avgR) }}</td><td class="num">{{ fmtR(p.current.totalR) }}</td></tr>
            }
          </tbody>
        </table>
        @if (r.perInstrument.some((p) => p.stopStudy)) {
          <h3>Stop-buffer study (current weights, after costs)</h3>
          <p class="muted small">Each buffer rebuilds every plan with the stop that many ATRs beyond the invalidating structure (and past nearby stop pools).
            Wider stops mean fewer setups pass the R:R minimum. A buffer is recommended only if choosing it on earlier data beat the current one on later data over 30+ trades.</p>
          @for (p of r.perInstrument; track p.id) {
            @if (p.stopStudy; as st) {
              <div class="study">
                <b>{{ p.instrument }}</b> <span class="muted small">current {{ st.current }} ATR</span>
                <table class="tbl">
                  <thead><tr><th>Buffer</th><th class="num">Trades</th><th class="num">Win rate</th><th class="num">Avg R</th><th class="num">Total R</th><th class="num">Max DD (R)</th></tr></thead>
                  <tbody>
                    @for (k of bufKeys(st); track k) {
                      @let b = st.buffers[k];
                      <tr [class.cur]="+k === st.current"><td>{{ k }} ATR{{ +k === st.current ? ' (current)' : '' }}{{ +k === st.best ? ' ★' : '' }}</td>
                        <td class="num">{{ b.trades }}</td><td class="num">{{ pct(b.winRatePct) }}</td><td class="num">{{ fmtR(b.avgR) }}</td>
                        <td class="num">{{ fmtR(b.totalR) }}</td><td class="num">{{ b.maxDrawdownR.toFixed(1) }}</td></tr>
                    }
                  </tbody>
                </table>
                <p class="small">{{ st.reason }}</p>
                <p class="muted small">Research only. Confirm on the <a href="/live-test">Live test</a> before changing this instrument's stop buffer.</p>
              </div>
            }
          }
        }
      </div>

      <div class="two">
        <div class="card">
          <h2>Score calibration</h2>
          <p class="muted small">If the score works, each higher band should show better results. Every candidate counted, after costs.</p>
          <table class="tbl">
            <thead><tr><th>Score band</th><th class="num">Setups</th><th class="num">Win rate</th><th class="num">Avg R gross</th><th class="num">Avg R net</th></tr></thead>
            <tbody>
              @for (b of r.calibration; track b.band) {
                <tr><td>{{ b.band }}</td><td class="num">{{ b.candidates }}</td><td class="num">{{ pct(b.winRatePct) }}</td>
                  <td class="num">{{ fmtR(b.avgRGross) }}</td><td class="num" [class.pos]="(b.avgRNet ?? 0) > 0" [class.neg]="(b.avgRNet ?? 0) < 0">{{ fmtR(b.avgRNet) }}</td></tr>
              }
            </tbody>
          </table>
          <p class="small" [class.pos]="calibrated()" [class.warn-t]="!calibrated()">{{ calibrated() ? '✓ Higher scores have produced better trades.' : '⚠ Higher scores have not produced consistently better trades on this data.' }}</p>
          @if (r.liveJournal.trades) {
            <p class="muted small">Live plan journal (graded in real time): {{ r.liveJournal.trades }} plans, {{ pct(r.liveJournal.winRatePct) }} winners, {{ fmtR(r.liveJournal.avgR) }} avg.</p>
          }
        </div>
        <div class="card">
          <h2>Weights</h2>
          <table class="tbl">
            <thead><tr><th>Check</th><th class="num">Edge (R)</th><th class="num">Default</th><th class="num">In use</th><th class="num">Tuned</th></tr></thead>
            <tbody>
              @for (e of r.checkEdges; track e.key) {
                <tr>
                  <td>{{ label(e.key) }} <span class="muted small">{{ e.passed }}/{{ e.passed + e.failed }}</span></td>
                  <td class="num" [class.pos]="(e.edge ?? 0) > 0.05" [class.neg]="(e.edge ?? 0) < -0.05">{{ e.edge === null ? '–' : (e.edge > 0 ? '+' : '') + e.edge.toFixed(2) }}</td>
                  <td class="num">{{ defaults()[e.key] }}</td>
                  <td class="num">{{ (weights() ?? defaults())[e.key] }}</td>
                  <td class="num" [class.changed]="r.tunedWeights[e.key] !== (weights() ?? defaults())[e.key]">{{ r.tunedWeights[e.key] }}</td>
                </tr>
              }
            </tbody>
          </table>
          <p class="muted small">Edge = average net R when the check passed minus when it failed. Tuned weights come from all the data; the out-of-sample table above is the evidence for them.</p>
          <div class="row">
            <button class="btn primary" (click)="apply()" [disabled]="!r.recommendApply && !force">Apply tuned weights</button>
            <label class="small muted"><input type="checkbox" [(ngModel)]="force" /> allow even without out-of-sample improvement</label>
            <button class="btn" (click)="reset()" [disabled]="!weights()">Reset to defaults</button>
            @if (msg()) { <span class="small pos">{{ msg() }}</span> }
          </div>
        </div>
      </div>
    }
  `,
  styles: `
    .study { margin: 12px 0 18px; } .study .tbl { margin-top: 6px; } tr.cur td { font-weight: 600; }
    .intro { max-width: 880px; margin-top: -6px; }
    .insts { display: flex; flex-wrap: wrap; gap: 6px 16px; margin-bottom: 10px; }
    .row label { display: inline-flex; gap: 6px; align-items: center; }
    .w80 { width: 80px; } .w60 { width: 60px; }
    .between { justify-content: space-between; }
    h3 { font-size: 13px; color: var(--text-secondary); margin: 14px 0 6px; }
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    @media (max-width: 900px) { .two { grid-template-columns: 1fr; } }
    .changed { color: var(--accent); font-weight: 700; }
  `,
})
export class LabPage {
  private api = inject(Api);
  instruments = signal<Instrument[]>([]);
  sel = signal<Set<number>>(new Set());
  job = signal<Job<ValidationResult> | null>(null);
  res = signal<ValidationResult | null>(null);
  weights = signal<Record<string, number> | null>(null);
  defaults = signal<Record<string, number>>({});
  running = computed(() => this.job()?.state === 'running');
  msg = signal('');
  evals = 800;
  step = 2;
  slip = 0.01;
  folds = 4;
  tuneStops = false;
  exits: 'target' | 'managed' = 'target';
  force = false;
  bufKeys(st: { buffers: Record<string, unknown> }) { return Object.keys(st.buffers).sort((a, b) => Number(a) - Number(b)); }
  private poll?: ReturnType<typeof setInterval>;
  protected readonly fmtR = fmtR;
  protected readonly timeAgo = timeAgo;

  costHeavy = computed(() => {
    const per = this.res()?.perInstrument ?? [];
    const xs = per.filter((p) => p.avgCostR != null).map((p) => p.avgCostR!);
    const avg = xs.length ? xs.reduce((a, b) => a + b, 0) / xs.length : 0;
    return avg > 0.25 ? avg : null;
  });

  calibrated = computed(() => {
    const b = (this.res()?.calibration ?? []).filter((x) => x.candidates >= 5 && x.avgRNet !== null);
    return b.length >= 2 && b.every((x, i) => i === 0 || x.avgRNet! >= b[i - 1].avgRNet! - 0.05);
  });

  constructor() {
    this.init();
    inject(DestroyRef).onDestroy(() => clearInterval(this.poll));
  }

  async init() {
    const [ins, l] = await Promise.all([this.api.instruments(), this.api.validationLatest()]);
    this.instruments.set(ins);
    this.sel.set(new Set(ins.filter((i) => (i.candle_count ?? 0) >= 300).map((i) => i.id)));
    this.res.set(l.result);
    this.weights.set(l.weights);
    this.defaults.set(l.defaults);
    if (l.job?.state === 'running') this.track(l.job);
  }

  toggle(id: number) {
    const s = new Set(this.sel());
    s.has(id) ? s.delete(id) : s.add(id);
    this.sel.set(s);
  }

  async run() {
    this.msg.set('');
    this.track(await this.api.runValidation({ instrumentIds: [...this.sel()], evals: Number(this.evals), step: Number(this.step),
      slippagePct: Number(this.slip), folds: Number(this.folds), tuneStops: this.tuneStops, exits: this.exits }));
  }

  private track(j: Job<ValidationResult>) {
    this.job.set(j);
    clearInterval(this.poll);
    this.poll = setInterval(async () => {
      const cur = await this.api.job<ValidationResult>(j.id);
      this.job.set(cur);
      if (cur.state !== 'running') {
        clearInterval(this.poll);
        if (cur.result) this.res.set(cur.result);
      }
    }, 1000);
  }

  async apply() {
    const r = this.res();
    if (!r) return;
    this.weights.set((await this.api.saveWeights(r.tunedWeights)).weights);
    this.msg.set('Applied. Plans, the scanner and backtests now use these weights.');
  }

  async reset() {
    await this.api.resetWeights();
    this.weights.set(null);
    this.msg.set('Back to the default weights.');
  }

  label(k: string) { return CHECK_LABELS[k] ?? k; }
  pct(x: number | null | undefined) { return x === null || x === undefined ? '–' : x.toFixed(0) + '%'; }
  pf(s: SimStats) { return s.profitFactor === null ? '–' : s.profitFactor.toFixed(2); }
}
