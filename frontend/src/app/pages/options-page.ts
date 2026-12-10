import { ChangeDetectionStrategy, Component, DestroyRef, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { RouterLink } from '@angular/router';
import { Api } from '../api';
import { errText } from '../components/sizing-panel';
import { fmtNum } from '../format';
import { OptForward, OptionAnalysis } from '../models';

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
    <p class="muted intro">Index options (NIFTY, BANKNIFTY …) are read <b>intraday</b>: option writers' OI flow, futures VWAP and OI, the opening range,
      fast structure, CPR, VIX and NIFTY↔BANKNIFTY divergence decide <b>which way</b>; the chain, IV and theta decide <b>which strike</b> (ATM and ITM shown),
      and when price is walled between OI walls it says so and shows the selling side. Stock options use the chart's top-down plan.
      Advice only: nothing is sent to a broker.</p>
    @if (err()) { <p class="neg">{{ err() }}</p> }
    @if (a(); as a) {
      <div class="card hero" [class.go]="a.verdict === 'TRADE' || a.verdict === 'HOLD'" [class.stop]="a.verdict === 'NO TRADE'" [class.sell]="a.verdict === 'SELL (walled)'">
        <div class="row between">
          <div><span class="muted">{{ a.symbol }} · spot {{ fmtNum(a.spot) }} · lot {{ a.lotSize }} · expiry {{ a.expiry.date }} ({{ a.expiry.dte.toFixed(1) }} days)</span>
            <div class="verdict">{{ a.verdict }}</div>
            <div class="headline">{{ a.headline }}</div></div>
          <a class="btn small" [routerLink]="['/instrument', a.instrumentId]">Underlying chart</a>
        </div>
      </div>

      @if (a.menu; as m) {
        <div class="card">
          <h2>Strikes{{ m.preview ? ' · preview (outside trade hours)' : '' }}</h2>
          @if (m.pick) { <p class="small"><b>Suggested: {{ m.pick.side === 'buy' ? 'BUY ' + a.symbol + ' ' + m.pick.label : m.pick.label }}</b> · {{ m.pick.why }}</p> }
          @if (m.buy.length) {
            <div class="cards">
              @for (c of m.buy; track c.tag) {
                <div class="opt" [class.picked]="m.pick?.label === c.label">
                  <div class="row between"><b>BUY {{ a.symbol }} {{ c.label }}</b><span class="tag">{{ c.tag }}{{ m.pick?.label === c.label ? ' · suggested' : '' }}</span></div>
                  <div class="muted small">now ₹{{ fmtNum(c.ltp) }} · delta {{ c.delta.toFixed(2) }} · IV {{ (c.iv * 100).toFixed(1) }}% · time value ₹{{ fmtNum(c.timeValue) }}</div>
                  <div class="levels">
                    <div><span class="muted">Buy at</span><b>₹{{ fmtNum(c.entryZone[0]) }}–{{ fmtNum(c.entryZone[1]) }}</b><span class="muted small">index {{ fmtNum(c.indexEntry) }}</span></div>
                    <div><span class="muted">Stop</span><b class="neg">₹{{ fmtNum(c.stop) }}</b><span class="muted small">index {{ fmtNum(c.indexStop) }} {{ c.stopAt }}</span></div>
                    <div><span class="muted">T1</span><b class="pos">₹{{ fmtNum(c.tp1) }}</b><span class="muted small">{{ c.rr1.toFixed(2) }}R · {{ c.tp1At }}</span></div>
                    <div><span class="muted">T2</span><b class="pos">₹{{ fmtNum(c.tp2) }}</b><span class="muted small">{{ c.rr2.toFixed(2) }}R · {{ c.tp2At }}</span></div>
                  </div>
                  <div class="small">{{ c.lots ?? '–' }} lot(s) of {{ a.lotSize }} · risk ₹{{ fmtNum(c.riskPerLot) }}/lot · cost ₹{{ fmtNum(c.costPerLot) }}/lot ·
                    theta ₹{{ fmtNum(-c.thetaPerHourLot) }}/lot per hour</div>
                  @if (!c.liquid) { <div class="small warn-t">▲ {{ c.illiquid }}</div> }
                </div>
              }
            </div>
          }
          @if (m.sell.length) {
            <h3>Selling (hedged spreads)</h3>
            @for (x of m.sell; track x.label) {
              <div class="opt">
                <div class="row between"><b>{{ x.label }}</b><span class="tag">{{ x.name }}</span></div>
                <div class="small">Credit ₹{{ fmtNum(x.creditPerLot) }}/lot · max loss ₹{{ fmtNum(x.maxLossPerLot) }}/lot · exit if the index closes a 5m candle beyond {{ fmtNum(x.stopIndex) }}
                  (≈ ₹{{ fmtNum(x.lossAtStopPerLot) }}/lot) · decay by 15:15 ≈ ₹{{ fmtNum(x.decayByExitPerLot) }}/lot · {{ x.lots ?? '–' }} lot(s) · short delta {{ x.shortDelta.toFixed(2) }}</div>
                @if (x.warning) { <div class="small warn-t">▲ {{ x.warning }}</div> }
              </div>
            }
          }
          @for (n of m.notes; track $index) { <p class="small muted">{{ n }}</p> }
        </div>
      } @else if (a.recommendation; as r) {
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
        @if (a.indexBias; as b) {
        <div class="card">
          <h2>Index bias · intraday · <span [class.pos]="b.bias === 'BULLISH'" [class.neg]="b.bias === 'BEARISH'">{{ b.bias }} {{ b.score > 0 ? '+' : '' }}{{ b.score }}</span></h2>
          <p class="muted small">Weighted votes over the checks with data ({{ b.coverage }}% of the weight); ±{{ b.rule.biasAt }} calls a direction.
            No new trades after {{ b.rule.noNewAfter }}, exit by {{ b.rule.exitBy }}.</p>
          @for (g of b.gates; track $index) { <p class="small warn-t">▲ {{ g }}</p> }
          @for (c of b.checks; track c.key) {
            <div class="chk"><span [class]="c.vote === 1 ? 'pos' : c.vote === -1 ? 'neg' : 'muted'">{{ c.vote === 1 ? '▲' : c.vote === -1 ? '▼' : c.vote === 0 ? '•' : '–' }}</span>
              <div><b>{{ c.label }}</b> <span class="muted small">w{{ c.weight }}</span><div class="muted small">{{ c.detail }}</div></div></div>
          }
          @if (b.lock; as lk) {
            @switch (lk.status) {
              @case ('stopped-valid') { <p class="small warn-t"><b>Stopped, but still valid.</b> {{ lk.reason }}</p> }
              @case ('hunted') { <p class="small warn-t">{{ lk.reason }}</p> }
              @case ('new') { <p class="small pos"><b>New {{ lk.direction }} setup locked</b> ({{ kindName(lk.kind) }}){{ lk.pick ? ' · strike ' + lk.pick : '' }}. Levels stay fixed.</p> }
              @case ('active') { <p class="small pos"><b>Locked {{ lk.direction }}</b> ({{ kindName(lk.kind) }}) · {{ lk.minutes }} min · now {{ (lk.progressR ?? 0) >= 0 ? '+' : '' }}{{ (lk.progressR ?? 0).toFixed(2) }}R{{ lk.tp1Hit ? ' · T1 hit, stop at breakeven' : '' }}{{ lk.pick ? ' · strike ' + lk.pick : '' }}</p>
                @if (b.fresh; as f) { <p class="muted small">Latest read alone: {{ f.bias }} {{ f.score > 0 ? '+' : '' }}{{ f.score }}. Not a reason to exit; your stop is.</p> } }
              @default { <p class="small" [class.neg]="lk.status === 'exit' || lk.status === 'invalidated'">{{ lk.status === 'exit' || lk.status === 'invalidated' ? 'Get out: ' : 'Last setup ended: ' }}{{ lk.reason }}</p> }
            }
          }
          @if (b.entrySetup; as es) {
            @if (es.range || es.stage !== 'trend') {
              <p class="small">@if (es.range; as r) { Range <b>{{ fmtNum(r.lo) }}–{{ fmtNum(r.hi) }}</b> ({{ r.candles * 5 }} min, {{ r.state }}) · }
                entry style <b>{{ b.entryStyle === 'range' ? 'range (sweep / retest)' : 'market' }}</b> · <span class="muted">{{ es.note }}</span></p>
            }
          }
          @if (b.plan; as p) {
            <p class="small">Index plan{{ p.kind && p.kind !== 'market' ? ' (' + kindName(p.kind) + ')' : '' }}: <b>{{ p.direction }}</b> at {{ fmtNum(p.entry) }} · stop {{ fmtNum(p.stop) }} ({{ p.stopAt }}) ·
              T1 {{ fmtNum(p.tp1) }} ({{ p.tp1At }}, {{ p.rr1?.toFixed(1) }}R) · T2 {{ fmtNum(p.tp2) }} ({{ p.tp2At }}, {{ p.rr2?.toFixed(1) }}R)</p>
          }
          <h3>Levels</h3>
          <p class="small">@for (l of b.levels; track l.name) { <span class="lvl" [class.above]="l.price > b.spot">{{ l.name }} {{ fmtNum(l.price) }}</span> }</p>
        </div>
        } @else {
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
        }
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
            @if (a.flow; as f) {
              <h3>Intraday OI flow{{ f.bias ? ' · ' + f.bias : '' }}</h3>
              @if (f.ok && !f.warming) {
                @for (r of f.reasons ?? []; track $index) { <p class="small">• {{ r }}</p> } @empty { <p class="small muted">No clear writing either way in the last 5–30 minutes.</p> }
              } @else { <p class="small muted">{{ f.warming || f.error }}</p> }
              @if (f.walled; as w) { <p class="small" [class.warn-t]="w.walled">{{ w.note }}</p> }
            }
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

    @if (fwd(); as f) {
      <div class="card">
        <h2>Forward test · index options (live shadow trades on real premiums)</h2>
        <p class="muted small">Every live TRADE records both the ATM and the ITM card; every SELL (walled) records its spreads. Exits follow the card on
          the index's 1m candles (stop · half at T1 then breakeven · T2 · 15:15), priced from the option's last price in the stored chain snapshots.
          {{ f.running ? 'Recording during market hours.' : 'Not recording: the chain poller in the backend is off.' }}</p>
        @if (f.summary.styles; as st) {
          @if (st['market'].n || st['range'].n) {
            <h3>Entry style: market vs range (sweep / breakout retest)</h3>
            <p class="muted small">Both styles are recorded on the same days whichever one your panel uses. <b>Hunted</b> = bought options stopped out
              at their stop after which the index still reached T1 the same day (before a 5m close beyond the setup's structure): the
              "stopped, then it worked" losses. Decide after 30+ closed trades each, on average R and ₹ per lot, not on hunts alone.</p>
            <table class="tbl">
              <thead><tr><th>Style</th><th class="num">Trades</th><th class="num">Win %</th><th class="num">Avg R</th><th class="num">Total R</th><th class="num">₹ per lot</th><th class="num">Hunted</th></tr></thead>
              <tbody>
                @for (row of [['Market entry', st['market']], ['Range: sweep / retest', st['range']]]; track $index) {
                  @let s = $any(row[1]);
                  <tr><td>{{ row[0] }}</td><td class="num">{{ s.n }}</td><td class="num">{{ s.winRate?.toFixed(0) }}</td>
                    <td class="num" [class.pos]="(s.avgR ?? 0) > 0" [class.neg]="(s.avgR ?? 0) < 0">{{ s.avgR?.toFixed(2) }}</td>
                    <td class="num">{{ s.totalR?.toFixed(1) }}</td><td class="num">{{ fmtNum(s.pnlPerLot) }}</td>
                    <td class="num">{{ s.huntChecked ? s.hunted + '/' + s.huntChecked + ' stops' : '–' }}</td></tr>
                }
              </tbody>
            </table>
          }
        }
        @if (f.summary.overall.n) {
          <table class="tbl">
            <thead><tr><th>Group</th><th class="num">Trades</th><th class="num">Win %</th><th class="num">Avg R</th><th class="num">Total R</th><th class="num">₹ per lot</th></tr></thead>
            <tbody>
              @for (g of groupRows(f); track g.name) {
                <tr><td>{{ g.name }}</td><td class="num">{{ g.s.n }}</td><td class="num">{{ g.s.winRate?.toFixed(0) }}</td>
                  <td class="num" [class.pos]="(g.s.avgR ?? 0) > 0" [class.neg]="(g.s.avgR ?? 0) < 0">{{ g.s.avgR?.toFixed(2) }}</td>
                  <td class="num">{{ g.s.totalR?.toFixed(1) }}</td><td class="num">{{ fmtNum(g.s.pnlPerLot) }}</td></tr>
              }
            </tbody>
          </table>
        } @else { <p class="small">No closed shadow trades yet{{ f.summary.open ? ' (' + f.summary.open + ' running)' : '' }}. They appear once the market is open and the read says TRADE or SELL (walled).</p> }
        @if (f.trades.length) {
          <table class="tbl chain">
            <thead><tr><th>Opened</th><th>Trade</th><th class="num">Entry</th><th class="num">Exit</th><th>Why out</th><th class="num">R</th><th class="num">₹/lot</th></tr></thead>
            <tbody>
              @for (t of f.trades.slice(0, 30); track t.id) {
                <tr><td>{{ when(t.opened_t) }}</td><td>{{ t.side === 'buy' ? 'BUY' : '' }} {{ t.symbol }} {{ t.label }} <span class="muted">{{ t.tag }}{{ t.picked ? ' ★' : '' }}{{ t.side === 'buy' ? ' · ' + (t.style ?? 'market') : '' }}</span></td>
                  <td class="num">{{ fmtNum(t.entry) }}</td><td class="num">{{ t.exit != null ? fmtNum(t.exit) : 'open' }}</td>
                  <td>{{ t.exit_reason ?? '' }}{{ t.price_source === 'model' ? ' (model price)' : '' }}{{ t.hunted ? ' · hunted' : '' }}</td>
                  <td class="num" [class.pos]="(t.r ?? 0) > 0" [class.neg]="(t.r ?? 0) < 0">{{ t.r != null ? t.r.toFixed(2) : '' }}</td>
                  <td class="num">{{ t.pnl_lot != null ? fmtNum(t.pnl_lot) : '' }}</td></tr>
              }
            </tbody>
          </table>
          <p class="muted small">★ = the strike the read suggested. Entry = ask at the signal (spreads: the credit); exits use last traded prices, so real fills may be a little worse.</p>
        }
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
    .hero.sell { border-left: 5px solid #f59e0b; }
    .cards { display: grid; grid-template-columns: repeat(auto-fit, minmax(320px, 1fr)); gap: 12px; }
    .opt { border: 1px solid var(--border, rgba(127,127,127,.3)); border-radius: 8px; padding: 10px 12px; margin: 6px 0; }
    .opt.picked { border-color: var(--good); box-shadow: 0 0 0 1px var(--good) inset; }
    .tag { font-size: 11px; padding: 1px 6px; border-radius: 4px; background: rgba(127,127,127,.15); }
    .lvl { display: inline-block; margin: 2px 8px 2px 0; color: var(--good); } .lvl.above { color: var(--critical); }
  `,
})
export class OptionsPage {
  private api = inject(Api);
  a = signal<OptionAnalysis | null>(null);
  fwd = signal<OptForward | null>(null);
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
      this.api.optionsForward().then((f) => this.fwd.set(f)).catch(() => this.fwd.set(null));
      this.a.set(a);
      this.expiry = a.expiry.date;
      this.err.set('');
    } catch (e) {
      this.err.set(errText(e));
    } finally {
      this.busy.set(false);
    }
  }

  groupRows(f: OptForward) {
    return [{ name: 'All', s: f.summary.overall }, { name: 'Suggested strike only', s: f.summary.picked },
      ...Object.entries(f.summary.groups).map(([name, s]) => ({ name, s }))].filter((g) => g.s.n);
  }
  kindName(k?: string | null) { return ({ sweep: 'range sweep', breakout: 'breakout retest', market: 'market entry' } as Record<string, string>)[k ?? ''] ?? k ?? ''; }
  when(t: number) { return new Date(t).toLocaleString(undefined, { day: '2-digit', month: 'short', hour: '2-digit', minute: '2-digit' }); }
  dOi(q: { oi: number | null; prevOi: number | null }) { return q.oi != null && q.prevOi != null ? q.oi - q.prevOi : null; }
  big(x: number | null | undefined) {
    if (x == null) return '–';
    const a = Math.abs(x);
    return a >= 1e7 ? (x / 1e7).toFixed(2) + 'Cr' : a >= 1e5 ? (x / 1e5).toFixed(1) + 'L' : a >= 1e3 ? (x / 1e3).toFixed(1) + 'k' : x.toFixed(0);
  }
}
