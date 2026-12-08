import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { Api } from '../api';
import { candleLabel, fmtNum, timeAgo, verdictClass } from '../format';
import { HistorySource, Job, ScanResult, ScanRow, Watchlist } from '../models';

/** Scan a watchlist with the plan engine and rank TAKE / CONSIDER setups. */
@Component({
  selector: 'app-scanner-page',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Scanner</h1></div>
    <p class="muted intro">
      Runs the full trade-plan engine (multi-timeframe SMC/ICT, key levels, regime, R:R gates) over a watchlist and lists only the setups
      it would take. A professional doesn't look at 40 charts; they let the checklist filter them and study the 2–3 that pass.
    </p>

    <div class="card">
      <div class="row">
        <select [ngModel]="wlId()" (ngModelChange)="pick($event)" aria-label="Watchlist">
          @for (w of lists(); track w.id) { <option [value]="w.id">{{ w.name }} ({{ w.symbols.length }})</option> }
        </select>
        <button class="btn primary" (click)="run()" [disabled]="running()">{{ running() ? 'Scanning…' : 'Scan now' }}</button>
        <button class="btn" (click)="editing.set(!editing())">{{ editing() ? 'Close editor' : 'Edit watchlists' }}</button>
        @if (result(); as r) { <span class="muted small">Last scan {{ timeAgo(r.t) }} · {{ r.scanned }} symbols</span> }
      </div>
      @if (job(); as j) {
        @if (j.state === 'running') {
          <div class="progress" role="progressbar" [attr.aria-valuenow]="j.done" [attr.aria-valuemax]="j.total"><i [style.width.%]="j.total ? (100 * j.done) / j.total : 3"></i></div>
          <span class="muted small">{{ j.done }}/{{ j.total }} · {{ j.message }}</span>
        } @else if (j.state === 'error') {
          <p class="neg">Scan failed: {{ j.error }}</p>
        }
      }
      @if (editing()) {
        <div class="editor">
          <div class="row">
            <label>Name <input [(ngModel)]="ed.name" /></label>
            <label>Source
              <select [(ngModel)]="ed.source">
                @for (s of sources(); track s.id) { <option [value]="s.id">{{ s.name }}</option> }
              </select>
            </label>
            <label>Candles
              <select [(ngModel)]="ed.sec">
                @for (i of intervals(); track i) { <option [ngValue]="i">{{ candleLabel(i) }}</option> }
              </select>
            </label>
            <label>Days <input type="number" [(ngModel)]="ed.days" min="5" max="3650" class="w80" /></label>
            <label title="Per-side fees + spread in % of price, used for the after-cost R:R gate. Empty = account default.">Cost %
              <input type="number" [(ngModel)]="ed.feePct" min="0" max="5" step="0.005" class="w80" placeholder="acct" /></label>
          </div>
          <label class="block">Symbols (one per line or comma-separated, max 60)
            <textarea rows="5" [(ngModel)]="edSymbols"></textarea>
          </label>
          <div class="row">
            <button class="btn primary" (click)="saveList(false)">Save changes</button>
            <button class="btn" (click)="saveList(true)">Save as new watchlist</button>
            <button class="btn danger" (click)="deleteList()" [disabled]="lists().length < 2">Delete this watchlist</button>
            @if (edMsg()) { <span class="small" [class.neg]="edErr()">{{ edMsg() }}</span> }
          </div>
          <p class="muted small">Symbol formats follow the data source: Yahoo EURUSD=X / ^NSEI / RELIANCE.NS, Binance BTCUSDT, MT5 your broker's names (XAUUSDm on Exness), Upstox NSE_EQ|INE…</p>
        </div>
      }
    </div>

    @if (result(); as r) {
      <div class="card">
        <h2>Setups ({{ r.setups.length }})</h2>
        @if (r.setups.length) {
          <table class="tbl">
            <thead><tr><th>Symbol</th><th>Verdict</th><th class="num">Score</th><th class="num">Price</th><th class="num">Entry / limit</th><th class="num">Stop</th><th class="num">Target</th><th class="num">R:R</th><th>Context</th><th></th></tr></thead>
            <tbody>
              @for (s of r.setups; track s.symbol) {
                <tr>
                  <td><b>{{ s.symbol }}</b><div class="muted small">{{ s.name !== s.symbol ? s.name : '' }}</div></td>
                  <td><span [class]="'pill ' + verdictClass(s.verdict, s.direction)">{{ s.verdict }} · {{ s.direction }}</span></td>
                  <td class="num">{{ s.score }}</td>
                  <td class="num">{{ fmtNum(s.price) }}</td>
                  <td class="num">{{ fmtNum(s.entry) }}{{ s.limitEntry ? ' / ' + fmtNum(s.limitEntry) : '' }}</td>
                  <td class="num">{{ fmtNum(s.stop) }}</td>
                  <td class="num">{{ fmtNum(s.target) }}</td>
                  <td class="num" [title]="s.costR != null ? 'costs ' + s.costR.toFixed(2) + 'R' : ''">{{ s.rr?.toFixed(1) }}</td>
                  <td class="small">
                    {{ s.htf ? 'HTF ' + s.htf : '' }}{{ s.killZone ? ' · ' + s.killZone : '' }}{{ s.regime ? ' · ' + s.regime : '' }}
                    @for (n of s.newsBlackout ?? []; track n) { <div class="warn-t">⚠ news: {{ n }}</div> }
                    @for (w of (s.warnings ?? []).slice(0, 2); track w) { <div class="muted">{{ w }}</div> }
                  </td>
                  <td><button class="btn" (click)="open(s)" [disabled]="opening() === s.symbol">{{ opening() === s.symbol ? 'Loading…' : 'Open' }}</button></td>
                </tr>
              }
            </tbody>
          </table>
        } @else {
          <p class="muted">Nothing passes the checklist right now. That's a normal result: no setup is a position too.</p>
        }
        @if (openErr()) { <p class="neg">{{ openErr() }}</p> }
      </div>
      <div class="card">
        <h2>No trade ({{ r.others.length }})</h2>
        <table class="tbl">
          <thead><tr><th>Symbol</th><th>Bias</th><th class="num">Score</th><th>Why not</th></tr></thead>
          <tbody>
            @for (s of r.others; track s.symbol) {
              <tr>
                <td>{{ s.symbol }}</td>
                <td>{{ s.direction ?? '–' }}</td>
                <td class="num">{{ s.score }}</td>
                <td class="small muted">{{ s.blockers?.length ? s.blockers!.join('; ') : s.headline }}</td>
              </tr>
            }
          </tbody>
        </table>
        @if (r.errors.length) {
          <p class="small neg">Could not scan: @for (e of r.errors; track e.symbol) { <span>{{ e.symbol }} ({{ e.error }}) </span> }</p>
        }
      </div>
    }
  `,
  styles: `
    .intro { max-width: 860px; margin-top: -6px; }
    .editor { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 12px; display: grid; gap: 10px; }
    .editor label { display: inline-flex; gap: 6px; align-items: center; }
    .editor label.block { display: grid; gap: 4px; }
    .w80 { width: 80px; }
  `,
})
export class ScannerPage {
  private api = inject(Api);
  private router = inject(Router);
  lists = signal<Watchlist[]>([]);
  sources = signal<HistorySource[]>([]);
  wlId = signal('');
  job = signal<Job<ScanResult> | null>(null);
  result = signal<ScanResult | null>(null);
  running = computed(() => this.job()?.state === 'running');
  editing = signal(false);
  opening = signal('');
  openErr = signal('');
  edMsg = signal('');
  edErr = signal(false);
  ed: Watchlist = { id: '', name: '', source: 'yahoo', sec: 3600, days: 120, symbols: [] };
  edSymbols = '';
  intervals() { return this.sources().find((s) => s.id === this.ed.source)?.intervals ?? [3600]; }
  private poll?: ReturnType<typeof setInterval>;
  protected readonly fmtNum = fmtNum;
  protected readonly timeAgo = timeAgo;
  protected readonly verdictClass = verdictClass;
  protected readonly candleLabel = candleLabel;

  constructor() {
    this.init();
    inject(DestroyRef).onDestroy(() => clearInterval(this.poll));
  }

  async init() {
    const [l, s] = await Promise.all([this.api.watchlists(), this.api.historySources().catch(() => [])]);
    this.lists.set(l);
    this.sources.set(s);
    if (l.length) this.pick(l[0].id);
  }

  async pick(id: string) {
    this.wlId.set(id);
    const w = this.lists().find((x) => x.id === id);
    if (w) {
      this.ed = { ...w };
      this.edSymbols = w.symbols.join('\n');
    }
    const r = await this.api.scanLatest(id);
    this.result.set(r.result);
    if (r.job?.state === 'running' && r.job.meta['watchlist'] === w?.name) this.track(r.job);
  }

  async run() {
    this.track(await this.api.runScan(this.wlId()));
  }

  private track(j: Job<ScanResult>) {
    this.job.set(j);
    clearInterval(this.poll);
    this.poll = setInterval(async () => {
      const cur = await this.api.job<ScanResult>(j.id);
      this.job.set(cur);
      if (cur.state !== 'running') {
        clearInterval(this.poll);
        if (cur.result) this.result.set(cur.result);
      }
    }, 1000);
  }

  async open(s: ScanRow) {
    this.opening.set(s.symbol);
    this.openErr.set('');
    try {
      const r = await this.api.fetchHistory({ source: s.source!, symbol: s.symbol, candleSec: s.sec!, days: 120, autoUpdate: true });
      this.router.navigate(['/instrument', r.instrumentId]);
    } catch (e: unknown) {
      this.openErr.set((e as { error?: { detail?: string } }).error?.detail ?? 'Could not load the instrument.');
    } finally {
      this.opening.set('');
    }
  }

  async saveList(asNew: boolean) {
    const symbols = this.edSymbols.split(/[\n,]+/).map((x) => x.trim()).filter(Boolean);
    const id = asNew ? 'wl-' + Date.now().toString(36) : this.ed.id;
    const item: Watchlist = { ...this.ed, id, symbols, sec: Number(this.ed.sec), days: Number(this.ed.days),
      feePct: this.ed.feePct === null || this.ed.feePct === undefined || (this.ed.feePct as unknown) === '' ? null : Number(this.ed.feePct) };
    const next = asNew ? [...this.lists(), item] : this.lists().map((w) => (w.id === id ? item : w));
    try {
      this.lists.set(await this.api.saveWatchlists(next));
      this.edErr.set(false);
      this.edMsg.set('Saved.');
      this.pick(id);
    } catch (e: unknown) {
      this.edErr.set(true);
      const d = (e as { error?: { detail?: unknown } }).error?.detail;
      this.edMsg.set(typeof d === 'string' ? d : 'Check the symbols, source and interval.');
    }
  }

  async deleteList() {
    if (!confirm(`Delete the watchlist "${this.ed.name}"?`)) return;
    const next = this.lists().filter((w) => w.id !== this.ed.id);
    this.lists.set(await this.api.saveWatchlists(next));
    this.pick(next[0].id);
  }
}
