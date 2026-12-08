import { ChangeDetectionStrategy, Component, effect, inject, input, output, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { candleLabel, fmtTime } from '../format';
import { InstrumentSpec } from '../models';
import { errText } from './sizing-panel';

/** Contract details used for position sizing: lot size, point value, fees. */
@Component({
  selector: 'app-spec-editor',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card">
      <h2>Instrument details (for sizing)</h2>
      <div class="row">
        <label>Asset class
          <select [(ngModel)]="s.assetClass">
            @for (a of classes; track a) { <option [value]="a">{{ a }}</option> }
          </select>
        </label>
        <label title="Quantity must be a multiple of this (e.g. 75 for an F&O lot, 1 for shares, 0.001 for crypto)">Lot size / qty step <input type="number" step="any" min="0" [(ngModel)]="s.lotSize" /></label>
        <label title="Money per 1.0 price move per unit (1 for stocks/crypto; contract point value for futures)">Point value (multiplier) <input type="number" step="any" min="0" [(ngModel)]="s.multiplier" /></label>
        <label>Fee % per side (blank = account default) <input type="number" step="0.01" min="0" [(ngModel)]="s.feePct" /></label>
        <label title="How far beyond the invalidating structure the stop sits, in ATRs. Blank = account default (Manipulation guards). The Lab's stop study can recommend a value per instrument.">
          Stop buffer × ATR (blank = default) <input type="number" step="0.05" min="0" max="3" [(ngModel)]="s.stopBufferAtr" /></label>
        <label title="Economic-calendar currencies that move this instrument, e.g. USD or EUR,USD. Blank = detect from the symbol.">
          News currencies (blank = auto) <input [(ngModel)]="news" placeholder="auto, e.g. EUR,USD" />
        </label>
        @if (s.feed) {
          <label title="Pull new candles automatically and show the forming candle live">
            Live feed ({{ s.feed.source }}: {{ s.feed.symbol }}) <span><input type="checkbox" class="cb" [(ngModel)]="s.autoUpdate" /> on</span>
          </label>
        }
        <button class="btn primary" (click)="save()">Save</button>
        @if (msg()) { <span class="muted">{{ msg() }}</span> }
      </div>
    </div>
  `,
  styles: `
    .row { display: flex; flex-wrap: wrap; gap: 10px 18px; align-items: center; }
    label { display: flex; flex-direction: column; gap: 3px; font-size: 12px; color: var(--text-secondary); }
    input, select { width: 150px; }
    input.cb { width: auto; }
  `,
})
export class SpecEditor {
  private api = inject(Api);
  instrumentId = input.required<number>();
  spec = input.required<InstrumentSpec>();
  msg = signal('');
  s: InstrumentSpec = { assetClass: 'other', lotSize: 1, multiplier: 1, minQty: null, feePct: null };
  news = '';
  protected readonly classes = ['stock', 'futures', 'options', 'forex', 'crypto', 'index', 'other'];
  private loaded = false;

  constructor() {
    effect(() => {
      const sp = this.spec();
      untracked(() => {
        if (!this.loaded) {
          this.s = { ...sp, autoUpdate: sp.autoUpdate ?? true };
          this.news = (sp.newsCurrencies ?? []).join(',');
          this.loaded = true;
        }
      });
    });
  }

  async save() {
    try {
      const cur = this.news.toUpperCase().split(/[^A-Z]+/).filter((c) => c.length === 3);
      const body = {
        ...this.s,
        feePct: (this.s.feePct as unknown) === '' || this.s.feePct === null ? null : Number(this.s.feePct),
        newsCurrencies: cur.length ? cur : null,
        stopBufferAtr: (this.s.stopBufferAtr as unknown) === '' || this.s.stopBufferAtr == null ? null : Number(this.s.stopBufferAtr),
      };
      await this.api.saveSpec(this.instrumentId(), body);
      this.msg.set('Saved ✓');
    } catch (e) {
      this.msg.set(errText(e));
    }
  }
}

/** Import OHLCV history (CSV) so higher timeframes and backtests have data immediately. */
@Component({
  selector: 'app-csv-import',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card">
      <h2>{{ instrumentId() ? 'Add history from CSV' : 'Import an instrument from CSV' }}</h2>
      <p class="muted small">
        Columns: time/date, open, high, low, close, optional volume. Epoch or ISO times; times without a zone are treated as UTC.
        Most charting platforms can export this (for example "Export chart data").
        @if (instrumentId()) { The CSV interval must match this instrument's candle size. }
      </p>
      <div class="row">
        @if (!instrumentId()) {
          <input placeholder="Name, e.g. NIFTY FUT 5m" [(ngModel)]="label" />
        }
        <input type="file" accept=".csv,.txt" (change)="pick($event)" />
        <button class="btn primary" (click)="upload()" [disabled]="!text || busy() || (!instrumentId() && !label)">{{ busy() ? 'Importing…' : 'Import' }}</button>
      </div>
      @if (msg()) { <p [class]="ok() ? 'pos' : 'neg'">{{ msg() }}</p> }
    </div>
  `,
  styles: `.row { display: flex; gap: 10px; flex-wrap: wrap; align-items: center; } .small { font-size: 12px; }`,
})
export class CsvImport {
  private api = inject(Api);
  instrumentId = input<number | null>(null);
  imported = output<number>();
  label = '';
  text = '';
  busy = signal(false);
  msg = signal('');
  ok = signal(true);

  async pick(e: Event) {
    const f = (e.target as HTMLInputElement).files?.[0];
    if (!f) return;
    this.text = await f.text();
    if (!this.label) this.label = f.name.replace(/\.[^.]+$/, '');
    this.msg.set(`${f.name}: ${(f.size / 1024).toFixed(0)} KB ready`);
    this.ok.set(true);
  }

  async upload() {
    this.busy.set(true);
    try {
      const r = await this.api.importCsv(this.label || 'import', this.text, this.instrumentId() ?? undefined);
      this.ok.set(true);
      this.msg.set(`Imported ${r.imported} candles (${candleLabel(r.candleSec)}) from ${fmtTime(r.from, true)} to ${fmtTime(r.to, true)}.`);
      this.imported.emit(r.instrumentId);
    } catch (e) {
      this.ok.set(false);
      this.msg.set(errText(e));
    } finally {
      this.busy.set(false);
    }
  }
}
