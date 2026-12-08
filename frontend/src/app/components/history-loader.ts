import { ChangeDetectionStrategy, Component, computed, inject, output, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { candleLabel } from '../format';
import { HistorySource } from '../models';

/** Download historical candles from a free source (Yahoo, Binance, Upstox, Dhan) into a new instrument. */
@Component({
  selector: 'app-history-loader',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card">
      <h2>Load price history</h2>
      <p class="muted small">
        Start with months of candles instead of waiting for the extension to record them. Use the smallest timeframe you trade;
        higher timeframes are built from it. Reloading the same symbol and timeframe adds to the existing instrument.
      </p>
      <form class="row" (submit)="$event.preventDefault(); load()">
        <label>Source
          <select [ngModel]="sourceId()" (ngModelChange)="pick($event)" name="src">
            @for (s of sources(); track s.id) {
              <option [value]="s.id" [disabled]="!s.enabled">{{ s.name }}{{ s.enabled ? '' : ' (needs setup)' }}</option>
            }
          </select>
        </label>
        <label class="grow">Symbol
          <input [(ngModel)]="symbol" name="sym" [placeholder]="source()?.example ?? ''" required />
        </label>
        <label>Candle
          <select [(ngModel)]="sec" name="sec" (ngModelChange)="clampDays()">
            @for (iv of source()?.intervals ?? []; track iv) {
              <option [ngValue]="iv">{{ candleLabel(iv) }}</option>
            }
          </select>
        </label>
        <label>Days back
          <input type="number" min="1" [max]="maxDays()" [(ngModel)]="days" name="days" class="num" />
        </label>
        <label class="chk" title="Keep pulling new candles and show the forming candle live while you watch the chart">
          <span><input type="checkbox" [(ngModel)]="autoUpdate" name="auto" /> Keep it live</span>
        </label>
        <button class="btn primary" [disabled]="busy() || !symbol.trim()">{{ busy() ? 'Loading…' : 'Load' }}</button>
      </form>
      <p class="muted small">
        {{ source()?.name }}: up to {{ maxDays() }} days at {{ candleLabel(sec) }}.
        @if (source()?.note) { {{ source()?.note }} }
      </p>
      @for (s of sources(); track s.id) {
        @if (!s.enabled && s.note) { <p class="muted small">{{ s.name }}: {{ s.note }}</p> }
      }
      @if (msg()) { <p [class]="ok() ? 'pos' : 'neg'">{{ msg() }}</p> }
    </div>
  `,
  styles: `
    .small { font-size: 12px; }
    .row { display: flex; gap: 10px; align-items: flex-end; flex-wrap: wrap; margin: 8px 0; }
    label { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--text-secondary); }
    .grow { flex: 1; min-width: 200px; }
    .num { width: 100px; }
    .chk { padding-bottom: 7px; } .chk span { display: inline-flex; gap: 5px; align-items: center; color: var(--text-primary); font-size: 13px; }
  `,
})
export class HistoryLoader {
  private api = inject(Api);
  loaded = output<number>();

  sources = signal<HistorySource[]>([]);
  sourceId = signal<HistorySource['id']>('yahoo');
  source = computed(() => this.sources().find((s) => s.id === this.sourceId()));
  symbol = '';
  sec = 300;
  autoUpdate = true;
  days = 60;
  busy = signal(false);
  msg = signal('');
  ok = signal(false);
  protected readonly candleLabel = candleLabel;

  maxDays = () => this.source()?.maxDays[String(this.sec)] ?? 60;

  constructor() {
    this.api.historySources().then((s) => {
      this.sources.set(s);
      const first = s.find((x) => x.enabled);
      if (first) this.pick(first.id);
    }).catch(() => this.msg.set('Could not load sources (is the backend running the latest code?).'));
  }

  pick(id: HistorySource['id']) {
    this.sourceId.set(id);
    const s = this.source();
    if (s && !s.intervals.includes(this.sec)) this.sec = s.intervals.includes(300) ? 300 : s.intervals[0];
    this.clampDays();
  }

  clampDays() {
    this.days = Math.min(Math.max(1, this.days || 1), this.maxDays());
  }

  async load() {
    this.busy.set(true);
    this.msg.set('');
    try {
      const r = await this.api.fetchHistory({
        source: this.sourceId(), symbol: this.symbol.trim(), candleSec: this.sec, days: this.days, autoUpdate: this.autoUpdate,
      });
      this.ok.set(true);
      this.msg.set(`Loaded ${r.imported.toLocaleString()} candles of ${r.name ?? this.symbol}.${r.note ? ' ' + r.note : ''}`);
      this.loaded.emit(r.instrumentId);
    } catch (e: unknown) {
      this.ok.set(false);
      this.msg.set((e as { error?: { detail?: string } }).error?.detail ?? 'Download failed.');
    } finally {
      this.busy.set(false);
    }
  }
}
