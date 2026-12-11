import { ChangeDetectionStrategy, Component, computed, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { Api } from '../api';
import { Chart } from '../chart/chart';
import { InvestExtras } from '../components/invest-extras';
import { errText } from '../components/sizing-panel';
import { fmt2, fmtBig, fmtTime, investClass, yearOf } from '../format';
import { StockDetail } from '../models';

@Component({
  selector: 'app-invest-stock',
  imports: [FormsModule, RouterLink, Chart, InvestExtras],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <a routerLink="/invest" class="back">← Investing list</a>
    @if (err()) { <div class="card warn">{{ err() }}</div> }

    @if (d(); as d) {
      @let a = d.analysis;
      @let cur = d.stock.currency ? d.stock.currency + ' ' : '';
      <div class="head">
        <div>
          <h1>{{ d.stock.name }} <span class="muted sym">{{ d.stock.symbol }}</span></h1>
          <div class="muted">{{ d.stock.sector ? d.stock.sector + ' · ' : '' }}{{ a.growth.years + 1 }} years of financials ({{ a.years[0]?.year }}–{{ a.years[a.years.length - 1]?.year }})
            · source {{ sourceName(d.stock.source) }} · updated {{ fmtTime(d.stock.updated_at, true) }}</div>
          @if (d.stock.note) { <div class="muted note">ⓘ {{ d.stock.note }}</div> }
        </div>
        <div class="price-edit">
          <label class="muted">Price <input type="number" step="any" [(ngModel)]="newPrice" /></label>
          <button class="btn" (click)="setPrice()">Re-value</button>
          @if (d.stock.source === 'yfinance' || d.stock.source === 'sec') { <button class="btn" (click)="refetch(d.stock.source)">Refresh data</button> }
        </div>
      </div>

      @let cv = d.combined?.verdict || a.verdict;
      <div class="hero card" [class]="'hero card ' + investClass(cv)">
        <div class="top">
          <div>
            <span class="muted">Long-term verdict (fundamentals + weekly / daily timing)</span>
            <div class="verdict">{{ cv }}</div>
            <div>{{ d.combined?.action || a.action }}</div>
            @if (d.combined) { <div class="muted small">Fundamentals alone: {{ a.verdict }}. {{ a.action }}</div> }
          </div>
          <div class="score">
            <svg viewBox="0 0 36 36"><circle cx="18" cy="18" r="15.9" class="trk" /><circle cx="18" cy="18" r="15.9" class="val" [attr.stroke-dasharray]="a.qualityScore + ' 100'" /></svg>
            <b>{{ a.qualityScore }}</b><span>quality</span>
          </div>
        </div>
        <div class="levels">
          <div><span class="muted">Price</span><b>{{ cur }}{{ fmt2(a.value.price) }}</b></div>
          <div><span class="muted">Intrinsic value (est.)</span><b>{{ cur }}{{ fmt2(a.value.intrinsic) }}</b></div>
          <div><span class="muted">Buy below ({{ a.value.assumptions.marginOfSafetyPct }}% margin of safety)</span><b class="pos">{{ cur }}{{ fmt2(a.value.buyBelow) }}</b></div>
          <div><span class="muted">Upside to value</span><b [class]="(a.value.upsidePct ?? 0) >= 0 ? 'pos' : 'neg'">{{ a.value.upsidePct != null ? (a.value.upsidePct >= 0 ? '+' : '') + a.value.upsidePct.toFixed(0) + '%' : '–' }}</b></div>
          <div><span class="muted">Valuation</span><b>{{ a.valuation }}</b></div>
        </div>
        @for (f of a.redFlags; track f) { <div class="flag red">■ {{ f }}</div> }
      </div>

      @if (d.timing; as t) {
        <div class="card">
          <h2>When to buy (weekly / daily timing)</h2>
          @if (!t.ok) {
            <p class="muted">{{ t.error }}</p>
          } @else {
            <p><b [class]="t.timing === 'BUY' || t.timing === 'STARTER' ? 'pos' : t.timing === 'AVOID' ? 'neg' : ''">{{ t.timing }}</b> · {{ t.stage }}. {{ t.why }}</p>
            <div class="levels">
              <div><span class="muted">Buy zone</span><b>{{ cur }}{{ fmt2(t.zone.lo) }}–{{ fmt2(t.zone.hi) }}</b></div>
              <div><span class="muted">Thesis wrong on</span><b class="neg">weekly close &lt; {{ cur }}{{ fmt2(t.thesisStop) }}</b></div>
              <div><span class="muted">Target{{ t.targetWhy ? ' (' + t.targetWhy + ')' : '' }}</span><b class="pos">{{ t.target != null ? cur + fmt2(t.target) : '–' }}</b></div>
              <div><span class="muted">50-day / 30-week / 200-day</span><b>{{ fmt2(t.ma50) }} / {{ fmt2(t.w30) }} / {{ fmt2(t.ma200) }}</b></div>
              <div><span class="muted">52-week range</span><b>{{ fmt2(t.lo52) }}–{{ fmt2(t.hi52) }}</b></div>
            </div>
            <table class="tbl">
              <tr><th>Tranche</th><th>Buy at</th><th>Part</th><th>Qty{{ t.sizing ? ' (' + t.sizing.maxPositionPct + '% of ' + t.sizing.currency + ' ' + fmt2(t.sizing.balance) + ')' : '' }}</th></tr>
              @for (x of t.tranches; track x.n) {
                <tr><td>{{ x.n }}</td><td>{{ cur }}{{ fmt2(x.price) }}</td><td>{{ x.part }}</td><td>{{ x.qty ?? '–' }}</td></tr>
              }
            </table>
            <ul class="checks">
              @for (c of t.checks; track c.label) {
                <li><span [class]="c.ok === true ? 'pos' : c.ok === false ? 'neg' : 'muted'">{{ c.ok === true ? '✓' : c.ok === false ? '✗' : '–' }}</span> {{ c.label }} <span class="muted small">{{ c.detail }}</span></li>
              }
            </ul>
            <p class="muted small">Long-term timing only: the Trading tab's intraday rules never apply here. A Telegram alert is sent when this stock newly becomes a buy (checked daily after 16:00 IST).</p>
          }
        </div>
      }

      <div class="grid">
        <div class="card">
          <h2>Business quality checklist</h2>
          @for (g of groups(); track g) {
            <h3>{{ g }}</h3>
            <ul class="checks">
              @for (c of checksIn(g); track c.label) {
                <li [class]="c.ok === null ? 'na' : c.ok ? 'ok' : 'no'">
                  <span class="ic">{{ c.ok === null ? '–' : c.ok ? '✓' : '✗' }}</span>
                  <div>{{ c.label }} <span class="w">{{ c.weight }}</span><div class="muted small">{{ c.detail }}</div></div>
                </li>
              }
            </ul>
          }
        </div>
        <div>
          <div class="card">
            <h2>Valuation</h2>
            <table class="tbl">
              <tbody>
                <tr><td>P/E</td><td>{{ fmt2(a.ratios.pe) }}</td></tr>
                <tr><td>PEG (P/E ÷ growth)</td><td>{{ fmt2(a.ratios.peg) }}</td></tr>
                <tr><td>P/B</td><td>{{ fmt2(a.ratios.pb) }}</td></tr>
                <tr><td>Earnings yield vs risk-free {{ a.value.assumptions.riskFreePct }}%</td><td>{{ a.ratios.earningsYieldPct?.toFixed(1) ?? '–' }}%</td></tr>
                <tr><td>Free-cash-flow yield</td><td>{{ a.ratios.fcfYieldPct?.toFixed(1) ?? '–' }}%</td></tr>
                <tr><td>Market cap</td><td>{{ cur }}{{ fmtBig(a.ratios.marketCap) }}</td></tr>
                <tr><td>DCF value / share</td><td>{{ cur }}{{ fmt2(a.value.dcf?.perShare) }}</td></tr>
                <tr><td>Graham formula value</td><td>{{ cur }}{{ fmt2(a.value.grahamFormula) }}</td></tr>
                <tr><td>Graham number (defensive ceiling)</td><td>{{ cur }}{{ fmt2(a.value.grahamNumber) }}</td></tr>
                @if (a.value.justifiedPb) {
                  <tr><td title="Book value × (ROE − growth) ÷ (required return − growth): how banks are valued">Justified P/B value (banks)</td><td>{{ cur }}{{ fmt2(a.value.justifiedPb) }}</td></tr>
                }
              </tbody>
            </table>
            <p class="muted small">
              Growth assumed {{ a.value.growthAssumedPct.toFixed(1) }}% for 5 years, fading to {{ a.value.assumptions.terminalGrowthPct }}%, discounted at
              {{ a.value.assumptions.discountRatePct }}%.
              @if (a.value.dcf) { Terminal value is {{ a.value.dcf.terminalSharePct.toFixed(0) }}% of the DCF, so small assumption changes move it a lot. }
              Intrinsic value is the median of the DCF and Graham estimates.
            </p>
          </div>
          <div class="card">
            <h2>Strength scores</h2>
            <table class="tbl">
              <tbody>
                <tr><td>Piotroski F-score</td><td>{{ a.ratios.piotroski ? a.ratios.piotroski.score + ' / 9' : '–' }}</td></tr>
                <tr><td>Altman Z-score</td><td>{{ a.ratios.altmanZ != null ? a.ratios.altmanZ.toFixed(2) + (a.ratios.altmanZ >= 3 ? ' (safe)' : a.ratios.altmanZ >= 1.8 ? ' (grey zone)' : ' (distress)') : '–' }}</td></tr>
                <tr><td>Avg ROE / ROCE</td><td>{{ a.ratios.avgRoePct?.toFixed(1) ?? '–' }}% / {{ a.ratios.avgRocePct?.toFixed(1) ?? '–' }}%</td></tr>
                <tr><td>Revenue / EPS CAGR</td><td>{{ a.growth.revenueCagrPct?.toFixed(1) ?? '–' }}% / {{ a.growth.epsCagrPct?.toFixed(1) ?? '–' }}%</td></tr>
                <tr><td>Debt / equity</td><td>{{ fmt2(a.ratios.debtToEquity) }}</td></tr>
              </tbody>
            </table>
          </div>
        </div>
      </div>

      <app-invest-extras [symbol]="d.stock.symbol" [grid]="a.value.dcfGrid ?? null" [cur]="cur" />

      <div class="card">
        <h2>History</h2>
        <div class="two">
          <div>
            <h3>Revenue and net income</h3>
            <app-chart [t]="yearT()" [lines]="[
              { name: 'Revenue', values: col('revenue'), color: 'var(--series-1)' },
              { name: 'Net income', values: col('netIncome'), color: 'var(--series-2)' }
            ]" [height]="170" [xFormat]="yearOf" ariaLabel="Revenue and net income by year" />
          </div>
          <div>
            <h3>Returns and margin (%)</h3>
            <app-chart [t]="yearT()" [lines]="[
              { name: 'ROE %', values: col('roePct'), color: 'var(--series-1)' },
              { name: 'ROCE %', values: col('rocePct'), color: 'var(--series-2)' },
              { name: 'Net margin %', values: col('netMarginPct'), color: 'var(--series-3)' }
            ]" [height]="170" [xFormat]="yearOf" ariaLabel="ROE, ROCE and net margin by year" />
          </div>
        </div>
        <div class="scroll">
          <table class="tbl">
            <thead><tr><th>Year</th><th>Revenue</th><th>Net income</th><th>EPS</th><th>FCF</th><th>Net margin</th><th>ROE</th><th>ROCE</th><th>D/E</th><th>Cash conv.</th><th>Shares</th></tr></thead>
            <tbody>
              @for (y of a.years; track y.year) {
                <tr>
                  <td>{{ y.year }}</td><td>{{ fmtBig(y.revenue) }}</td><td [class]="y.netIncome < 0 ? 'neg' : ''">{{ fmtBig(y.netIncome) }}</td>
                  <td>{{ fmt2(y.eps) }}</td><td [class]="(y.fcf ?? 0) < 0 ? 'neg' : ''">{{ fmtBig(y.fcf) }}</td>
                  <td>{{ y.netMarginPct.toFixed(1) }}%</td><td>{{ y.roePct?.toFixed(1) ?? '–' }}%</td><td>{{ y.rocePct?.toFixed(1) ?? '–' }}%</td>
                  <td>{{ fmt2(y.debtToEquity) }}</td><td>{{ y.cashConversion?.toFixed(2) ?? '–' }}</td><td>{{ fmtBig(y.shares) }}</td>
                </tr>
              }
            </tbody>
          </table>
        </div>
      </div>

      @if (a.priceHistory; as ph) {
        <div class="card">
          <h2>Price history ({{ ph.years.toFixed(1) }} years)</h2>
          <app-chart [t]="pxT()" [lines]="[{ name: 'Close', values: pxV(), color: 'var(--series-1)' }]"
                     [refLines]="[{ value: ph.ma200, label: '200-day average' }]" [height]="200" ariaLabel="Price history" />
          <p>
            CAGR {{ ph.cagrPct?.toFixed(1) ?? '–' }}% · worst drawdown −{{ ph.maxDrawdownPct.toFixed(0) }}% · volatility {{ ph.volatilityPct?.toFixed(0) ?? '–' }}%/yr
            · {{ ph.fromHighPct?.toFixed(0) }}% from 52-week high · {{ ph.above200d ? 'above' : 'below' }} its 200-day average
          </p>
          <p class="muted small">
            A drawdown of −{{ ph.maxDrawdownPct.toFixed(0) }}% has happened before. Size the position so you could hold through that again without selling in panic.
          </p>
        </div>
      }

      <div class="card">
        <h2>How to act on this</h2>
        <ul class="howto">
          <li>Invest in stages: put in a third now if the verdict is INVEST or ACCUMULATE, and add on dips toward the buy-below price.</li>
          <li>Keep any one stock to a modest share of your portfolio (many investors cap it at 5–10%) and spread across sectors.</li>
          <li>Re-check every quarter when new results arrive. Sell if the business deteriorates (red flags appear or the quality score falls), not because the price dipped.</li>
          <li>The model reads numbers, not management, moat, governance or industry change. Read the annual report before committing serious money.</li>
        </ul>
        <button class="btn danger" (click)="remove()">Remove from list</button>
      </div>
    } @else if (!err()) {
      <p class="muted">Loading…</p>
    }
  `,
  styles: `
    .back { color: var(--text-secondary); text-decoration: none; font-size: 13px; }
    .head { display: flex; justify-content: space-between; align-items: flex-end; gap: 12px; margin: 8px 0 12px; flex-wrap: wrap; }
    .sym { font-size: 15px; font-weight: 400; }
    .note { font-size: 12px; max-width: 760px; margin-top: 4px; }
    .price-edit { display: flex; gap: 8px; align-items: center; } .price-edit input { width: 110px; margin-left: 6px; }
    .hero { border-left-width: 5px; }
    .hero.act-buy { border-left-color: var(--good); } .hero.act-sell { border-left-color: var(--critical); }
    .hero.act-consider { border-left-color: var(--warning); } .hero.act-hold { border-left-color: var(--border-strong); }
    .top { display: flex; justify-content: space-between; gap: 16px; }
    .verdict { font-size: 30px; font-weight: 800; }
    .act-buy .verdict { color: var(--good-text); } .act-sell .verdict { color: var(--critical-text); } .act-consider .verdict { color: var(--warning); }
    .score { position: relative; width: 100px; height: 100px; flex: none; text-align: center; }
    .score svg { position: absolute; inset: 0; transform: rotate(-90deg); }
    .score circle { fill: none; stroke-width: 3; } .trk { stroke: var(--border); } .val { stroke: var(--accent); stroke-linecap: round; }
    .score b { display: block; font-size: 26px; padding-top: 22px; } .score span { font-size: 10px; color: var(--text-secondary); }
    .levels { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; margin-top: 14px; }
    @media (max-width: 1000px) { .levels { grid-template-columns: repeat(2, 1fr); } }
    .levels div { background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column; }
    .levels b { font-size: 17px; font-variant-numeric: tabular-nums; }
    .flag { margin-top: 8px; padding: 6px 10px; border-radius: 6px; font-size: 13px; }
    .flag.red { background: rgba(220, 60, 61, .12); color: var(--critical-text); }
    .grid { display: grid; grid-template-columns: 1.2fr 1fr; gap: 12px; }
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: 16px; margin-bottom: 12px; }
    @media (max-width: 1000px) { .grid, .two { grid-template-columns: 1fr; } }
    h3 { font-size: 12px; color: var(--text-secondary); margin: 10px 0 4px; text-transform: uppercase; letter-spacing: .04em; }
    .checks { list-style: none; margin: 0; padding: 0; }
    .checks li { display: flex; gap: 10px; padding: 5px 0; border-bottom: 1px solid var(--border); }
    .ic { width: 18px; flex: none; font-weight: 700; text-align: center; }
    .ok .ic { color: var(--good-text); } .no .ic { color: var(--critical-text); } .na { opacity: .6; }
    .w { font-size: 10px; color: var(--text-tertiary); border: 1px solid var(--border-strong); border-radius: 4px; padding: 0 4px; margin-left: 4px; }
    .small { font-size: 12px; }
    .scroll { overflow: auto; }
    .howto { line-height: 1.8; padding-left: 18px; }
  `,
})
export class InvestStock {
  private api = inject(Api);
  private router = inject(Router);
  symbol = input.required<string>();
  d = signal<StockDetail | null>(null);
  err = signal('');
  newPrice: number | null = null;

  protected readonly fmt2 = fmt2;
  protected readonly yearOf = yearOf;
  protected readonly fmtBig = fmtBig;
  protected readonly fmtTime = fmtTime;
  protected readonly investClass = investClass;

  groups = computed(() => [...new Set((this.d()?.analysis.checks ?? []).map((c) => c.group))]);
  checksIn = (g: string) => (this.d()?.analysis.checks ?? []).filter((c) => c.group === g);
  // yearly points placed at mid-year timestamps so the chart's time axis works
  yearT = computed(() => (this.d()?.analysis.years ?? []).map((y) => Date.UTC(y.year, 6, 1)));
  col = (k: 'revenue' | 'netIncome' | 'roePct' | 'rocePct' | 'netMarginPct') => (this.d()?.analysis.years ?? []).map((y) => y[k] ?? null);
  pxT = computed(() => (this.d()?.analysis.priceHistory?.series ?? []).map((p) => p.t));
  pxV = computed(() => (this.d()?.analysis.priceHistory?.series ?? []).map((p) => p.c));

  constructor() {
    queueMicrotask(() => this.load());
  }

  async load() {
    try {
      const d = await this.api.stock(this.symbol());
      this.d.set(d);
      this.newPrice = d.stock.price;
      this.err.set('');
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  async setPrice() {
    if (!this.newPrice) return;
    try {
      this.d.set(await this.api.updateStockPrice(this.symbol(), Number(this.newPrice)));
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  protected sourceName(s: string) {
    return ({ yfinance: 'Yahoo Finance', sec: 'SEC EDGAR 10-K filings', screener: 'Screener.in export', manual: 'your CSV' } as Record<string, string>)[s] ?? s;
  }

  async refetch(source: 'yfinance' | 'sec') {
    try {
      this.d.set(await this.api.fetchStock(this.symbol(), source));
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  async remove() {
    if (!confirm('Remove this stock and its data?')) return;
    await this.api.deleteStock(this.symbol());
    this.router.navigate(['/invest']);
  }
}
