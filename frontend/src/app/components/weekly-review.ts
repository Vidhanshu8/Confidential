import { ChangeDetectionStrategy, Component, inject, signal } from '@angular/core';
import { Api } from '../api';
import { fmtMoney, fmtR, fmtTime } from '../format';
import { GroupStat, WeeklyReview } from '../models';

const WEEK = 7 * 86400_000;

/** Weekly review: results by setup / session / instrument / emotion, rule breaks, and the one thing to fix. */
@Component({
  selector: 'app-weekly-review',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card">
      <div class="head">
        <h2>Weekly review</h2>
        <div class="nav">
          <button class="btn" (click)="shift(-1)" aria-label="Previous week">←</button>
          <span>{{ w() ? range(w()!) : '' }}</span>
          <button class="btn" (click)="shift(1)" [disabled]="isCurrent()" aria-label="Next week">→</button>
        </div>
      </div>
      @if (w(); as w) {
        <ul class="summary">@for (s of w.summary; track s) { <li>{{ s }}</li> }</ul>
        @if (w.overall) {
          <div class="grid">
            @for (g of groups(w); track g.title) {
              <div>
                <h3>{{ g.title }}</h3>
                <table class="tbl">
                  <thead><tr><th></th><th class="num">Trades</th><th class="num">Win</th><th class="num">R</th><th class="num">P&amp;L</th></tr></thead>
                  <tbody>
                    @for (r of g.rows; track r.name) {
                      <tr><td>{{ r.name }}</td><td class="num">{{ r.trades }}</td><td class="num">{{ r.winRatePct.toFixed(0) }}%</td>
                        <td class="num" [class.pos]="r.totalR > 0" [class.neg]="r.totalR < 0">{{ fmtR(r.totalR) }}</td>
                        <td class="num" [class.pos]="r.pnl > 0" [class.neg]="r.pnl < 0">{{ fmtMoney(r.pnl) }}</td></tr>
                    }
                  </tbody>
                </table>
              </div>
            }
          </div>
        }
        @if (w.ruleBreaks.length) {
          <h3>Rule breaks ({{ w.ruleBreaks.length }} trades)</h3>
          <table class="tbl">
            <thead><tr><th>Opened</th><th>Trade</th><th>What went wrong</th><th class="num">R</th></tr></thead>
            <tbody>
              @for (b of w.ruleBreaks; track b.id) {
                <tr><td>{{ fmtTime(b.t, true) }}</td><td>{{ b.label }}</td><td class="small">{{ b.breaks.join(' · ') }}</td>
                  <td class="num" [class.pos]="(b.r ?? 0) > 0" [class.neg]="(b.r ?? 0) < 0">{{ fmtR(b.r) }}</td></tr>
              }
            </tbody>
          </table>
        } @else if (w.overall) {
          <p class="pos">✓ No rule breaks this week.</p>
        }
        <div class="foot small muted">
          @if (w.best) { <span>Best: {{ w.best.label }} {{ fmtR(w.best.r) }}</span> }
          @if (w.worst && w.worst.id !== w.best?.id) { <span>Worst: {{ w.worst.label }} {{ fmtR(w.worst.r) }}</span> }
          @if (w.model.trades) { <span>Engine: {{ w.model.trades }} graded plans, {{ fmtR(w.model.totalR) }}</span> }
        </div>
      }
    </div>
  `,
  styles: `
    .head { display: flex; justify-content: space-between; align-items: center; gap: 10px; }
    .nav { display: flex; gap: 8px; align-items: center; }
    .nav .btn { padding: 3px 10px; }
    .summary { margin: 6px 0 10px; padding-left: 18px; }
    .grid { display: grid; grid-template-columns: repeat(auto-fit, minmax(300px, 1fr)); gap: 12px 18px; }
    h3 { font-size: 13px; color: var(--text-secondary); margin: 12px 0 4px; }
    .foot { display: flex; gap: 18px; margin-top: 10px; flex-wrap: wrap; }
  `,
})
export class WeeklyReviewCard {
  private api = inject(Api);
  w = signal<WeeklyReview | null>(null);
  private start = Date.now();
  protected readonly fmtR = fmtR;
  protected readonly fmtMoney = fmtMoney;
  protected readonly fmtTime = fmtTime;

  constructor() {
    this.load();
  }

  async load() {
    this.w.set(await this.api.weeklyReview(this.start));
  }

  shift(n: number) {
    this.start = (this.w()?.weekStart ?? this.start) + n * WEEK + 3600_000;
    this.load();
  }

  isCurrent() {
    const w = this.w();
    return !!w && Date.now() < w.weekEnd;
  }

  range(w: WeeklyReview) {
    const f = (t: number) => new Date(t).toLocaleDateString(undefined, { month: 'short', day: 'numeric' });
    return `${f(w.weekStart)} – ${f(w.weekEnd - 1)}`;
  }

  groups(w: WeeklyReview): { title: string; rows: GroupStat[] }[] {
    return [
      { title: 'By setup', rows: w.bySetup },
      { title: 'By session', rows: w.bySession },
      { title: 'By instrument', rows: w.byInstrument },
      { title: 'By emotion before entry', rows: w.byEmotion },
    ].filter((g) => g.rows.length);
  }
}
