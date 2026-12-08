import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, input, signal } from '@angular/core';
import { Api } from '../api';
import { fmtBig, fmtNum, timeAgo } from '../format';
import { OrderFlow, Wall } from '../models';
import { Spark } from './spark';

/** Exchange order flow for crypto: L2 depth near price, CVD, funding and open interest (Binance / Bybit). */
@Component({
  selector: 'app-flow-card',
  imports: [Spark],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (f(); as f) {
      @if (f.available === false) {
        @if (showUnavailable()) { <div class="card"><h2>Exchange order flow</h2><p class="muted">{{ f.reason }}</p></div> }
      } @else {
        <div class="card">
          <div class="head">
            <h2>Exchange order flow · {{ f.symbol }}</h2>
            <span class="muted small">{{ f.source }}{{ f.t ? ' · ' + timeAgo(f.t) : '' }}</span>
          </div>
          @if (f.error) { <p class="neg">{{ f.error }}</p> }
          <div class="grid">
            @if (f.book; as b) {
              <div class="cell">
                <div class="lbl">Depth within ±{{ b.bandPct }}% of price</div>
                <div class="imb">
                  <span class="neg small">Asks {{ fmtNum(b.askQty) }}</span>
                  <div class="track" role="img" [attr.aria-label]="'Book imbalance ' + (b.imbalance * 100).toFixed(0) + '%'">
                    <i class="mid"></i>
                    <i class="fill" [class.pos]="b.imbalance >= 0" [style.left.%]="b.imbalance >= 0 ? 50 : 50 + b.imbalance * 50" [style.width.%]="abs(b.imbalance) * 50"></i>
                  </div>
                  <span class="pos small">Bids {{ fmtNum(b.bidQty) }}</span>
                </div>
                <div class="val">{{ b.imbalance >= 0 ? '+' : '' }}{{ (b.imbalance * 100).toFixed(0) }}% <span class="muted small">{{ b.depthLevels }} levels</span></div>
                <div class="small walls">
                  @for (w of b.bidWalls; track w.price) { <div class="pos" [class.unproven]="w.persistent === false">▲ bid wall {{ fmtNum(w.price) }} · {{ fmtNum(w.qty) }} ({{ w.x.toFixed(0) }}× avg){{ wallAge(w) }}</div> }
                  @for (w of b.askWalls; track w.price) { <div class="neg" [class.unproven]="w.persistent === false">▼ ask wall {{ fmtNum(w.price) }} · {{ fmtNum(w.qty) }} ({{ w.x.toFixed(0) }}× avg){{ wallAge(w) }}</div> }
                  @if (b.imbalanceReal !== null && b.imbalanceReal !== undefined) {
                    <div class="muted" title="Imbalance counting only walls that have rested 30 s or more">Proven walls only: {{ b.imbalanceReal >= 0 ? '+' : '' }}{{ (b.imbalanceReal * 100).toFixed(0) }}%</div>
                  }
                  @if (b.spoof; as sp) {
                    @if (sp.pulledBid + sp.pulledAsk > 0) {
                      <div class="warn-t" title="Large orders near price that disappeared before price reached them">
                        Pulled in {{ sp.windowS / 60 }} min: {{ sp.pulledBid }} bid, {{ sp.pulledAsk }} ask (possible spoofing)</div>
                    } @else if (sp.historyS < 30) {
                      <div class="muted">Wall tracking warming up ({{ sp.historyS.toFixed(0) }} s of history)</div>
                    }
                  }
                </div>
              </div>
            }
            @if (f.cvd; as c) {
              <div class="cell">
                <div class="lbl">Cumulative volume delta ({{ c.barSec / 60 }}-min bars)</div>
                @if (cvdSeries().length > 2) {
                  <app-spark [values]="cvdSeries()" [width]="200" [height]="44" [color]="c.slope >= 0 ? 'var(--good-text)' : 'var(--critical-text)'" label="CVD" />
                }
                <div class="val" [class.pos]="c.slope > 0" [class.neg]="c.slope < 0">
                  {{ c.slope > 0 ? 'Buyers' : 'Sellers' }} in control
                  <span class="muted small">last {{ c.bars }} bars{{ c.netPct !== null ? ', ' + c.netPct.toFixed(0) + '% net' : '' }}</span>
                </div>
                @if (c.divergence) {
                  <div class="warn-t small">⚠ {{ c.divergence }} divergence: price and CVD disagree (absorption)</div>
                }
              </div>
            }
            @if (f.funding; as fu) {
              <div class="cell">
                <div class="lbl">Perpetual funding (per 8h)</div>
                <div class="val" [class.warn-t]="abs(fu.rate) >= 0.0005">{{ fu.rate >= 0 ? '+' : '' }}{{ (fu.rate * 100).toFixed(4) }}%</div>
                <div class="muted small">{{ fu.rate > 0.0003 ? 'Longs pay shorts: long side crowded' : fu.rate < -0.0003 ? 'Shorts pay longs: short side crowded' : 'Neutral positioning' }}</div>
              </div>
            }
            @if (f.openInterest; as oi) {
              <div class="cell">
                <div class="lbl">Open interest (last {{ oi.windowMin }} min)</div>
                <div class="val">{{ oi.changePct !== null ? (oi.changePct >= 0 ? '+' : '') + oi.changePct.toFixed(2) + '%' : '–' }}</div>
                <div class="muted small">{{ oi.valueUsd ? '$' + fmtBig(oi.valueUsd) : fmtNum(oi.value) + ' contracts' }} · {{ oiRead(oi.changePct) }}</div>
              </div>
            }
          </div>
          @if (f.futuresError) { <p class="muted small">Futures data unavailable: {{ f.futuresError }}</p> }
          <p class="muted small">Public exchange data, refreshed every 15 s. It feeds the plan's order-flow check (book imbalance or CVD) and its warnings.</p>
        </div>
      }
    }
  `,
  styles: `
    .head { display: flex; justify-content: space-between; align-items: baseline; gap: 10px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 14px; }
    .cell { background: var(--surface-2); border: 1px solid var(--border); border-radius: 8px; padding: 10px 12px; }
    .lbl { color: var(--text-secondary); font-size: 12px; margin-bottom: 6px; }
    .val { font-size: 18px; font-weight: 650; margin: 4px 0; font-variant-numeric: tabular-nums; }
    .small { font-size: 12px; }
    .imb { display: flex; align-items: center; gap: 6px; }
    .track { position: relative; flex: 1; height: 10px; background: var(--surface-3); border-radius: 4px; }
    .track .mid { position: absolute; left: 50%; top: -2px; bottom: -2px; width: 2px; background: var(--border-strong); }
    .track .fill { position: absolute; top: 0; bottom: 0; background: var(--critical-text); border-radius: 4px; }
    .track .fill.pos { background: var(--good-text); }
    .walls div { margin-top: 2px; }
    .walls .unproven { opacity: .6; font-style: italic; }
    .warn-t { color: var(--warning); }
  `,
})
export class FlowCard {
  private api = inject(Api);
  instrumentId = input.required<number>();
  showUnavailable = input(false);
  f = signal<OrderFlow | null>(null);
  cvdSeries = computed(() => (this.f()?.cvd?.series ?? []).map((x) => x.cvd));
  protected readonly fmtNum = fmtNum;
  protected readonly fmtBig = fmtBig;
  protected readonly timeAgo = timeAgo;
  protected abs = Math.abs;
  wallAge(w: Wall): string {
    if (w.ageS === undefined) return '';
    return w.persistent ? ` · resting ${w.ageS >= 120 ? Math.round(w.ageS / 60) + ' min' : Math.round(w.ageS) + ' s'}` : ' · new, unproven';
  }

  constructor() {
    queueMicrotask(() => this.load());
    const t = setInterval(() => !document.hidden && this.f()?.available !== false && this.load(), 15000);
    inject(DestroyRef).onDestroy(() => clearInterval(t));
  }

  async load() {
    try {
      this.f.set(await this.api.orderflow(this.instrumentId()));
    } catch {
      /* keep last */
    }
  }

  oiRead(ch: number | null) {
    if (ch === null) return '';
    return ch > 2 ? 'new positions opening (conviction)' : ch < -2 ? 'positions closing (move may be exhausting)' : 'stable';
  }
}
