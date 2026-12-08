import { ChangeDetectionStrategy, Component, DestroyRef, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { CalendarEvent, CalendarStatus, Impact } from '../models';

const IMPACTS: Impact[] = ['High', 'Medium', 'Low', 'Holiday'];

/** This week's economic calendar (Forex Factory feed), grouped by day in local time. */
@Component({
  selector: 'app-calendar-page',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head">
      <h1>Economic calendar</h1>
      <span class="muted">Times in your local time zone</span>
    </div>
    <p class="muted intro">
      Scheduled releases move markets more than any setup. Professionals stand aside from a few minutes before a high-impact release
      until the first reaction is over. The app does this for you: sizing is blocked inside the window set on Account &amp; Risk.
    </p>

    <div class="card filters">
      <div class="grp">
        <span class="muted">Impact</span>
        @for (i of impacts; track i) {
          <label><input type="checkbox" [checked]="impactOn().has(i)" (change)="toggleImpact(i)" /> <span [class]="'imp imp-' + i.toLowerCase()">{{ dots(i) }}</span> {{ i }}</label>
        }
      </div>
      <div class="grp">
        <span class="muted">Currencies</span>
        @for (c of allCurrencies(); track c) {
          <label><input type="checkbox" [checked]="!curOff().has(c)" (change)="toggleCur(c)" /> {{ c }}</label>
        }
      </div>
      <label class="muted"><input type="checkbox" [(ngModel)]="hidePast" /> Hide past events</label>
    </div>

    @if (error()) { <div class="card warn">{{ error() }}</div> }

    @for (g of groups(); track g.day) {
      <div class="card">
        <h2>{{ g.day }}</h2>
        <table class="tbl">
          <thead><tr><th class="w-time">Time</th><th class="w-cur">Cur.</th><th class="w-imp">Impact</th><th>Event</th><th class="w-num">Actual</th><th class="w-num">Forecast</th><th class="w-num">Previous</th></tr></thead>
          <tbody>
            @for (e of g.events; track e.t + e.title + e.currency) {
              <tr [class.past]="e.t < now()" [class.soon]="e.impact === 'High' && e.t >= now() && e.t - now() < 3600000">
                <td>{{ time(e.t) }}</td>
                <td><b>{{ e.currency }}</b></td>
                <td><span [class]="'imp imp-' + e.impact.toLowerCase()">{{ dots(e.impact) }}</span> {{ e.impact }}</td>
                <td>{{ e.title }} @if (e.manual) { <span class="tag">manual</span> }</td>
                <td>{{ e.actual ?? '–' }}</td>
                <td>{{ e.forecast ?? '–' }}</td>
                <td>{{ e.previous ?? '–' }}</td>
              </tr>
            }
          </tbody>
        </table>
      </div>
    } @empty {
      @if (loaded()) { <p class="muted">No events match the filters.</p> }
    }

    <div class="card">
      <h2>Your own events</h2>
      <p class="muted small">
        Forex Factory doesn't list India (RBI policy, India CPI, Union Budget) or company events. Add them here: they get the same
        stand-aside window and appear in each instrument's news card. Indian instruments watch INR and USD by default.
        Enter the actual value after the release to measure how surprises move your instruments.
      </p>
      <div class="row add">
        <input type="datetime-local" [(ngModel)]="nf.when" aria-label="Date and time (local)" />
        <input [(ngModel)]="nf.currency" maxlength="3" placeholder="INR" class="w60" aria-label="Currency" />
        <input [(ngModel)]="nf.title" placeholder="RBI policy rate decision" class="grow" aria-label="Event" />
        <select [(ngModel)]="nf.impact" aria-label="Impact">@for (i of impacts; track i) { <option [value]="i">{{ i }}</option> }</select>
        <input [(ngModel)]="nf.forecast" placeholder="Forecast" class="w90" aria-label="Forecast" />
        <input [(ngModel)]="nf.previous" placeholder="Previous" class="w90" aria-label="Previous" />
        <input [(ngModel)]="nf.actual" placeholder="Actual" class="w90" aria-label="Actual" />
        <button class="btn primary" (click)="addEvent()">Add</button>
      </div>
      @if (addMsg()) { <p class="small" [class.neg]="addErr()">{{ addMsg() }}</p> }
      @if (manual().length) {
        <table class="tbl">
          <thead><tr><th>When</th><th>Cur.</th><th>Event</th><th>Impact</th><th>Forecast</th><th>Actual</th><th></th></tr></thead>
          <tbody>
            @for (e of manual(); track e.id) {
              <tr><td>{{ fullTime(e.t) }}</td><td>{{ e.currency }}</td><td>{{ e.title }}</td><td>{{ e.impact }}</td><td>{{ e.forecast ?? '–' }}</td><td>{{ e.actual ?? '–' }}</td>
                <td><button class="btn danger sm" (click)="removeEvent(e.id!)">Delete</button></td></tr>
            }
          </tbody>
        </table>
      }
    </div>

    @if (status(); as s) {
      <p class="muted small">
        Source: {{ s.source }} ({{ s.count }} events this week){{ s.fetched ? ', updated ' + ago(s.fetched) : '' }}. The feed is refreshed at most
        once an hour because Forex Factory blocks frequent polling. It covers {{ s.currencies.join(', ') }}. Indian and other markets
        are mapped to USD releases by default; change an instrument's currencies in its Setup tab.
        @if (s.error) { <span class="neg">Last refresh failed: {{ s.error }}</span> }
      </p>
    }
  `,
  styles: `
    .intro { max-width: 820px; margin-top: -6px; }
    .filters { display: flex; gap: 22px; flex-wrap: wrap; align-items: center; }
    .grp { display: flex; gap: 10px; align-items: center; flex-wrap: wrap; }
    .grp label { display: inline-flex; gap: 4px; align-items: center; }
    .imp { font-size: 11px; letter-spacing: -1px; }
    .imp-high { color: var(--critical-text); }
    .imp-medium { color: var(--warning); }
    .imp-low, .imp-holiday { color: var(--text-tertiary); }
    tr.past td { color: var(--text-tertiary); }
    tr.soon td { background: rgba(220, 60, 61, .08); }
    .w-time { width: 90px; } .w-cur { width: 60px; } .w-imp { width: 110px; } .w-num { width: 90px; }
    .small { font-size: 12px; }
    .tag { font-size: 10px; border: 1px solid var(--border-strong); border-radius: 4px; padding: 0 4px; color: var(--text-secondary); margin-left: 4px; }
    .add { margin: 8px 0; }
    .w60 { width: 60px; } .w90 { width: 90px; } .grow { flex: 1; min-width: 200px; }
    .btn.sm { padding: 2px 8px; font-size: 12px; }
  `,
})
export class CalendarPage {
  private api = inject(Api);
  protected readonly impacts = IMPACTS;
  events = signal<CalendarEvent[]>([]);
  status = signal<CalendarStatus | null>(null);
  error = signal('');
  loaded = signal(false);
  impactOn = signal(new Set<Impact>(['High', 'Medium']));
  curOff = signal(new Set<string>());
  now = signal(Date.now());
  private hidePastSig = signal(false);
  get hidePast() { return this.hidePastSig(); }
  set hidePast(v: boolean) { this.hidePastSig.set(v); }

  manual = signal<CalendarEvent[]>([]);
  addMsg = signal('');
  addErr = signal(false);
  nf = { when: '', currency: 'INR', title: '', impact: 'High' as Impact, forecast: '', previous: '', actual: '' };
  allCurrencies = computed(() => {
    const s = this.status();
    const extra = (s as (CalendarStatus & { manualCurrencies?: string[] }) | null)?.manualCurrencies ?? [];
    const fromEvents = this.events().map((e) => e.currency);
    return [...new Set([...(s?.currencies ?? []), ...extra, ...fromEvents])];
  });

  groups = computed(() => {
    const on = this.impactOn(), off = this.curOff(), now = this.now(), hide = this.hidePastSig();
    const out: { day: string; events: CalendarEvent[] }[] = [];
    for (const e of this.events()) {
      if (!on.has(e.impact) || off.has(e.currency) || (hide && e.t < now - 30 * 60000)) continue;
      const day = new Date(e.t).toLocaleDateString(undefined, { weekday: 'long', day: 'numeric', month: 'short' });
      const g = out.at(-1);
      if (g && g.day === day) g.events.push(e);
      else out.push({ day, events: [e] });
    }
    return out;
  });

  constructor() {
    this.load();
    const id = setInterval(() => { this.now.set(Date.now()); this.load(); }, 5 * 60000);
    inject(DestroyRef).onDestroy(() => clearInterval(id));
  }

  async loadManual() {
    try {
      this.manual.set((await this.api.calendarEvents('manual', 3650)).slice().reverse());
    } catch { /* optional */ }
  }

  async addEvent() {
    const t = new Date(this.nf.when).getTime();
    if (!this.nf.when || isNaN(t) || !this.nf.title.trim() || this.nf.currency.trim().length !== 3) {
      this.addErr.set(true);
      this.addMsg.set('Date/time, a 3-letter currency and a title are required.');
      return;
    }
    try {
      await this.api.addCalendarEvent({ t, currency: this.nf.currency.trim().toUpperCase(), title: this.nf.title.trim(), impact: this.nf.impact,
        forecast: this.nf.forecast || null, previous: this.nf.previous || null, actual: this.nf.actual || null });
      this.addErr.set(false);
      this.addMsg.set('Added.');
      this.nf = { ...this.nf, title: '', forecast: '', previous: '', actual: '' };
      this.load();
    } catch {
      this.addErr.set(true);
      this.addMsg.set('Could not add the event.');
    }
  }

  async removeEvent(id: number) {
    await this.api.deleteCalendarEvent(id);
    this.load();
  }

  protected fullTime(t: number) {
    return new Date(t).toLocaleString(undefined, { day: 'numeric', month: 'short', year: 'numeric', hour: '2-digit', minute: '2-digit' });
  }

  async load() {
    this.loadManual();
    try {
      const r = await this.api.calendar();
      this.events.set(r.events);
      this.status.set(r.status);
      this.error.set(r.events.length ? '' : r.status.error ? `Calendar unavailable: ${r.status.error}` : '');
    } catch {
      this.error.set('Cannot reach the backend.');
    } finally {
      this.loaded.set(true);
      this.now.set(Date.now());
    }
  }

  toggleImpact(i: Impact) {
    const s = new Set(this.impactOn());
    s.has(i) ? s.delete(i) : s.add(i);
    this.impactOn.set(s);
  }

  toggleCur(c: string) {
    const s = new Set(this.curOff());
    s.has(c) ? s.delete(c) : s.add(c);
    this.curOff.set(s);
  }

  protected dots(i: Impact) {
    return i === 'High' ? '●●●' : i === 'Medium' ? '●●○' : i === 'Low' ? '●○○' : '○○○';
  }

  protected time(t: number) {
    return new Date(t).toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit' });
  }

  protected ago(t: number) {
    const m = Math.round((Date.now() - t) / 60000);
    return m < 1 ? 'just now' : m < 60 ? `${m} min ago` : `${Math.round(m / 60)} h ago`;
  }
}
