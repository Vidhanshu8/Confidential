import { ChangeDetectionStrategy, Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Router, RouterLink } from '@angular/router';
import { Api } from '../api';
import { errText } from '../components/sizing-panel';
import { fmtNum, investClass, timeAgo } from '../format';
import { InvestSettings, ProviderStatus, StockRow } from '../models';

@Component({
  selector: 'app-invest-list',
  imports: [FormsModule, RouterLink],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Investing · fundamental analysis</h1></div>
    <p class="muted intro">
      For long-term positions the question isn't "where will price go this week" but "is this a good business, and am I paying a fair price for it?"
      Each stock is scored on growth, returns on capital, cash quality and balance-sheet strength, then valued (DCF + Graham) with a margin of safety.
    </p>

    <div class="card">
      <h2>Analyse a stock</h2>
      <div class="add">
        <input placeholder="Symbol, e.g. INFY.NS or AAPL" [(ngModel)]="symbol" (keyup.enter)="fetch()" />
        <select [(ngModel)]="source" title="Where to get the financial statements" [disabled]="!provider()?.enabled">
          <option value="auto">Auto (SEC for US, else Yahoo)</option>
          <option value="yfinance">Yahoo Finance</option>
          <option value="sec">SEC EDGAR (US only)</option>
        </select>
        <button class="btn primary" (click)="fetch()" [disabled]="!symbol || busy() || !provider()?.enabled">{{ busy() ? 'Fetching…' : 'Fetch & analyse' }}</button>
      </div>
      <p class="muted small">
        {{ provider()?.note }} Indian stocks on Yahoo use a suffix: <code>INFY.NS</code> (NSE) or <code>INFY.BO</code> (BSE).
        Yahoo gives about 4 years of statements. For 10 years of Indian data, upload the Screener.in export below.
      </p>

      <details class="scr">
        <summary>Upload a Screener.in Excel export (Indian stocks, 10 years)</summary>
        <div class="manual">
          <label>Excel file (.xlsx) <input type="file" accept=".xlsx" (change)="readXlsx($event)" /></label>
          <label>Symbol (optional) <input [(ngModel)]="scrSymbol" placeholder="from the file if blank" /></label>
          <label>Current price (optional) <input type="number" step="any" min="0" [(ngModel)]="scrPrice" placeholder="from the file if blank" /></label>
          <label class="chk"><input type="checkbox" [(ngModel)]="scrFinancial" /> Bank / NBFC / insurer</label>
          <div class="row">
            <button class="btn primary" (click)="screener()" [disabled]="!xlsx || busy()">Analyse</button>
          </div>
        </div>
        <p class="muted small">
          On screener.in, open the company page and click <b>Export to Excel</b> (needs a free login). The app reads the file's
          <i>Data Sheet</i> tab: 10 years of P&amp;L, balance sheet and cash flow, in Rs crore.
        </p>
      </details>

      <details [open]="!provider()?.enabled">
        <summary>Or enter the data yourself (CSV of annual financials)</summary>
        <div class="manual">
          <label>Symbol <input [(ngModel)]="symbol" /></label>
          <label>Company name <input [(ngModel)]="name" /></label>
          <label>Currency <input [(ngModel)]="currency" placeholder="INR, USD…" /></label>
          <label>Current price <input type="number" step="any" min="0" [(ngModel)]="price" /></label>
          <label class="chk"><input type="checkbox" [(ngModel)]="isFinancial" /> Bank / NBFC / insurer (skip debt &amp; liquidity tests)</label>
          <label>Annual financials CSV <input type="file" accept=".csv" (change)="read($event, 'fin')" /></label>
          <label>Price history CSV (optional: date, close) <input type="file" accept=".csv" (change)="read($event, 'px')" /></label>
          <div class="row">
            <button class="btn primary" (click)="manual()" [disabled]="!symbol || !price || !finCsv || busy()">Analyse</button>
            <a href="/api/invest/template" target="_blank">Download CSV template</a>
          </div>
          <p class="muted small">
            One row per year (5–10 years is best). Required: year, revenue, net_income, equity, shares_outstanding. The more of the other columns you fill
            (operating income, cash flow, capex, debt, current assets/liabilities, retained earnings), the more checks can run. Use the same units throughout.
          </p>
        </div>
      </details>
      @if (msg()) { <p class="neg">{{ msg() }}</p> }
    </div>

    <div class="card">
      <h2>Your list</h2>
      <table class="tbl">
        <thead><tr><th>Symbol</th><th>Company</th><th>Verdict</th><th>Quality</th><th>Valuation</th><th>Upside to value</th><th>Price</th><th>Data</th></tr></thead>
        <tbody>
          @for (s of stocks(); track s.symbol) {
            <tr class="click" [routerLink]="['/invest', s.symbol]">
              <td><b>{{ s.symbol }}</b></td><td>{{ s.name }}</td>
              <td><span [class]="'pill ' + investClass(s.verdict)">{{ s.verdict }}</span></td>
              <td>{{ s.quality }}/100</td><td>{{ s.valuation }}</td>
              <td [class]="(s.upside ?? 0) >= 0 ? 'pos' : 'neg'">{{ s.upside != null ? (s.upside >= 0 ? '▲ +' : '▼ ') + s.upside.toFixed(0) + '%' : '–' }}</td>
              <td>{{ s.currency }} {{ fmtNum(s.price) }}</td>
              <td class="muted">{{ s.source }} · {{ timeAgo(s.updated_at) }}</td>
            </tr>
          } @empty {
            <tr><td colspan="8" class="muted">No stocks yet.</td></tr>
          }
        </tbody>
      </table>
    </div>

    @if (st(); as v) {
      <div class="card">
        <h2>Valuation assumptions</h2>
        <div class="assume">
          <label title="The annual return you require. Higher = more conservative valuations">Required return % <input type="number" step="0.5" [(ngModel)]="v.discountRatePct" /></label>
          <label>Terminal growth % <input type="number" step="0.5" [(ngModel)]="v.terminalGrowthPct" /></label>
          <label title="How far below intrinsic value you want to buy">Margin of safety % <input type="number" step="5" [(ngModel)]="v.marginOfSafetyPct" /></label>
          <label title="Long government bond yield in your market">Risk-free rate % <input type="number" step="0.25" [(ngModel)]="v.riskFreePct" /></label>
          <label title="Cap on the growth rate used in valuation, however fast the past was">Max growth assumed % <input type="number" step="1" [(ngModel)]="v.maxGrowthPct" /></label>
          <button class="btn" (click)="saveSettings(v)">Save &amp; re-value all</button>
          @if (setMsg()) { <span class="muted">{{ setMsg() }}</span> }
        </div>
      </div>
    }
  `,
  styles: `
    .intro { max-width: 860px; margin-top: -6px; }
    .add { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    .add input { width: 260px; }
    details { margin-top: 12px; } summary { cursor: pointer; color: var(--text-secondary); }
    .add select { width: auto; }
    .manual { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 6px 24px; margin-top: 10px; }
    .manual label { display: flex; justify-content: space-between; align-items: center; gap: 10px; font-size: 13px; }
    .manual label input:not([type='checkbox']) { width: 180px; }
    .chk { justify-content: flex-start !important; }
    .row { display: flex; gap: 14px; align-items: center; }
    .row a { color: var(--accent); }
    .small { font-size: 12px; }
    .click { cursor: pointer; } .click:hover td { background: var(--surface-3); }
    .assume { display: flex; flex-wrap: wrap; gap: 10px 20px; align-items: center; }
    .assume label { display: flex; flex-direction: column; font-size: 12px; color: var(--text-secondary); gap: 3px; }
    .assume input { width: 110px; }
  `,
})
export class InvestList {
  private api = inject(Api);
  private router = inject(Router);
  stocks = signal<StockRow[]>([]);
  provider = signal<ProviderStatus | null>(null);
  source: 'auto' | 'yfinance' | 'sec' = 'auto';
  xlsx = '';
  scrSymbol = '';
  scrPrice: number | null = null;
  scrFinancial = false;
  st = signal<InvestSettings | null>(null);
  busy = signal(false);
  msg = signal('');
  setMsg = signal('');
  symbol = '';
  name = '';
  currency = '';
  price: number | null = null;
  isFinancial = false;
  finCsv = '';
  pxCsv = '';
  protected readonly fmtNum = fmtNum;
  protected readonly timeAgo = timeAgo;
  protected readonly investClass = investClass;

  constructor() {
    this.load();
    this.api.investProvider().then((p) => this.provider.set(p), () => {});
    this.api.investSettings().then((s) => this.st.set({ ...s }), () => {});
  }

  async load() {
    try {
      this.stocks.set(await this.api.stocks());
    } catch (e) {
      this.msg.set(errText(e));
    }
  }

  async read(e: Event, which: 'fin' | 'px') {
    const f = (e.target as HTMLInputElement).files?.[0];
    if (!f) return;
    const text = await f.text();
    if (which === 'fin') this.finCsv = text;
    else this.pxCsv = text;
  }

  async fetch() {
    if (!this.symbol || !this.provider()?.enabled) return;
    await this.run(() => this.api.fetchStock(this.symbol.trim(), this.source));
  }

  async readXlsx(e: Event) {
    const f = (e.target as HTMLInputElement).files?.[0];
    if (!f) return;
    const buf = new Uint8Array(await f.arrayBuffer());
    let bin = '';
    for (let i = 0; i < buf.length; i += 0x8000) bin += String.fromCharCode(...buf.subarray(i, i + 0x8000));
    this.xlsx = btoa(bin);
  }

  async screener() {
    await this.run(() =>
      this.api.screenerStock({
        fileBase64: this.xlsx, symbol: this.scrSymbol.trim() || null,
        price: this.scrPrice ? Number(this.scrPrice) : null, isFinancial: this.scrFinancial,
      }),
    );
  }

  async manual() {
    await this.run(() =>
      this.api.manualStock({
        symbol: this.symbol, name: this.name || undefined, currency: this.currency || undefined,
        isFinancial: this.isFinancial, price: Number(this.price), financialsCsv: this.finCsv, priceCsv: this.pxCsv || null,
      }),
    );
  }

  private async run(fn: () => Promise<{ stock: { symbol: string } }>) {
    this.busy.set(true);
    this.msg.set('');
    try {
      const r = await fn();
      this.router.navigate(['/invest', r.stock.symbol]);
    } catch (e) {
      this.msg.set(errText(e));
    } finally {
      this.busy.set(false);
    }
  }

  async saveSettings(v: InvestSettings) {
    try {
      this.st.set({ ...(await this.api.saveInvestSettings(v)) });
      this.setMsg.set('Saved. All stocks re-valued.');
      this.load();
    } catch (e) {
      this.setMsg.set(errText(e));
    }
  }
}
