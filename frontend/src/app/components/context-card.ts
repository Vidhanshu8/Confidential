import { ChangeDetectionStrategy, Component, DestroyRef, inject, input, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api';
import { fmtBig, fmtNum, timeAgo } from '../format';
import { InstrumentContext } from '../models';

/** Inter-market context for one instrument: dollar / volatility / yields / gold, and COT positioning. */
@Component({
  selector: 'app-context-card',
  imports: [RouterLink],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (c(); as c) {
      <div class="card" [class.warn]="c.warnings.length">
        <div class="head">
          <h2>Market context{{ c.riskRegime ? ' · ' + c.riskRegime : '' }}</h2>
          <a routerLink="/markets" class="muted small">All markets & COT ↗</a>
        </div>
        @for (w of c.warnings; track w) { <p class="warn-t">⚠ {{ w }}</p> }
        @if (c.markets.length) {
          <div class="tiles">
            @for (m of c.markets; track m.key) {
              <div class="tile" [title]="m.name + ' · ' + m.symbol">
                <div class="k">{{ m.key }} <span [class]="m.trend === 'up' ? 'pos' : m.trend === 'down' ? 'neg' : 'muted'">{{ m.trend === 'up' ? '▲' : m.trend === 'down' ? '▼' : '▬' }}</span></div>
                <div class="v">{{ fmtNum(m.last) }}</div>
                <div class="small"><span [class]="(m.change1dPct ?? 0) >= 0 ? 'pos' : 'neg'">{{ sign(m.change1dPct) }} 1d</span> · <span [class]="(m.change5dPct ?? 0) >= 0 ? 'pos' : 'neg'">{{ sign(m.change5dPct) }} 5d</span></div>
              </div>
            }
          </div>
        } @else {
          <p class="muted">Market data not loaded yet{{ c.error ? ': ' + c.error : '' }}.</p>
        }
        @if (c.cot.length) {
          <table class="tbl cot">
            <thead><tr><th>COT · large speculators</th><th class="num">Net</th><th class="num">Week Δ</th><th>3-year range (index)</th><th>Your long is</th></tr></thead>
            <tbody>
              @for (r of c.cot; track r.asset) {
                <tr>
                  <td>{{ r.market }} <span class="muted small">{{ r.date }}</span></td>
                  <td class="num" [class.pos]="r.net > 0" [class.neg]="r.net < 0">{{ fmtBig(r.net) }}</td>
                  <td class="num" [class.pos]="r.change > 0" [class.neg]="r.change < 0">{{ r.change > 0 ? '+' : '' }}{{ fmtBig(r.change) }}</td>
                  <td><div class="meter" role="img" [attr.aria-label]="'COT index ' + r.index.toFixed(0)"><i [style.left.%]="r.index"></i></div>
                    <span class="small">{{ r.index.toFixed(0) }}{{ r.index >= 90 ? ' · crowded long' : r.index <= 10 ? ' · crowded short' : '' }}</span></td>
                  <td class="small">{{ (r.sign ?? 1) > 0 ? 'long ' : 'short ' }}{{ r.asset }}</td>
                </tr>
              }
            </tbody>
          </table>
        }
        <p class="muted small">
          Daily closes from Yahoo{{ c.marketsT ? ', updated ' + timeAgo(c.marketsT) : '' }}. CFTC Commitments of Traders (weekly, Tuesday positions){{ c.cotT ? ', fetched ' + timeAgo(c.cotT) : '' }}.
          Index 0 = most short in 3 years, 100 = most long; the shaded ends mark crowded extremes.
        </p>
      </div>
    }
  `,
  styles: `
    .head { display: flex; justify-content: space-between; align-items: baseline; }
    .head a { text-decoration: none; }
    .warn-t { margin: 2px 0 8px; }
    .cot { margin-top: 12px; }
    .cot td:nth-child(4) { min-width: 140px; }
    .cot .meter { display: inline-block; width: 90px; vertical-align: middle; margin-right: 6px; }
  `,
})
export class ContextCard {
  private api = inject(Api);
  instrumentId = input.required<number>();
  c = signal<InstrumentContext | null>(null);
  protected readonly fmtNum = fmtNum;
  protected readonly fmtBig = fmtBig;
  protected readonly timeAgo = timeAgo;

  constructor() {
    queueMicrotask(() => this.load());
    const t = setInterval(() => !document.hidden && this.load(), 120000);
    inject(DestroyRef).onDestroy(() => clearInterval(t));
  }

  async load() {
    try {
      this.c.set(await this.api.instrumentContext(this.instrumentId()));
    } catch {
      /* optional card */
    }
  }

  sign(x: number | null) {
    return x === null ? '–' : (x >= 0 ? '+' : '') + x.toFixed(2) + '%';
  }
}
