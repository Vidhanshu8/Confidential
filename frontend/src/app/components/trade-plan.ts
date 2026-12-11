import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { fmtBig, fmtNum, verdictClass } from '../format';
import { Plan } from '../models';

@Component({
  selector: 'app-trade-plan',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @let p = plan();
    <div class="hero card" [class]="'hero card ' + verdictClass(p.verdict, p.direction)">
      <div class="top">
        <div>
          <span class="muted">Trade plan · multi-timeframe SMC/ICT</span>
          @let live = p.verdict === 'TAKE' || p.verdict === 'CONSIDER';
          <div class="verdict">
            @if (live) {
              {{ p.direction === 'LONG' ? '▲' : '▼' }} {{ p.verdict }} · {{ p.direction }}
            } @else {
              ■ {{ p.verdict }}
            }
          </div>
          @if (!live && p.direction) {
            <div class="muted">Higher-timeframe bias: {{ p.direction === 'LONG' ? '▲ bullish' : '▼ bearish' }}</div>
          }
          <div class="headline">{{ p.headline }}</div>
          @if (p.roles?.length) {
            <div class="ladder">
              @for (r of p.roles!; track r.role) {
                <div [class]="'rung ' + r.status" [title]="r.detail">
                  <span class="tf">{{ r.label }} · {{ r.name }}</span>
                  <span class="st">{{ r.status === 'ok' ? '✓' : r.status === 'wait' ? '…' : r.status === 'fail' ? '✗' : '○' }}</span>
                  <span class="dt">{{ r.detail }}</span>
                </div>
              }
            </div>
          }
        </div>
        <div class="score" [title]="'Share of available confluence that passed. It is not a win probability; see the Journal for measured hit-rates.'">
          <svg viewBox="0 0 36 36"><circle cx="18" cy="18" r="15.9" class="trk" /><circle cx="18" cy="18" r="15.9" class="val" [attr.stroke-dasharray]="p.score + ' 100'" /></svg>
          <b>{{ p.score }}</b><span>confluence</span>
        </div>
      </div>
      @if (p.direction && p.entry !== null) {
        @if (p.verdict === 'NO TRADE') {
          <div class="muted small lv-note">Reference levels only, in case a valid setup forms. Not a trade signal.</div>
        }
        <div class="levels" [class.ghost]="p.verdict === 'NO TRADE'">
          <div><span class="muted">Entry (market)</span><b>{{ fmtNum(p.entry) }}</b></div>
          <div><span class="muted">Limit entry (POI)</span><b>{{ fmtNum(p.limitEntry) }}</b></div>
          <div><span class="muted">Stop-loss</span><b class="neg">{{ fmtNum(p.stop) }}</b></div>
          <div><span class="muted">TP1 · {{ p.rr1?.toFixed(1) }}R</span><b class="pos">{{ fmtNum(p.tp1) }}</b></div>
          <div><span class="muted">TP2 · {{ p.rr2?.toFixed(1) }}R</span><b class="pos">{{ fmtNum(p.tp2) }}</b></div>
        </div>
      }
      @if (p.costs || p.evidence || p.headwinds?.length) {
        <div class="judge small">
          @if (p.costs && p.rr) {
            <span title="Round-trip fees and slippage, expressed in R. Reward/risk is judged after this.">
              Costs <b>{{ p.costs.costR.toFixed(2) }}R</b> · net R:R <b>{{ p.costs.netRR?.toFixed(2) }}</b></span>
          }
          @if (p.evidence; as ev) {
            @if (ev.avgR !== null) {
              <span [title]="'Source: ' + ev.source + (ev.net ? ' (after costs)' : '')">
                Track record, score {{ ev.band }}: <b [class.pos]="ev.avgR > 0" [class.neg]="ev.avgR < 0">{{ ev.avgR >= 0 ? '+' : '' }}{{ ev.avgR.toFixed(2) }}R</b>
                avg · {{ ev.winRatePct?.toFixed(0) }}% wins · {{ ev.trades }} setups</span>
            } @else {
              <span class="muted" title="Verdicts are checked against graded history once there is enough of it.">
                Track record, score {{ ev.band }}: {{ ev.trades }} of {{ ev.needed }} graded setups needed</span>
            }
          }
          @if (p.rawVerdict && p.rawVerdict !== p.verdict) {
            <span class="warn-t">Engine said {{ p.rawVerdict }}</span>
          }
          @if (p.headwinds?.length) {
            <span [class.warn-t]="p.headwinds!.length >= 2">Headwinds: {{ p.headwinds!.join(' · ') }}</span>
          }
        </div>
      }
      @if (p.lock; as lk) {
        <div class="judge small">
          @switch (lk.status) {
            @case ('confirming') { <span class="warn-t">Forming {{ lk.have }}/{{ lk.need }}: shown as actionable only after it survives {{ lk.need }} candle closes.</span> }
            @case ('new') { <span class="pos">New setup, confirmed on candle close. Levels are now locked.</span> }
            @case ('active') { <span class="pos">Locked setup · {{ lk.candles }} of {{ lk.maxAge }} candles · now {{ (lk.progressR ?? 0) >= 0 ? '+' : '' }}{{ (lk.progressR ?? 0).toFixed(2) }}R.
              Ends on stop, target, an opposite CHoCH, an opposite TAKE, or staleness — not on one candle's read.</span>
              @if (lk.tp1Hit) { <span class="pos"><b>TP1 taken: half off, stop at breakeven {{ p.entry }}.</b></span> }
              @if (p.fresh; as f) { <span class="muted">Latest candle alone: {{ f.verdict }}{{ f.direction ? ' ' + f.direction : '' }} ({{ f.score }})</span> } }
            @case ('exit') { <span class="exit-now">EXIT {{ lk.direction }} NOW: {{ lk.reason }}</span> }
            @case ('stopped-valid') { <span class="warn-t"><b>Stopped, but still valid.</b> {{ lk.reason }}</span> }
            @case ('hunted') { <span class="warn-t">{{ lk.reason }}</span> }
            @default { <span class="muted">Last setup ended ({{ lk.status }}): {{ lk.reason }}</span> }
          }
          @if (p.planSec) { <span class="muted">Plan on {{ p.planSec >= 3600 ? p.planSec / 3600 + 'h' : p.planSec / 60 + 'm' }} closed candles</span> }
        </div>
      }
      @if (p.direction && p.exitRules; as xr) {
        <div class="judge small">
          <span title="Exits run on the entry timeframe, so a fast reversal gets you out before the full stop.">1m exits:
            @if (xr.invalidation !== null) { close {{ p.direction === 'LONG' ? 'below' : 'above' }} <b>{{ fmtNum(xr.invalidation) }}</b> · }
            crash candle ≥ <b>{{ fmtNum(2.5 * xr.atrEntry) }}</b> against you · opposite 5m CHoCH</span>
        </div>
      }
      @if (p.adaptive; as ad) {
        <div class="judge small"><span [title]="ad.reason ?? ''">Adaptive: using <b>{{ ad.variant.replace('|', ' ATR · ') }}</b>
          (your settings: {{ ad.configured.replace('|', ' ATR · ') }}), learned from live results</span></div>
      }
      @if (p.direction && (p.stopPlan || p.guards || p.spread)) {
        <div class="judge small">
          @if (p.stopPlan; as sp) {
            <span title="The stop sits beyond the structure that invalidates the idea, plus a buffer, and is pushed past nearby pools of resting stops so it isn't where the next hunt is aimed.">
              Stop: structure {{ fmtNum(sp.structure) }} + buffer {{ fmtNum(sp.buffer) }}@if (sp.avoided.length) {, moved past <b>{{ sp.avoided.join(', ') }}</b>}</span>
          }
          @if (p.spread; as s) {
            @if (s.ratio !== null) {
              <span [class.warn-t]="s.ratio >= 1.5" [title]="'Live spread from ' + s.source">Spread {{ s.ratio.toFixed(1) }}× normal</span>
            } @else if (s.currentPct !== null) {
              <span class="muted" [title]="'Learning the normal spread: ' + s.samples + ' of 20 samples'">Spread {{ s.currentPct.toFixed(3) }}% (learning normal)</span>
            }
          }
          @if (p.guards; as g) {
            @if (g.liquidity.turnover !== null) {
              <span [class.warn-t]="g.liquidity.thin" title="Median daily traded value (close × volume) over the last week of data">
                Traded/day {{ fmtBig(g.liquidity.turnover) }}</span>
            }
            @if (g.gaps; as gp) {
              <span title="1 in 10 session opens jumped at least this far from the previous close">Gap risk (p90) {{ gp.p90Pct.toFixed(2) }}%</span>
            }
            @if (g.circuit; as cb) {
              <span [class.warn-t]="cb.near">{{ cb.movePct >= 0 ? '+' : '' }}{{ cb.movePct.toFixed(1) }}% today · {{ cb.toBandPct.toFixed(1) }}% to the {{ cb.band }}% band</span>
            }
            @if (g.spike; as sk) {
              <span [class.warn-t]="!sk.news">Volume spike {{ sk.barsAgo }} bar(s) ago{{ sk.news ? ' (news)' : '' }}</span>
            }
          }
        </div>
      }
      @for (b of p.blockers; track b) {
        <div class="flag red">■ {{ b }}</div>
      }
      @for (w of p.warnings; track w) {
        <div class="flag amber">▲ {{ w }}</div>
      }
    </div>

    <div class="grid">
      <div class="card">
        <h2>Confluence checklist</h2>
        @if (p.checks.length) {
          <ul class="checks">
            @for (c of p.checks; track c.key) {
              <li [class]="c.ok === null ? 'na' : c.ok ? 'ok' : 'no'">
                <span class="ic">{{ c.ok === null ? '–' : c.ok ? '✓' : '✗' }}</span>
                <div><div>{{ c.label }} <span class="w">{{ c.weight }}</span></div><div class="muted small">{{ c.detail }}</div></div>
              </li>
            }
          </ul>
          <p class="muted small">✓ passed · ✗ failed · – no data (excluded from the score). Numbers are weights.</p>
        } @else {
          <p class="muted">No checklist yet.</p>
        }
      </div>
      <div class="card">
        <h2>Timeframes</h2>
        <table class="tbl">
          <thead><tr><th>TF</th><th>Bias</th><th>Structure</th><th>EMA</th><th>Last break</th><th>RSI</th><th>Rel. vol</th><th>Zone</th></tr></thead>
          <tbody>
            @for (m of p.mtf; track m.tf) {
              <tr [class.dim]="!m.enough">
                <td><b>{{ m.label }}</b></td>
                @if (m.enough) {
                  <td [class]="m.bias === 'bull' ? 'pos' : m.bias === 'bear' ? 'neg' : 'neu'">
                    {{ m.bias === 'bull' ? '▲ bull' : m.bias === 'bear' ? '▼ bear' : '■ neutral' }}{{ m.strength === 'weak' ? ' (weak)' : '' }}
                  </td>
                  <td>{{ m.structure ?? '–' }}</td>
                  <td>{{ m.emaTrend ?? '–' }}</td>
                  <td>{{ m.lastEvent ?? '–' }}</td>
                  <td>{{ m.rsi != null ? m.rsi.toFixed(0) : '–' }}</td>
                  <td>{{ m.relVol != null ? m.relVol.toFixed(2) + '×' : '–' }}</td>
                  <td>{{ m.zone ?? '–' }}</td>
                } @else {
                  <td colspan="7" class="muted">{{ m.candles }}/30 candles. Import history to enable.</td>
                }
              </tr>
            }
          </tbody>
        </table>
        <div class="ctx">
          <span>Session: <b>{{ p.killZone ?? 'outside kill zones' }}</b></span>
          @if (p.regime; as r) {
            <span>Regime: <b>{{ r.state }}</b> (efficiency {{ r.er?.toFixed(2) }}) · volatility <b>{{ r.vol }}</b></span>
          }
          @if (p.smc.range; as rg) {
            <span>Dealing range {{ fmtNum(rg.low) }} – {{ fmtNum(rg.high) }}, price at {{ (rg.pos * 100).toFixed(0) }}% ({{ rg.zone }})</span>
          }
        </div>
      </div>
    </div>

    @if (p.management.length && (p.verdict === 'TAKE' || p.verdict === 'CONSIDER')) {
      <div class="card">
        <h2>Trade management plan</h2>
        <ol class="mgmt">
          @for (m of p.management; track $index) {
            <li>{{ m }}</li>
          }
        </ol>
      </div>
    }
  `,
  styles: `
    .ladder { display: grid; gap: 3px; margin-top: 8px; max-width: 640px; }
    .rung { display: grid; grid-template-columns: 150px 18px 1fr; gap: 6px; font-size: 12px; align-items: baseline; }
    .rung .tf { color: var(--muted, #8b95a7); }
    .rung.ok .st { color: #22c55e; } .rung.wait .st { color: #f59e0b; } .rung.fail .st { color: #ef4444; }
    .rung.pending { opacity: .55; }
    .rung .dt { overflow-wrap: anywhere; }
    .exit-now { color: #fff; background: #dc2626; padding: 2px 8px; border-radius: 4px; font-weight: 700; }
    .hero { border-left-width: 5px; }
    .hero.act-buy { border-left-color: var(--good); } .hero.act-sell { border-left-color: var(--critical); }
    .hero.act-consider { border-left-color: var(--warning); } .hero.act-hold { border-left-color: var(--border-strong); }
    .top { display: flex; justify-content: space-between; gap: 16px; }
    .verdict { font-size: 28px; font-weight: 800; margin: 2px 0; }
    .act-buy .verdict { color: var(--good-text); } .act-sell .verdict { color: var(--critical-text); } .act-consider .verdict { color: var(--warning); }
    .headline { color: var(--text-secondary); }
    .judge { display: flex; flex-wrap: wrap; gap: 6px 18px; margin: 10px 0 4px; color: var(--text-secondary); }
    .score { position: relative; width: 92px; height: 92px; flex: none; text-align: center; }
    .score svg { position: absolute; inset: 0; transform: rotate(-90deg); }
    .score circle { fill: none; stroke-width: 3; } .trk { stroke: var(--border); } .val { stroke: var(--accent); stroke-linecap: round; }
    .score b { display: block; font-size: 24px; padding-top: 22px; }
    .score span { font-size: 10px; color: var(--text-secondary); }
    .levels { display: grid; grid-template-columns: repeat(5, 1fr); gap: 10px; margin-top: 14px; }
    @media (max-width: 900px) { .levels { grid-template-columns: repeat(2, 1fr); } }
    .levels.ghost { opacity: .55; }
    .lv-note { margin-top: 12px; }
    .levels div { background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column; }
    .levels b { font-size: 17px; font-variant-numeric: tabular-nums; }
    .flag { margin-top: 8px; padding: 6px 10px; border-radius: 6px; font-size: 13px; }
    .flag.red { background: rgba(220, 60, 61, .12); color: var(--critical-text); }
    .flag.amber { background: rgba(251, 179, 21, .10); color: var(--warning); }
    .grid { display: grid; grid-template-columns: 1fr 1.3fr; gap: 12px; }
    @media (max-width: 1000px) { .grid { grid-template-columns: 1fr; } }
    .checks { list-style: none; margin: 0; padding: 0; }
    .checks li { display: flex; gap: 10px; padding: 6px 0; border-bottom: 1px solid var(--border); }
    .ic { width: 18px; flex: none; font-weight: 700; text-align: center; }
    .ok .ic { color: var(--good-text); } .no .ic { color: var(--critical-text); } .na { opacity: .6; }
    .w { font-size: 10px; color: var(--text-tertiary); border: 1px solid var(--border-strong); border-radius: 4px; padding: 0 4px; margin-left: 4px; }
    .small { font-size: 12px; }
    .dim td { color: var(--text-tertiary); }
    .ctx { display: flex; flex-direction: column; gap: 3px; margin-top: 10px; font-size: 13px; color: var(--text-secondary); }
    .ctx b { color: var(--text-primary); }
    .mgmt { margin: 0; padding-left: 20px; line-height: 1.8; }
  `,
})
export class TradePlanCard {
  plan = input.required<Plan>();
  protected readonly fmtNum = fmtNum;
  protected readonly verdictClass = verdictClass;
  protected readonly fmtBig = fmtBig;
}
