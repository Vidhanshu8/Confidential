import { ChangeDetectionStrategy, Component, computed, input } from '@angular/core';
import { fmtNum, timeAgo } from '../format';
import { OrderBookMetrics } from '../models';

/** Order flow snapshot: depth imbalance (diverging bar), depth ladder, and liquidity walls. */
@Component({
  selector: 'app-orderbook-card',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card">
      <h2>Order flow</h2>
      @if (book(); as b) {
        <div class="muted small">Snapshot {{ timeAgo(b.t) }} · {{ b.levels }} levels · {{ b.snapshots }} snapshots in last 5 min</div>
        <div class="imb">
          <span class="neg">▼ Asks {{ fmtNum(b.askQty) }}</span>
          <div class="track" role="img" [attr.aria-label]="'Imbalance ' + (b.imbalance * 100).toFixed(0) + '%'">
            <i class="mid"></i>
            <i class="fill" [class.pos]="b.imbalance >= 0" [style.left.%]="b.imbalance >= 0 ? 50 : 50 + b.imbalance * 50" [style.width.%]="Math.abs(b.imbalance) * 50"></i>
          </div>
          <span class="pos">Bids {{ fmtNum(b.bidQty) }} ▲</span>
        </div>
        <div class="center">
          Imbalance <b>{{ (b.imbalance * 100).toFixed(0) }}%</b>
          @if (b.avgImbalance !== null) {
            · 5-min avg <b>{{ (b.avgImbalance * 100).toFixed(0) }}%</b>
          }
          · spread {{ fmtNum(b.spread) }} ({{ b.spreadPct?.toFixed(3) }}%)
        </div>
        <p class="muted small">{{ read() }}</p>
        <div class="ladder">
          <table class="tbl">
            <thead><tr><th>Bid size</th><th>Bid</th><th>Ask</th><th>Ask size</th></tr></thead>
            <tbody>
              @for (row of rows(); track $index) {
                <tr>
                  <td class="qty"><i class="bar pos" [style.width.%]="row.bq / maxQ() * 100"></i><span>{{ row.bq ? fmtNum(row.bq) : '' }}</span></td>
                  <td class="pos">{{ row.bp ? fmtNum(row.bp) : '' }}</td>
                  <td class="neg">{{ row.ap ? fmtNum(row.ap) : '' }}</td>
                  <td class="qty"><i class="bar neg" [style.width.%]="row.aq / maxQ() * 100"></i><span>{{ row.aq ? fmtNum(row.aq) : '' }}</span></td>
                </tr>
              }
            </tbody>
          </table>
        </div>
        @if (b.bidWalls.length || b.askWalls.length) {
          <p class="small">
            @for (w of b.bidWalls; track w.price) {
              <span class="pos">▲ Bid wall {{ fmtNum(w.price) }} ({{ w.x.toFixed(1) }}× median) </span>
            }
            @for (w of b.askWalls; track w.price) {
              <span class="neg">▼ Ask wall {{ fmtNum(w.price) }} ({{ w.x.toFixed(1) }}× median) </span>
            }
          </p>
        }
      } @else {
        <p class="muted">
          No live order book. In the extension panel click <b>Add order book</b>, then click the bids list and the asks list on
          your platform. Snapshots older than 2 minutes are ignored.
        </p>
      }
    </div>
  `,
  styles: `
    .small { font-size: 12px; }
    .imb { display: flex; align-items: center; gap: 10px; margin: 12px 0 4px; font-size: 12px; white-space: nowrap; }
    .track { position: relative; flex: 1; height: 12px; background: var(--surface-1); border-radius: 6px; overflow: hidden; border: 1px solid var(--border); }
    .mid { position: absolute; left: 50%; top: 0; bottom: 0; width: 1px; background: var(--text-tertiary); }
    .fill { position: absolute; top: 0; bottom: 0; background: var(--polar-neg); }
    .fill.pos { background: var(--polar-pos); }
    .center { text-align: center; font-size: 13px; }
    .ladder { max-height: 280px; overflow: auto; }
    .qty { position: relative; min-width: 90px; }
    .qty span { position: relative; }
    .bar { position: absolute; top: 3px; bottom: 3px; opacity: .25; border-radius: 2px; }
    td:first-child .bar { right: 0; } td:last-child .bar { left: 0; }
    .bar.pos { background: var(--polar-pos); } .bar.neg { background: var(--polar-neg); }
  `,
})
export class OrderBookCard {
  book = input<OrderBookMetrics | null>(null);
  protected readonly fmtNum = fmtNum;
  protected readonly timeAgo = timeAgo;
  protected readonly Math = Math;

  rows = computed(() => {
    const b = this.book();
    if (!b) return [];
    const n = Math.max(b.bids.length, b.asks.length);
    return Array.from({ length: n }, (_, i) => ({
      bp: b.bids[i]?.[0] ?? 0, bq: b.bids[i]?.[1] ?? 0, ap: b.asks[i]?.[0] ?? 0, aq: b.asks[i]?.[1] ?? 0,
    }));
  });
  maxQ = computed(() => Math.max(1e-9, ...this.rows().flatMap((r) => [r.bq, r.aq])));

  read = computed(() => {
    const b = this.book();
    if (!b) return '';
    const i = b.avgImbalance ?? b.imbalance;
    if (i >= 0.25) return 'Resting bids clearly outweigh asks: buyers are supporting price. Supports longs; be careful shorting into it.';
    if (i <= -0.25) return 'Resting asks clearly outweigh bids: sellers are capping price. Supports shorts; be careful buying into it.';
    return 'Book is roughly balanced: no strong order-flow edge right now. Note that visible depth can be spoofed, so treat this as a tiebreaker.';
  });
}
