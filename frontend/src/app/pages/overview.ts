import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api';
import { Router } from '@angular/router';
import { HistoryLoader } from '../components/history-loader';
import { CsvImport } from '../components/spec-and-import';
import { actionClass, actionIcon, candleLabel, fmtNum, timeAgo, verdictClass } from '../format';
import { Instrument } from '../models';

type Kind = 'buy' | 'sell' | 'other';

function kindOf(i: Instrument): Kind {
  const live = i.plan_verdict === 'TAKE' || i.plan_verdict === 'CONSIDER';
  return live && i.plan_direction === 'LONG' ? 'buy' : live && i.plan_direction === 'SHORT' ? 'sell' : 'other';
}

@Component({
  selector: 'app-overview',
  imports: [RouterLink, CsvImport, HistoryLoader],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head">
      <h1>Watched instruments</h1>
      <span class="muted">Auto-refreshes every 5s</span>
    </div>

    @if (error()) {
      <div class="card warn">
        <b>Can't reach the backend.</b> Start it with
        <code>cd backend &amp;&amp; .venv\\Scripts\\uvicorn app.main:app --port 8000</code>
      </div>
    }

    <div class="tiles">
      <button type="button" class="tile" [class.on]="!kind()" (click)="kind.set(null)" title="Show all instruments">
        <span class="muted">Watching</span><b>{{ items().length }}</b></button>
      <button type="button" class="tile" [class.on]="kind() === 'buy'" (click)="pick('buy')" title="Show only long setups (click again for all)">
        <span class="muted">Long setups</span><b><span class="act-txt-buy">▲</span> {{ counts().buy }}</b></button>
      <button type="button" class="tile" [class.on]="kind() === 'sell'" (click)="pick('sell')" title="Show only short setups (click again for all)">
        <span class="muted">Short setups</span><b><span class="act-txt-sell">▼</span> {{ counts().sell }}</b></button>
      <button type="button" class="tile" [class.on]="kind() === 'other'" (click)="pick('other')" title="Show only no trade / waiting (click again for all)">
        <span class="muted">No trade / waiting</span><b>{{ counts().other }}</b></button>
    </div>

    @if (items().length) {
      <div class="search">
        <input type="search" placeholder="Search instruments by name…" [value]="query()" (input)="query.set($any($event.target).value)" />
        @if (query() || kind()) {
          <span class="muted small">{{ shown().length }} of {{ items().length }} shown</span>
          <button type="button" class="btn small" (click)="query.set(''); kind.set(null)">Clear</button>
        }
      </div>
    }

    @if (loaded() && !items().length && !error()) {
      <div class="card empty">
        <h2>No instruments yet</h2>
        <ol>
          <li>Load the <code>extension/</code> folder in Chrome (<code>chrome://extensions</code> → Developer mode → Load unpacked).</li>
          <li>Open any trading platform page that shows a live price.</li>
          <li>Click the extension icon → <b>Pick price element</b> → click the price.</li>
          <li>Candles appear here as they close. Or load history below (Yahoo, Binance, Upstox, Dhan or a CSV) to analyse immediately.</li>
        </ol>
      </div>
    }

    <div class="grid">
      @for (it of shown(); track it.id) {
        <a class="card inst" [routerLink]="['/instrument', it.id]">
          <div class="row">
            <div class="name" [title]="it.label">{{ it.label }}</div>
            <span class="pill" [class]="'pill ' + verdictClass(it.plan_verdict, it.plan_direction)">
              {{ it.plan_direction === 'LONG' ? '▲' : it.plan_direction === 'SHORT' ? '▼' : '■' }}
              {{ it.plan_verdict ?? '—' }}{{ it.plan_direction && (it.plan_verdict === 'TAKE' || it.plan_verdict === 'CONSIDER') ? ' ' + it.plan_direction : '' }}
            </span>
          </div>
          <div class="muted small">{{ it.host }} · {{ candleLabel(it.candle_sec) }} candles</div>
          <div class="price">{{ fmtNum(it.last_price) }}</div>
          <div class="muted small">
            confluence {{ it.plan_score ?? '–' }} · indicators
            <span [class]="'ind ' + actionClass(it.last_action)">{{ actionIcon(it.last_action) }} {{ it.last_action ?? '–' }}</span>
            · {{ it.candle_count }} candles · {{ timeAgo(it.updated_at) }}
          </div>
        </a>
      }
    </div>
    @if (items().length && !shown().length) {
      <div class="card muted">No instruments match{{ query() ? ' “' + query() + '”' : '' }}{{ kind() ? ' in ' + kindName[kind()!] : '' }}.</div>
    }

    <app-history-loader (loaded)="open($event)" />
    <app-csv-import (imported)="open($event)" />
  `,
  styles: `
    .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(160px, 1fr)); gap: 12px; margin-bottom: 16px; }
    .tile { background: var(--surface-2); border: 1px solid var(--border); border-radius: 10px; padding: 12px 14px; display: flex; flex-direction: column; gap: 4px; }
    .tile b { font-size: 24px; font-variant-numeric: tabular-nums; }
    button.tile { font: inherit; color: inherit; text-align: left; cursor: pointer; transition: border-color .15s; }
    button.tile:hover { border-color: var(--accent); }
    button.tile.on { border-color: var(--accent); box-shadow: inset 0 0 0 1px var(--accent); }
    .search { display: flex; gap: 10px; align-items: center; margin-bottom: 12px; }
    .search input { flex: 1; max-width: 420px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fill, minmax(280px, 1fr)); gap: 12px; }
    .inst { text-decoration: none; color: inherit; display: flex; flex-direction: column; gap: 4px; transition: border-color .15s; }
    .inst:hover { border-color: var(--accent); }
    .row { display: flex; justify-content: space-between; gap: 8px; align-items: center; }
    .name { font-weight: 600; white-space: nowrap; overflow: hidden; text-overflow: ellipsis; }
    .price { font-size: 26px; font-weight: 700; font-variant-numeric: tabular-nums; margin: 4px 0; }
    .small { font-size: 12px; }
    .empty ol { line-height: 1.9; color: var(--text-secondary); }
    .grid { margin-bottom: 16px; }
    .ind.act-buy { color: var(--good-text); } .ind.act-sell { color: var(--critical-text); }
  `,
})
export class Overview {
  private api = inject(Api);
  items = signal<Instrument[]>([]);
  loaded = signal(false);
  error = signal(false);

  query = signal('');
  kind = signal<Kind | null>(null);
  readonly kindName: Record<Kind, string> = { buy: 'long setups', sell: 'short setups', other: 'no trade / waiting' };

  counts = computed(() => {
    const c = { buy: 0, sell: 0, other: 0 };
    for (const i of this.items()) c[kindOf(i)]++;
    return c;
  });

  /** The cards shown: the selected tile's group (if any) whose name matches the search. */
  shown = computed(() => {
    const q = this.query().trim().toLowerCase();
    const k = this.kind();
    return this.items().filter((i) => (!k || kindOf(i) === k)
      && (!q || `${i.label} ${i.key} ${i.host ?? ''}`.toLowerCase().includes(q)));
  });

  /** Click a tile to show only its instruments; click it again to show all. */
  pick(k: Kind) {
    this.kind.set(this.kind() === k ? null : k);
  }

  protected readonly fmtNum = fmtNum;
  protected readonly timeAgo = timeAgo;
  protected readonly candleLabel = candleLabel;
  protected readonly actionClass = actionClass;
  protected readonly actionIcon = actionIcon;
  protected readonly verdictClass = verdictClass;
  private router = inject(Router);

  open(id: number) {
    this.router.navigate(['/instrument', id]);
  }

  constructor() {
    this.load();
    const id = setInterval(() => this.load(), 5000);
    inject(DestroyRef).onDestroy(() => clearInterval(id));
  }

  async load() {
    try {
      this.items.set(await this.api.instruments());
      this.error.set(false);
    } catch {
      this.error.set(true);
    } finally {
      this.loaded.set(true);
    }
  }
}
