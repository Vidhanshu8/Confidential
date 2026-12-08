import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { Api } from '../api';
import { Spark } from '../components/spark';
import { fmtBig, fmtNum, timeAgo } from '../format';
import { CotRow, MarketContext } from '../models';

/** Inter-market dashboard: DXY, VIX, yields, gold, equities, oil, and CFTC COT positioning. */
@Component({
  selector: 'app-markets-page',
  imports: [Spark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head">
      <h1>Markets &amp; positioning</h1>
      <button class="btn" (click)="load(true)" [disabled]="busy()">{{ busy() ? 'Refreshing…' : 'Refresh now' }}</button>
    </div>
    <p class="muted intro">
      Every trade sits inside a bigger picture. A strong dollar weighs on EURUSD and gold; a VIX above 25 means risk-off, where long
      index and crypto setups fail more often; rising yields pressure gold and growth stocks. COT shows where large speculators are
      positioned: when they're at a multi-year extreme, the crowded side is where the squeeze comes from.
    </p>
    @if (err()) { <div class="card warn">{{ err() }}</div> }
    @if (ctx(); as c) {
      @if (!c.enabled) { <div class="card warn">Market context is disabled (TSA_CONTEXT=0).</div> }
      <div class="card">
        <h2>Cross-market (daily)</h2>
        <table class="tbl">
          <thead><tr><th>Market</th><th class="num">Last</th><th class="num">1 day</th><th class="num">5 days</th><th>Trend vs 20-day avg</th><th>Last 30 days</th><th>Read</th></tr></thead>
          <tbody>
            @for (m of c.markets; track m.key) {
              <tr>
                <td><b>{{ m.key }}</b> <span class="muted small">{{ m.name }}</span></td>
                <td class="num">{{ fmtNum(m.last) }}</td>
                <td class="num" [class.pos]="(m.change1dPct ?? 0) > 0" [class.neg]="(m.change1dPct ?? 0) < 0">{{ pct(m.change1dPct) }}</td>
                <td class="num" [class.pos]="(m.change5dPct ?? 0) > 0" [class.neg]="(m.change5dPct ?? 0) < 0">{{ pct(m.change5dPct) }}</td>
                <td>{{ m.trend === 'up' ? '▲ up' : m.trend === 'down' ? '▼ down' : '▬ flat' }}</td>
                <td><app-spark [values]="m.spark" [width]="110" [height]="26" [label]="m.key" /></td>
                <td class="small muted">{{ read(m.key, m.last, m.trend) }}</td>
              </tr>
            } @empty {
              <tr><td colspan="7" class="muted">{{ c.refreshing ? 'Loading market data…' : 'No market data yet.' }}</td></tr>
            }
          </tbody>
        </table>
        <p class="muted small">Yahoo daily closes{{ c.marketsT ? ', updated ' + timeAgo(c.marketsT) : '' }}. Refreshed every 30 minutes.
          @if (c.error) { <span class="neg">{{ c.error }}</span> }</p>
      </div>

      <div class="card">
        <h2>CFTC Commitments of Traders · large speculators (non-commercial)</h2>
        <table class="tbl">
          <thead><tr><th>Market</th><th>Report</th><th class="num">Long</th><th class="num">Short</th><th class="num">Net</th><th class="num">Week Δ</th><th class="num">Net % OI</th><th>3-year index</th><th>Net, last 26 weeks</th></tr></thead>
          <tbody>
            @for (r of cot(); track r.asset) {
              <tr>
                <td><b>{{ r.asset }}</b> <span class="muted small">{{ r.market }}</span></td>
                <td class="small">{{ r.date }}</td>
                <td class="num">{{ fmtBig(r.long) }}</td>
                <td class="num">{{ fmtBig(r.short) }}</td>
                <td class="num" [class.pos]="r.net > 0" [class.neg]="r.net < 0">{{ fmtBig(r.net) }}</td>
                <td class="num" [class.pos]="r.change > 0" [class.neg]="r.change < 0">{{ r.change > 0 ? '+' : '' }}{{ fmtBig(r.change) }}</td>
                <td class="num">{{ r.netPctOI !== null ? r.netPctOI.toFixed(1) + '%' : '–' }}</td>
                <td><div class="meter" role="img" [attr.aria-label]="'COT index ' + r.index.toFixed(0)"><i [style.left.%]="r.index"></i></div>
                  <span class="small" [class.warn-t]="r.index >= 90 || r.index <= 10">{{ r.index.toFixed(0) }}{{ r.index >= 90 ? ' crowded long' : r.index <= 10 ? ' crowded short' : '' }}</span></td>
                <td><app-spark [values]="hist(r)" [width]="120" [height]="26" [showZero]="true" [label]="r.asset + ' net'" /></td>
              </tr>
            } @empty {
              <tr><td colspan="9" class="muted">No COT data yet.</td></tr>
            }
          </tbody>
        </table>
        <p class="muted small">
          Source: CFTC legacy futures-only report via publicreporting.cftc.gov{{ c.cotT ? ', fetched ' + timeAgo(c.cotT) : '' }}. Positions are as of
          Tuesday and published Friday. The index places this week's net position in its 3-year range (0 = most short, 100 = most long).
          USD uses the ICE dollar index contract. Extremes are a warning about crowding, not a timing signal by themselves.
        </p>
      </div>
    }
  `,
  styles: `
    .intro { max-width: 860px; margin-top: -6px; }
    .meter { display: inline-block; width: 90px; vertical-align: middle; margin-right: 6px; }
  `,
})
export class MarketsPage {
  private api = inject(Api);
  ctx = signal<MarketContext | null>(null);
  busy = signal(false);
  err = signal('');
  cot = computed(() => Object.values(this.ctx()?.cot ?? {}));
  protected readonly fmtNum = fmtNum;
  protected readonly fmtBig = fmtBig;
  protected readonly timeAgo = timeAgo;

  constructor() {
    this.load(false);
    // first visit: the backend fetches in the background, so poll briefly until data arrives
    let n = 0;
    const t = setInterval(() => {
      if (++n > 20 || (this.ctx()?.markets.length && this.cot().length)) return clearInterval(t);
      this.load(false);
    }, 3000);
    inject(DestroyRef).onDestroy(() => clearInterval(t));
  }

  async load(refresh: boolean) {
    this.busy.set(refresh);
    try {
      this.ctx.set(await this.api.marketContext(refresh));
      this.err.set('');
    } catch (e: unknown) {
      this.err.set((e as { error?: { detail?: string } }).error?.detail ?? 'Could not load market context.');
    } finally {
      this.busy.set(false);
    }
  }

  pct(x: number | null) { return x === null ? '–' : (x >= 0 ? '+' : '') + x.toFixed(2) + '%'; }
  hist(r: CotRow) { return r.history.map((h) => h.net); }

  read(key: string, last: number, trend: string) {
    switch (key) {
      case 'DXY': return trend === 'up' ? 'Dollar strength: headwind for EURUSD, GBPUSD, gold' : trend === 'down' ? 'Dollar weakness: tailwind for EUR, GBP, gold' : 'Dollar range-bound';
      case 'VIX': return last >= 25 ? 'Stressed: risk-off, cut size on long risk' : last < 15 ? 'Calm: trends persist, breakouts can be slow' : 'Normal volatility';
      case 'US10Y': return trend === 'up' ? 'Yields rising: pressure on gold and growth stocks' : trend === 'down' ? 'Yields falling: supportive for gold and growth' : 'Yields steady';
      case 'GOLD': return trend === 'up' ? 'Gold bid: risk aversion or a weaker dollar' : trend === 'down' ? 'Gold offered' : 'Gold flat';
      case 'SPX': return trend === 'up' ? 'Equities risk-on' : trend === 'down' ? 'Equities under pressure' : 'Equities flat';
      case 'OIL': return trend === 'up' ? 'Oil rising: inflation impulse, CAD supportive' : trend === 'down' ? 'Oil falling' : 'Oil flat';
      default: return '';
    }
  }
}
