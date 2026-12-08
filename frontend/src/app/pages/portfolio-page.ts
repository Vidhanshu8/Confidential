import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api';
import { errText } from '../components/sizing-panel';
import { fmt2, fmtBig, investClass } from '../format';
import { Portfolio, PortfolioSettings } from '../models';

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** Long-term portfolio: weights, concentration limits, rebalancing hints, dividend calendar. */
@Component({
  selector: 'app-portfolio-page',
  imports: [FormsModule, RouterLink],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Portfolio</h1><span class="muted">Holdings you enter here; nothing is linked to a broker</span></div>
    @if (err()) { <div class="card warn">{{ err() }}</div> }

    <div class="card">
      <h2>Add or update a holding</h2>
      <div class="row">
        <input [(ngModel)]="f.symbol" placeholder="Symbol (INFY.NS, AAPL)" aria-label="Symbol" />
        <input type="number" [(ngModel)]="f.qty" placeholder="Quantity" min="0" step="any" class="w100" aria-label="Quantity" />
        <input type="number" [(ngModel)]="f.avgPrice" placeholder="Average price" min="0" step="any" class="w120" aria-label="Average price" />
        <input type="number" [(ngModel)]="f.targetPct" placeholder="Target %" min="0" max="100" step="0.5" class="w90" aria-label="Target weight" />
        <button class="btn primary" (click)="save()" [disabled]="busy()">{{ busy() ? 'Saving…' : 'Save' }}</button>
      </div>
      <p class="muted small">Prices come from the stock's analysis (if fetched in the last 3 days) or Yahoo. Analyse a holding on the Stocks tab to get its verdict and valuation into the hints.</p>
    </div>

    @if (p(); as p) {
      <div class="tiles top">
        <div class="tile"><div class="k">Value ({{ p.settings.baseCurrency }})</div><div class="v">{{ fmtBig(p.totalBase) }}</div></div>
        <div class="tile"><div class="k">Cost</div><div class="v">{{ fmtBig(p.costBase) }}</div></div>
        <div class="tile"><div class="k">Unrealised</div><div class="v" [class.pos]="p.totalBase >= p.costBase" [class.neg]="p.totalBase < p.costBase">
          {{ p.costBase ? ((p.totalBase / p.costBase - 1) * 100).toFixed(1) + '%' : '–' }}</div></div>
        <div class="tile"><div class="k">Largest position</div><div class="v">{{ p.concentration.top1Pct !== null ? p.concentration.top1Pct.toFixed(1) + '%' : '–' }}</div></div>
        <div class="tile"><div class="k">Top 3</div><div class="v">{{ p.concentration.top3Pct !== null ? p.concentration.top3Pct.toFixed(1) + '%' : '–' }}</div></div>
        <div class="tile" title="1 / sum of squared weights: how many equal-sized positions your portfolio behaves like"><div class="k">Effective positions</div>
          <div class="v">{{ p.concentration.effectivePositions?.toFixed(1) ?? '–' }}</div></div>
        <div class="tile"><div class="k">Est. annual dividends</div><div class="v">{{ fmtBig(p.annualIncomeBase) }}</div>
          <div class="small muted">{{ p.totalBase ? ((p.annualIncomeBase / p.totalBase) * 100).toFixed(2) + '% yield' : '' }}</div></div>
      </div>

      @if (p.hints.length) {
        <div class="card">
          <h2>Rebalancing hints</h2>
          @for (h of p.hints; track h.text) { <div [class]="'hint ' + h.kind">{{ icon(h.kind) }} {{ h.text }}</div> }
          <p class="muted small">Hints follow your limits (position {{ p.settings.maxPositionPct }}%, sector {{ p.settings.maxSectorPct }}%) and each stock's fundamentals verdict. Trim and add gradually; taxes and costs matter.</p>
        </div>
      }

      <div class="card">
        <h2>Holdings</h2>
        <div class="scroll">
          <table class="tbl">
            <thead><tr><th>Stock</th><th>Sector</th><th class="num">Qty</th><th class="num">Avg</th><th class="num">Price</th><th class="num">P&amp;L</th>
              <th class="num">Value ({{ p.settings.baseCurrency }})</th><th>Weight</th><th class="num">Target</th><th>Verdict</th><th></th></tr></thead>
            <tbody>
              @for (h of p.holdings; track h.symbol) {
                <tr>
                  <td><a [routerLink]="['/invest', h.symbol]"><b>{{ h.symbol }}</b></a><div class="muted small">{{ h.name !== h.symbol ? h.name : '' }}</div></td>
                  <td class="small">{{ h.sector }}</td>
                  <td class="num">{{ h.qty }}</td>
                  <td class="num">{{ fmt2(h.avgPrice) }}</td>
                  <td class="num">{{ h.price !== null ? h.currency + ' ' + fmt2(h.price) : '–' }}</td>
                  <td class="num" [class.pos]="(h.pnlPct ?? 0) > 0" [class.neg]="(h.pnlPct ?? 0) < 0">{{ h.pnlPct !== null ? h.pnlPct.toFixed(1) + '%' : '–' }}</td>
                  <td class="num">{{ fmtBig(h.valueBase) }}</td>
                  <td><div class="wbar" [class.over]="(h.weightPct ?? 0) > p.settings.maxPositionPct"><i [style.width.%]="h.weightPct ?? 0"></i></div>
                    <span class="small">{{ h.weightPct !== null ? h.weightPct.toFixed(1) + '%' : '–' }}</span></td>
                  <td class="num">{{ h.targetPct !== null ? h.targetPct + '%' : '–' }}</td>
                  <td>@if (h.verdict) { <span [class]="'pill ' + investClass(h.verdict)">{{ h.verdict }}</span> } @else { <span class="muted small">not analysed</span> }</td>
                  <td><button class="btn sm" (click)="edit(h.symbol, h.qty, h.avgPrice, h.targetPct)">Edit</button>
                    <button class="btn sm danger" (click)="remove(h.symbol)">✕</button></td>
                </tr>
              } @empty {
                <tr><td colspan="11" class="muted">No holdings yet.</td></tr>
              }
            </tbody>
          </table>
        </div>
      </div>

      <div class="two">
        <div class="card">
          <h2>Sector weights</h2>
          @for (s of p.sectors; track s.sector) {
            <div class="sec">
              <span>{{ s.sector }}</span>
              <div class="wbar" [class.over]="s.weightPct > p.settings.maxSectorPct"><i [style.width.%]="s.weightPct"></i></div>
              <span class="num small">{{ s.weightPct.toFixed(1) }}%</span>
            </div>
          }
          <p class="muted small">Bars beyond the limit turn amber. Limit: {{ p.settings.maxSectorPct }}% per sector.</p>
        </div>
        <div class="card">
          <h2>Dividend calendar</h2>
          @if (upcoming().length) {
            <h3>Upcoming ex-dates</h3>
            @for (c of upcoming(); track c.symbol + c.t) { <div class="small">{{ date(c.t!) }} · <b>{{ c.symbol }}</b>{{ c.amount ? ' · last ' + fmt2(c.amount) : '' }}</div> }
          }
          <h3>Usual payout months (last 12 months)</h3>
          <div class="months">
            @for (m of months; track $index) {
              <div class="m" [class.on]="byMonth()[$index].length">
                <b>{{ m }}</b>
                @for (s of byMonth()[$index]; track s) { <span class="small">{{ s }}</span> }
              </div>
            }
          </div>
          <p class="muted small">From Yahoo dividend history. Ex-dates are announced by the company; check before relying on them.</p>
        </div>
      </div>

      <div class="card">
        <h2>Limits</h2>
        <div class="row">
          <label>Base currency <input [(ngModel)]="s.baseCurrency" maxlength="3" class="w60" /></label>
          <label>Max position % <input type="number" [(ngModel)]="s.maxPositionPct" min="1" max="100" class="w70" /></label>
          <label>Max sector % <input type="number" [(ngModel)]="s.maxSectorPct" min="1" max="100" class="w70" /></label>
          <label>Min holdings <input type="number" [(ngModel)]="s.minPositions" min="1" max="100" class="w70" /></label>
          <button class="btn" (click)="saveSettings()">Save limits</button>
        </div>
      </div>
      @for (e of p.errors; track e) { <p class="neg small">{{ e }}</p> }
    } @else if (!err()) {
      <p class="muted">Loading prices…</p>
    }
  `,
  styles: `
    .top { margin-bottom: 12px; }
    .row label { display: inline-flex; gap: 6px; align-items: center; }
    .w60 { width: 60px; } .w70 { width: 70px; } .w90 { width: 90px; } .w100 { width: 100px; } .w120 { width: 120px; }
    .hint { padding: 6px 10px; border-left: 3px solid var(--border-strong); margin: 4px 0; background: var(--surface-1); border-radius: 4px; }
    .hint.trim { border-color: var(--warning); } .hint.add { border-color: var(--good); } .hint.review { border-color: var(--critical); }
    .wbar { display: inline-block; width: 90px; height: 8px; background: var(--surface-3); border-radius: 4px; vertical-align: middle; margin-right: 6px; overflow: hidden; }
    .wbar i { display: block; height: 100%; background: var(--series-1); border-radius: 4px; }
    .wbar.over i { background: var(--warning); }
    .sec { display: grid; grid-template-columns: 1fr 100px 50px; gap: 8px; align-items: center; margin: 4px 0; }
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    @media (max-width: 900px) { .two { grid-template-columns: 1fr; } }
    h3 { font-size: 13px; color: var(--text-secondary); margin: 10px 0 4px; }
    .months { display: grid; grid-template-columns: repeat(6, 1fr); gap: 6px; }
    .m { border: 1px solid var(--border); border-radius: 6px; padding: 4px 6px; min-height: 44px; display: flex; flex-direction: column; color: var(--text-tertiary); }
    .m.on { color: var(--text-primary); border-color: var(--series-1); }
    .btn.sm { padding: 2px 8px; font-size: 12px; }
    a { color: var(--text-primary); }
  `,
})
export class PortfolioPage {
  private api = inject(Api);
  p = signal<Portfolio | null>(null);
  err = signal('');
  busy = signal(false);
  f = { symbol: '', qty: null as number | null, avgPrice: null as number | null, targetPct: null as number | null };
  s: PortfolioSettings = { baseCurrency: 'INR', maxPositionPct: 15, maxSectorPct: 35, minPositions: 8 };
  protected readonly months = MONTHS;
  protected readonly fmt2 = fmt2;
  protected readonly fmtBig = fmtBig;
  protected readonly investClass = investClass;

  upcoming = computed(() => (this.p()?.dividendCalendar ?? []).filter((c) => c.t));
  byMonth = computed(() => {
    const out: string[][] = MONTHS.map(() => []);
    for (const c of this.p()?.dividendCalendar ?? []) if (c.month) out[c.month - 1].push(c.symbol);
    return out;
  });

  constructor() {
    this.load();
  }

  async load() {
    try {
      const p = await this.api.portfolio();
      this.p.set(p);
      this.s = { ...p.settings };
      this.err.set('');
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  async save() {
    if (!this.f.symbol.trim() || !this.f.qty || !this.f.avgPrice) {
      this.err.set('Symbol, quantity and average price are required.');
      return;
    }
    this.busy.set(true);
    try {
      await this.api.saveHolding(this.f.symbol.trim(), { qty: Number(this.f.qty), avgPrice: Number(this.f.avgPrice),
        targetPct: this.f.targetPct === null || (this.f.targetPct as unknown) === '' ? null : Number(this.f.targetPct) });
      this.f = { symbol: '', qty: null, avgPrice: null, targetPct: null };
      await this.load();
    } catch (e) {
      this.err.set(errText(e));
    } finally {
      this.busy.set(false);
    }
  }

  edit(symbol: string, qty: number, avgPrice: number, targetPct: number | null) {
    this.f = { symbol, qty, avgPrice, targetPct };
    window.scrollTo({ top: 0, behavior: 'smooth' });
  }

  async remove(sym: string) {
    if (!confirm(`Remove ${sym} from the portfolio?`)) return;
    await this.api.deleteHolding(sym);
    this.load();
  }

  async saveSettings() {
    try {
      await this.api.savePortfolioSettings({ ...this.s, maxPositionPct: Number(this.s.maxPositionPct), maxSectorPct: Number(this.s.maxSectorPct),
        minPositions: Number(this.s.minPositions) });
      this.load();
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  icon(kind: string) { return kind === 'trim' ? '▼' : kind === 'add' ? '▲' : kind === 'review' ? '⚠' : '◆'; }
  date(t: number) { return new Date(t).toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' }); }
}
