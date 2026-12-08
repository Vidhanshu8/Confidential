import { ChangeDetectionStrategy, Component, input } from '@angular/core';
import { RouterLink } from '@angular/router';
import { NewsContext, NewsReaction, ReactionGroup, ReactionStat } from '../models';

/** Economic-calendar context for one instrument: blackout window and the next 24h of releases. */
@Component({
  selector: 'app-news-card',
  imports: [RouterLink],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @let n = news();
    <div class="card" [class.warn]="n.blackout.length">
      <div class="head">
        <h2>Economic calendar</h2>
        <a routerLink="/calendar" class="muted small">Full week ↗</a>
      </div>
      @if (n.blackout.length) {
        <p class="blk">
          <b>⚠ Stand aside.</b> High-impact release inside your window ({{ n.beforeMin }} min before to {{ n.afterMin }} min after):
          @for (e of n.blackout; track e.t + e.title) {
            <span class="ev">{{ e.currency }} {{ e.title }} · {{ rel(e.t) }}</span>
          }
          Spreads widen and stops get run around releases. Sizing is blocked until the window passes.
        </p>
      } @else {
        <p class="muted">No high-impact release in the next {{ n.beforeMin }} min for {{ n.currencies.join(', ') }}.</p>
      }
      @if (n.upcoming.length) {
        <table class="tbl">
          <thead><tr><th>When</th><th>Impact</th><th>Event</th><th>Forecast</th><th>Previous</th><th>Typical 1h range here</th></tr></thead>
          <tbody>
            @for (e of n.upcoming; track e.t + e.title) {
              <tr>
                <td>{{ time(e.t) }} <span class="muted">({{ rel(e.t) }})</span></td>
                <td><span [class]="'imp imp-' + e.impact.toLowerCase()">{{ e.impact === 'High' ? '●●●' : '●●' }} {{ e.impact }}</span></td>
                <td>{{ e.currency }} {{ e.title }}</td>
                <td>{{ e.forecast ?? '–' }}</td>
                <td>{{ e.previous ?? '–' }}</td>
                <td>{{ typical(e.title, e.currency) }}</td>
              </tr>
            }
          </tbody>
        </table>
      }
      @if (reaction(); as r) {
        @if (r.byEvent.length) {
          <h3>How this instrument has reacted to releases</h3>
          <table class="tbl">
            <thead><tr><th>Release</th><th class="num">Samples</th>
              @for (h of r.horizons; track h) { <th class="num">{{ h }} move</th><th class="num">{{ h }} range</th> }
              <th class="num">Up after 1h</th><th class="num">Beat → up</th></tr></thead>
            <tbody>
              @for (g of r.byEvent.slice(0, 8); track g.currency + g.title) {
                <tr>
                  <td>{{ g.currency }} {{ g.title }}</td>
                  <td class="num">{{ g.count }}</td>
                  @for (h of r.horizons; track h) {
                    <td class="num">{{ stat(g, h)?.avgAbsMove?.toFixed(1) ?? '–' }}</td>
                    <td class="num">{{ stat(g, h)?.avgRange?.toFixed(1) ?? '–' }}</td>
                  }
                  <td class="num">{{ stat(g, '1h') ? stat(g, '1h')!.upPct.toFixed(0) + '%' : '–' }}</td>
                  <td class="num">{{ g.surpriseAgreementPct !== undefined ? g.surpriseAgreementPct.toFixed(0) + '% (' + g.surpriseSamples + ')' : '–' }}</td>
                </tr>
              }
            </tbody>
          </table>
          <p class="muted small">Moves and ranges in ATR multiples (average absolute close-to-close move and high–low range after the release), measured on this instrument's own candles. {{ r.actualsNote }}</p>
        } @else if (r.note) {
          <p class="muted small">Release reactions: {{ r.note }}</p>
        }
      }
      <p class="muted small">
        Watching {{ n.currencies.join(', ') }} ({{ n.why }}). Change this in Setup.
        Source: {{ n.calendar.source }}{{ n.calendar.fetched ? ', updated ' + rel(n.calendar.fetched) : '' }}.
        @if (n.calendar.error) { <span class="neg">Last refresh failed: {{ n.calendar.error }}</span> }
      </p>
    </div>
  `,
  styles: `
    .head { display: flex; justify-content: space-between; align-items: baseline; }
    .head a { text-decoration: none; }
    .small { font-size: 12px; }
    .blk { margin: 4px 0 10px; }
    .ev { display: inline-block; margin: 0 8px 0 4px; font-weight: 600; }
    .imp { font-size: 12px; white-space: nowrap; }
    .imp-high { color: var(--critical-text); }
    .imp-medium { color: var(--warning); }
    h3 { font-size: 13px; margin: 14px 0 6px; color: var(--text-secondary); font-weight: 600; }
  `,
})
export class NewsCard {
  news = input.required<NewsContext>();
  reaction = input<NewsReaction | null>(null);

  protected stat(g: ReactionGroup, h: string): ReactionStat | undefined {
    return g[h] as ReactionStat | undefined;
  }

  protected typical(title: string, currency: string) {
    const g = this.reaction()?.byEvent.find((x) => x.title === title && x.currency === currency);
    const s = g ? this.stat(g, '1h') ?? this.stat(g, '15m') : undefined;
    return s ? `${s.avgRange.toFixed(1)}× ATR (${g!.count})` : '–';
  }

  protected time(t: number) {
    return new Date(t).toLocaleString(undefined, { weekday: 'short', hour: '2-digit', minute: '2-digit' });
  }

  protected rel(t: number) {
    const m = Math.round((t - Date.now()) / 60000);
    const abs = Math.abs(m);
    const txt = abs < 60 ? `${abs} min` : abs < 48 * 60 ? `${(abs / 60).toFixed(abs < 600 ? 1 : 0)} h` : `${Math.round(abs / 1440)} d`;
    return m === 0 ? 'now' : m > 0 ? `in ${txt}` : `${txt} ago`;
  }
}
