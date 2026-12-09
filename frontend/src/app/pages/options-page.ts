import { ChangeDetectionStrategy, Component, DestroyRef, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api';
import { errText } from '../components/sizing-panel';
import { fmtNum } from '../format';
import { OptionAnalysis } from '../models';

/** Indian options: the chart decides direction; the option chain, IV, theta and expiry decide the contract. */
@Component({
  selector: 'app-options-page',
  changeDetection: ChangeDetectionStrategy.OnPush,
  imports: [FormsModule, RouterLink],
  template: `
    <div class="page-head row between">
      <h1>Options (India)</h1>
      <div class="row">
        <select [(ngModel)]="symbol" (ngModelChange)="expiry = ''; load()">
          <optgroup label="Indices">@for (s of indices(); track s) { <option [value]="s">{{ s }}</option> }</optgroup>
          <optgroup label="Stocks">@for (s of stocks(); track s) { <option [value]="s">{{ s }}</option> }</optgroup>
        </select>
        @if (a(); as a) {
          <select [(ngModel)]="expiry" (ngModelChange)="load()">
            @for (e of a.expiries.slice(0, 8); track e.t) { <option [value]="e.date">{{ e.date }} · {{ e.dte.toFixed(1) }}d{{ e.weekly ? ' · weekly' : '' }}</option> }
          </select>
        }
        <button class="btn" (click)="load()" [disabled]="busy()">{{ busy() ? 'Loading…' : 'Refresh' }}</button>
      </div>
    </div>
    <p class="muted intro">The chart (top-down SMC/ICT on the underlying, plus chart patterns) decides <b>whether</b> and <b>which way</b>.
      The option chain, IV, theta and the expiry decide <b>which contract</b>, at what premium to exit, and how many lots. Advice only: nothing is sent to a broker.</p>
    @if (err()) { <p class="neg">{{ err() }}</p> }
    @if (a(); as a) {
      <div class="card hero" [class.go]="a.verdict === 'TRADE'" [class.stop]="a.verdict === 'NO TRADE'">
        <div class="row between">
          <div><span class="muted">{{ a.symbol }} · spot {{ fmtNum(a.spot) }} · lot {{ a.lotSize }} · expiry {{ a.expiry.date }} ({{ a.expiry.dte.toFixed(1) }} days)</span>
            <div class="verdict">{{ a.verdict }}</div>
            <div class="headline">{{ a.headline }}</div></div>
          <a class="btn small" [routerLink]="['/instrument', a.instrumentId]">Underlying chart</a>
        </div>
      </div>

      @if (a.recommendation; as r) {
        @if (r.legs.length) {
          <div class="card">
            <h2>The trade · {{ r.structure }}</h2>
            <table class="tbl">
              <thead><tr><th>Leg</th><th class="num">Premium</th><th class="num">Delta</th><th class="num">Theta / day</th><th class="num">IV</th><th class="num">OI</th></tr></thead>
              <tbody>
                @for (l of r.legs; track l.strike) {
                  <tr><td><b>{{ l.action }}</b> {{ a.symbol }} {{ l.strike }} {{ l.kind }}</td><td class="num">{{ fmtNum(l.premium) }}</td>
                    <td class="num">{{ l.delta.toFixed(2) }}</td><td class="num">{{ l.theta.toFixed(2) }}</td><td class="num">{{ (l.iv * 100).toFixed(1) }}%</td>
                    <td class="num">{{ l.oi ?? '–' }}</td></tr>
                }
              </tbody>
            </table>
            <div class="levels">
              <div><span class="muted">Net premium</span><b>{{ fmtNum(r.netPremium) }}</b></div>
              <div><span class="muted">Exit if premium falls to</span><b class="neg">{{ fmtNum(r.premiumStop) }}</b></div>
              @if (r.premiumTp1) { <div><span class="muted">Book half at</span><b class="pos">{{ fmtNum(r.premiumTp1) }}</b></div> }
              <div><span class="muted">Target premium</span><b class="pos">{{ fmtNum(r.premiumTarget) }}</b></div>
              <div><span class="muted">Lots</span><b>{{ r.lots ?? '–' }}</b></div>
            </div>
            <p class="small">Reward/risk on premium <b>{{ r.rr != null ? r.rr.toFixed(2) : '–' }}</b> · risk per lot ₹{{ fmtNum(r.riskPerLot) }}
              · max loss per lot ₹{{ fmtNum((r.maxLoss ?? 0) * a.lotSize) }}{{ r.maxProfit != null ? ' · max profit per lot ₹' + fmtNum(r.maxProfit * a.lotSize) : '' }}
              · breakeven at expiry {{ fmtNum(r.breakeven) }} · theta ₹{{ fmtNum(r.thetaPerDayLot) }} per lot per day.
              The premium stop and target are the option's value when the <b>underlying</b> reaches the chart's stop / target, after the theta paid while waiting.</p>
            @for (w of r.why; track $index) { <p class="small">{{ w }}</p> }
            @for (w of r.warnings; track $index) { <p class="small warn-t">▲ {{ w }}</p> }
          </div>
        } @else {
          <div class="card">@for (w of r.why; track $index) { <p>{{ w }}</p> }</div>
        }
      }

      <div class="grid2">
        <div class="card">
          <h2>Checklist</h2>
          @for (c of a.checks; track c.label) {
            <div class="chk"><span [class]="c.ok === true ? 'pos' : c.ok === false ? 'neg' : 'muted'">{{ c.ok === true ? '✓' : c.ok === false ? '✗' : '–' }}</span>
              <div><b>{{ c.label }}</b>{{ c.hard ? ' (must pass)' : '' }}<div class="muted small">{{ c.detail }}</div></div></div>
          }
          @if (a.volumeNote) { <p class="muted small">{{ a.volumeNote }}</p> }
        </div>
        <div class="card">
          <h2>Underlying · top-down</h2>
          @for (r of a.plan.roles ?? []; track r.role) {
            <div class="chk"><span [class]="r.status === 'ok' ? 'pos' : r.status === 'wait' ? 'warn-t' : 'muted'">{{ r.status === 'ok' ? '✓' : r.status === 'wait' ? '…' : '○' }}</span>
              <div><b>{{ r.label }} {{ r.name }}</b><div class="muted small">{{ r.detail }}</div></div></div>
          }
          @if (a.plan.direction && a.plan.stop != null) {
            <p class="small">Underlying: entry {{ fmtNum(a.plan.entry) }} · stop {{ fmtNum(a.plan.stop) }} · target {{ fmtNum(a.plan.target) }}</p>
          }
          <h3>Chart patterns</h3>
          @for (p of a.patterns; track $index) {
            <div class="small"><b [class.pos]="p.dir === 'bull'" [class.neg]="p.dir === 'bear'">{{ p.name }}</b> · {{ p.tf }} · {{ p.status }}
              @if (p.target != null) { · target {{ fmtNum(p.target) }} } <span class="muted">{{ p.detail }}</span></div>
          } @empty { <p class="muted small">No clear pattern on 15m / 1h.</p> }
          @if (a.fundamentals; as f) {
            <h3>Fundamentals</h3>
            <p class="small">{{ f.verdict ? f.verdict + (f.valuation ? ' · ' + f.valuation : '') : f.note }}</p>
          }
        </div>
      </div>

      <div class="grid2">
        <div class="card">
          <h2>Option chain</h2>
          @if (a.chainSource) { <p class="muted small">Source: {{ a.chainSource === 'nse' ? 'NSE website' : 'Upstox' }}{{ a.chainTime ? ' · as of ' + a.chainTime : '' }} · OI in contracts</p> }
          @if (a.chain; as c) {
            <div class="levels">
              <div><span class="muted">PCR (OI)</span><b>{{ c.pcr?.toFixed(2) ?? '–' }}</b></div>
              <div><span class="muted">Max pain</span><b>{{ c.maxPain ?? '–' }}</b></div>
              <div><span class="muted">Call wall</span><b class="neg">{{ c.callWall ?? '–' }}</b></div>
              <div><span class="muted">Put wall</span><b class="pos">{{ c.putWall ?? '–' }}</b></div>
            </div>
            <p class="small">Expected move to expiry ±{{ fmtNum(c.straddle) }} (ATM straddle): {{ fmtNum(c.expectedRange[0]) }} – {{ fmtNum(c.expectedRange[1]) }}.
              ATM IV {{ c.atmIv ? (c.atmIv * 100).toFixed(1) + '%' : '–' }}{{ c.skew != null ? ' · put skew ' + c.skew.toFixed(1) + ' pts' : '' }}.
              ATM build-up: calls {{ c.buildUp.ce ?? '–' }}, puts {{ c.buildUp.pe ?? '–' }}. Fresh writing: calls at {{ c.freshCallWriting ?? '–' }}, puts at {{ c.freshPutWriting ?? '–' }}.</p>
            @for (n of c.notes; track $index) { <p class="small">• {{ n }}</p> }
            @if (a.chainRows; as rows) {
              <table class="tbl chain">
                <thead><tr><th class="num">CE OI</th><th class="num">CE ΔOI</th><th class="num">CE</th><th class="num">Strike</th><th class="num">PE</th><th class="num">PE ΔOI</th><th class="num">PE OI</th></tr></thead>
                <tbody>
                  @for (r of rows; track r.strike) {
                    <tr [class.atm]="r.strike === c.atmStrike">
                      <td class="num">{{ big(r.ce.oi) }}</td><td class="num">{{ big(dOi(r.ce)) }}</td><td class="num">{{ fmtNum(r.ce.ltp) }}</td>
                      <td class="num"><b>{{ r.strike }}</b></td>
                      <td class="num">{{ fmtNum(r.pe.ltp) }}</td><td class="num">{{ big(dOi(r.pe)) }}</td><td class="num">{{ big(r.pe.oi) }}</td></tr>
                  }
                </tbody>
              </table>
            }
          } @else { <p class="neg small">Option chain unavailable: {{ a.chainError }}</p> }
        </div>
        <div class="card">
          <h2>Theta &amp; expiry · {{ a.decayFor.strike }} {{ a.decayFor.kind }}</h2>
          <p class="muted small">Premium if the underlying and IV ({{ (a.decayFor.iv * 100).toFixed(1) }}%, {{ a.decayFor.ivSource }}) stay where they are.
            Watch how fast it falls in the last two sessions.</p>
          <table class="tbl">
            <thead><tr><th>When</th><th class="num">Premium</th><th class="num">Theta / day</th><th class="num">Lost since previous</th></tr></thead>
            <tbody>
              @for (d of a.decay; track d.t) {
                <tr><td>{{ d.label }}</td><td class="num">{{ fmtNum(d.premium) }}</td><td class="num">{{ d.thetaDay.toFixed(2) }}</td>
                  <td class="num">{{ d.lostSincePrev != null ? fmtNum(d.lostSincePrev) : '' }}</td></tr>
              }
            </tbody>
          </table>
          @for (n of a.expiryNotes; track $index) { <p class="small">{{ n }}</p> }
          <p class="small muted">IV: {{ a.iv.state }}{{ a.iv.ivToRv ? ' (' + a.iv.ivToRv.toFixed(2) + '× realised)' : '' }}{{ a.iv.realisedVol ? ' · realised vol ' + (a.iv.realisedVol * 100).toFixed(1) + '%' : '' }}
            {{ a.iv.ivRank != null ? ' · IV rank ' + a.iv.ivRank.toFixed(0) : ' · IV rank after 20 days of history (' + a.iv.historyDays + ' so far)' }}</p>
        </div>
      </div>
    }
  `,
  styles: `
    .hero.go { border-left: 5px solid var(--good); } .hero.stop { border-left: 5px solid var(--critical); }
    .verdict { font-size: 22px; font-weight: 700; margin: 4px 0; }
    .levels { display: flex; flex-wrap: wrap; gap: 18px; margin: 10px 0; }
    .levels div { display: flex; flex-direction: column; }
    .grid2 { display: grid; grid-template-columns: repeat(auto-fit, minmax(420px, 1fr)); gap: 14px; }
    .chk { display: grid; grid-template-columns: 18px 1fr; gap: 6px; margin: 6px 0; }
    .chain td, .chain th { padding: 2px 6px; font-size: 12px; } .chain tr.atm { background: rgba(79, 140, 255, .15); }
    .warn-box { border-left: 4px solid #f59e0b; }
  `,
})
export class OptionsPage {
  private api = inject(Api);
  a = signal<OptionAnalysis | null>(null);
  err = signal('');
  busy = signal(false);
  indices = signal<string[]>(['NIFTY']);
  stocks = signal<string[]>([]);
  symbol = 'NIFTY';
  expiry = '';
  fmtNum = fmtNum;

  constructor() {
    this.api.optionSymbols().then((s) => { this.indices.set(s.indices); this.stocks.set(s.stocks); })
      .catch((e) => this.err.set(errText(e)));
    this.load();
    const t = setInterval(() => !document.hidden && !this.busy() && this.load(), 30000);
    inject(DestroyRef).onDestroy(() => clearInterval(t));
  }

  async load() {
    this.busy.set(true);
    try {
      const a = await this.api.options(this.symbol, this.expiry || undefined);
      this.a.set(a);
      this.expiry = a.expiry.date;
      this.err.set('');
    } catch (e) {
      this.err.set(errText(e));
    } finally {
      this.busy.set(false);
    }
  }

  dOi(q: { oi: number | null; prevOi: number | null }) { return q.oi != null && q.prevOi != null ? q.oi - q.prevOi : null; }
  big(x: number | null | undefined) {
    if (x == null) return '–';
    const a = Math.abs(x);
    return a >= 1e7 ? (x / 1e7).toFixed(2) + 'Cr' : a >= 1e5 ? (x / 1e5).toFixed(1) + 'L' : a >= 1e3 ? (x / 1e3).toFixed(1) + 'k' : x.toFixed(0);
  }
}
