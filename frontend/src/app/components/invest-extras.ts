import { ChangeDetectionStrategy, Component, inject, input, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { fmt2, fmtBig } from '../format';
import { DcfGrid, Ownership, PeerCompare, Quarterly } from '../models';
import { errText } from './sizing-panel';

/** DCF sensitivity, peer comparison, quarterly trend and ownership for one stock. */
@Component({
  selector: 'app-invest-extras',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (grid(); as g) {
      <div class="card">
        <h2>DCF sensitivity · value per share</h2>
        <table class="tbl grid">
          <thead><tr><th>Discount rate ↓ / growth →</th>@for (x of g.growthsPct; track x) { <th class="num" [class.base]="near(x, g.basePct.growth)">{{ x.toFixed(1) }}%</th> }</tr></thead>
          <tbody>
            @for (r of g.rows; track r.discountRatePct) {
              <tr>
                <th [class.base]="r.discountRatePct === g.basePct.discount">{{ r.discountRatePct.toFixed(1) }}%</th>
                @for (c of r.cells; track c.growthPct) {
                  <td class="num" [class.base]="r.discountRatePct === g.basePct.discount && near(c.growthPct, g.basePct.growth)"
                      [class.pos]="(c.upsidePct ?? 0) >= 25" [class.neg]="(c.upsidePct ?? 0) < 0"
                      [title]="c.upsidePct !== null ? (c.upsidePct >= 0 ? '+' : '') + c.upsidePct.toFixed(0) + '% vs price' : ''">
                    {{ cur() }}{{ fmt2(c.value) }}
                  </td>
                }
              </tr>
            }
          </tbody>
        </table>
        <p class="muted small">The outlined cell is the base case. Green = at least 25% above today's price (margin of safety), red = below it. If only the
          optimistic corner looks cheap, the stock isn't cheap.</p>
      </div>
    }

    <div class="two">
      <div class="card">
        <h2>Peers{{ peers()?.industry ? ' · ' + peers()!.industry : '' }}</h2>
        <div class="row">
          <input [(ngModel)]="peerText" placeholder="Peer symbols, e.g. TCS.NS, WIPRO.NS, HCLTECH.NS" class="grow" aria-label="Peer symbols" />
          <button class="btn" (click)="savePeers()" [disabled]="busyPeers()">{{ busyPeers() ? 'Loading…' : 'Compare' }}</button>
        </div>
        @if (peerErr()) { <p class="neg small">{{ peerErr() }}</p> }
        @if (peers(); as p) {
          @if (p.compare.length && p.peers.length) {
            <table class="tbl">
              <thead><tr><th>Metric</th><th class="num">This stock</th><th class="num">Peer median</th><th>vs peers</th></tr></thead>
              <tbody>
                @for (c of p.compare; track c.key) {
                  <tr><td>{{ c.label }}</td><td class="num">{{ fmt2(c.value) }}</td><td class="num">{{ fmt2(c.median) }}</td>
                    <td [class.pos]="c.verdict === 'better'" [class.neg]="c.verdict === 'worse'">{{ c.verdict ?? '–' }}</td></tr>
                }
              </tbody>
            </table>
            <p class="muted small">Peers: @for (x of p.peers; track x.symbol) { <span>{{ x.name }} ({{ x.symbol }}) </span> }</p>
          } @else {
            <p class="muted small">{{ p.note ?? 'No peer data.' }}</p>
          }
          @for (e of p.errors; track e) { <p class="neg small">{{ e }}</p> }
        }
      </div>

      <div class="card">
        <h2>Ownership</h2>
        @if (own(); as o) {
          <table class="tbl">
            <tbody>
              <tr><td>{{ o.insiderLabel }}</td><td class="num">{{ o.insiderPct !== null ? o.insiderPct.toFixed(1) + '%' : '–' }}</td></tr>
              <tr><td>Institutions</td><td class="num">{{ o.institutionPct !== null ? o.institutionPct.toFixed(1) + '%' : '–' }}</td></tr>
              @if (o.manual.promoterPct != null) { <tr><td>Promoter holding (entered)</td><td class="num">{{ o.manual.promoterPct }}%{{ o.manual.promoterPctPrev != null ? ' (was ' + o.manual.promoterPctPrev + '%)' : '' }}</td></tr> }
              @if (o.manual.pledgePct != null) { <tr><td>Promoter shares pledged (entered)</td><td class="num" [class.neg]="o.manual.pledgePct >= 10">{{ o.manual.pledgePct }}%</td></tr> }
            </tbody>
          </table>
          @for (f of o.flags; track f) { <p class="neg small">⚠ {{ f }}</p> }
          @if (o.pledgeNote) { <p class="muted small">{{ o.pledgeNote }}</p> }
        } @else if (ownErr()) {
          <p class="muted small">{{ ownErr() }}</p>
        }
        <div class="row own">
          <label>Promoter % <input type="number" [(ngModel)]="prom" min="0" max="100" step="0.01" class="w70" /></label>
          <label>Previous % <input type="number" [(ngModel)]="promPrev" min="0" max="100" step="0.01" class="w70" /></label>
          <label>Pledged % <input type="number" [(ngModel)]="pledge" min="0" max="100" step="0.01" class="w70" /></label>
          <button class="btn" (click)="saveOwn()">Save</button>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>Quarterly trend{{ q()?.currency ? ' · ' + q()!.currency : '' }}</h2>
      @if (q(); as q) {
        @if (q.quarters.length) {
          <table class="tbl">
            <thead><tr><th>Quarter</th><th class="num">Revenue</th><th class="num">YoY</th><th class="num">QoQ</th><th class="num">Operating margin</th><th class="num">Net income</th><th class="num">NI YoY</th><th class="num">EPS</th></tr></thead>
            <tbody>
              @for (x of q.quarters; track x.date) {
                <tr><td>{{ x.date }}</td><td class="num">{{ fmtBig(x.revenue) }}</td>
                  <td class="num" [class.pos]="(x.revYoYPct ?? 0) > 0" [class.neg]="(x.revYoYPct ?? 0) < 0">{{ pct(x.revYoYPct) }}</td>
                  <td class="num">{{ pct(x.revQoQPct) }}</td>
                  <td class="num">{{ x.opMarginPct !== null ? x.opMarginPct.toFixed(1) + '%' : '–' }}</td>
                  <td class="num" [class.neg]="(x.netIncome ?? 0) < 0">{{ fmtBig(x.netIncome) }}</td>
                  <td class="num" [class.pos]="(x.niYoYPct ?? 0) > 0" [class.neg]="(x.niYoYPct ?? 0) < 0">{{ pct(x.niYoYPct) }}</td>
                  <td class="num">{{ fmt2(x.eps) }}</td></tr>
              }
            </tbody>
          </table>
          @for (n of q.notes; track n) { <p class="small">{{ n }}</p> }
        } @else { <p class="muted small">Yahoo has no quarterly statements for this symbol.</p> }
      } @else if (qErr()) {
        <p class="muted small">{{ qErr() }}</p>
      } @else { <p class="muted small">Loading…</p> }
    </div>
  `,
  styles: `
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    @media (max-width: 900px) { .two { grid-template-columns: 1fr; } }
    .grow { flex: 1; min-width: 200px; }
    .grid th.base, .grid td.base { outline: 2px solid var(--accent); outline-offset: -2px; }
    .own { margin-top: 10px; }
    .own label { display: inline-flex; gap: 4px; align-items: center; font-size: 12px; }
    .w70 { width: 70px; }
  `,
})
export class InvestExtras {
  private api = inject(Api);
  symbol = input.required<string>();
  grid = input<DcfGrid | null>(null);
  cur = input('');
  peers = signal<PeerCompare | null>(null);
  q = signal<Quarterly | null>(null);
  own = signal<Ownership | null>(null);
  busyPeers = signal(false);
  peerErr = signal('');
  qErr = signal('');
  ownErr = signal('');
  peerText = '';
  prom: number | null = null;
  promPrev: number | null = null;
  pledge: number | null = null;
  protected readonly fmt2 = fmt2;
  protected readonly fmtBig = fmtBig;

  constructor() {
    queueMicrotask(() => this.load());
  }

  async load() {
    const s = this.symbol();
    this.busyPeers.set(true);
    this.api.stockPeers(s).then((p) => { this.peers.set(p); this.peerText = p.peers.map((x) => x.symbol).join(', '); })
      .catch((e) => this.peerErr.set(errText(e))).finally(() => this.busyPeers.set(false));
    this.api.stockQuarterly(s).then((q) => this.q.set(q)).catch((e) => this.qErr.set(errText(e)));
    this.api.stockOwnership(s).then((o) => this.setOwn(o)).catch((e) => this.ownErr.set(errText(e)));
  }

  private setOwn(o: Ownership) {
    this.own.set(o);
    this.prom = o.manual.promoterPct ?? null;
    this.promPrev = o.manual.promoterPctPrev ?? null;
    this.pledge = o.manual.pledgePct ?? null;
  }

  async savePeers() {
    this.busyPeers.set(true);
    this.peerErr.set('');
    try {
      this.peers.set(await this.api.saveStockPeers(this.symbol(), this.peerText.split(/[\s,]+/).filter(Boolean)));
    } catch (e) {
      this.peerErr.set(errText(e));
    } finally {
      this.busyPeers.set(false);
    }
  }

  async saveOwn() {
    const n = (x: number | null) => (x === null || (x as unknown) === '' ? null : Number(x));
    try {
      this.setOwn(await this.api.saveStockOwnership(this.symbol(), { promoterPct: n(this.prom), promoterPctPrev: n(this.promPrev), pledgePct: n(this.pledge) }));
      this.ownErr.set('');
    } catch (e) {
      this.ownErr.set(errText(e));
    }
  }

  near(a: number, b: number) { return Math.abs(a - b) < 0.05; }
  pct(x: number | null) { return x === null ? '–' : (x >= 0 ? '+' : '') + x.toFixed(1) + '%'; }
}
