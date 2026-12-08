import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { Chart } from '../chart/chart';
import { errText } from '../components/sizing-panel';
import { WeeklyReviewCard } from '../components/weekly-review';
import { EMOTION_LABELS, MISTAKES, fmtMoney, fmtNum, fmtR, fmtTime } from '../format';
import { Desk, ModelStats, PlanRow, TraderStats, UserTrade } from '../models';

/** The trader's journal: the part most traders skip, and the part that fixes behaviour. */
@Component({
  selector: 'app-journal-page',
  imports: [FormsModule, Chart, WeeklyReviewCard],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Journal</h1><span class="muted">Your trades, your emotions, your mistakes, and the model's track record</span></div>

    @if (err()) { <div class="card warn">{{ err() }}</div> }

    @if (stats(); as s) {
      <div class="tiles">
        <div class="tile"><span class="muted">Closed trades</span><b>{{ s.overall?.trades ?? 0 }}</b></div>
        <div class="tile"><span class="muted">Net P&amp;L</span><b [class]="(s.overall?.pnl ?? 0) >= 0 ? 'pos' : 'neg'">{{ fmtMoney(s.overall?.pnl) }}</b></div>
        <div class="tile"><span class="muted">Win rate</span><b>{{ s.overall ? s.overall.winRatePct.toFixed(0) + '%' : '–' }}</b></div>
        <div class="tile"><span class="muted">Avg per trade</span><b>{{ fmtR(s.overall?.avgR) }}</b></div>
        <div class="tile"><span class="muted">Profit factor</span><b>{{ s.overall?.profitFactor?.toFixed(2) ?? '–' }}</b></div>
        <div class="tile"><span class="muted">Discipline (followed plan)</span><b>{{ s.disciplinePct != null ? s.disciplinePct.toFixed(0) + '%' : '–' }}</b></div>
      </div>
      @for (i of s.insights; track i) { <div class="insight">💡 {{ i }}</div> }
    }

    <app-weekly-review />

    <div class="card">
      <h2>Open trades</h2>
      @for (t of openTrades(); track t.id) {
        <div class="open">
          <div class="otop">
            <b [class]="t.direction === 'LONG' ? 'pos' : 'neg'">{{ t.direction === 'LONG' ? '▲' : '▼' }} {{ t.direction }}</b>
            <b>{{ t.label }}</b>
            <span class="muted">qty {{ t.qty }} · entry {{ fmtNum(t.entry) }} · stop {{ fmtNum(t.stop) }} · target {{ fmtNum(t.target) }} · risk {{ fmtMoney(t.risk_amount) }}
              · {{ fmtTime(t.opened_t, true) }} · felt {{ EMOTION_LABELS[t.emotion_before ?? ''] ?? t.emotion_before }}</span>
          </div>
          @if (closing() === t.id) {
            <div class="close-form">
              <label>Exit price <input type="number" step="any" [(ngModel)]="exitPrice" /></label>
              <label>How do you feel now?
                <select [(ngModel)]="emotionAfter"><option value="">–</option>
                  @for (e of emotionKeys; track e) { <option [value]="e">{{ EMOTION_LABELS[e] }}</option> }
                </select>
              </label>
              <label class="chk"><input type="checkbox" [(ngModel)]="followed" /> I followed my plan (entry, stop, exit rules)</label>
              <div class="mist">
                <span class="muted">Mistakes (be honest, this is where improvement comes from):</span>
                @for (m of MISTAKES; track m) {
                  <label class="chk"><input type="checkbox" [checked]="mistakes.has(m)" (change)="toggle(m)" /> {{ m }}</label>
                }
              </div>
              <label class="wide">Lesson <input [(ngModel)]="lesson" placeholder="One sentence you'd tell yourself next time" /></label>
              <div class="row">
                <button class="btn primary" (click)="close(t)">Close trade</button>
                <button class="btn" (click)="closing.set(null)">Cancel</button>
              </div>
            </div>
          } @else {
            <div class="row">
              <button class="btn" (click)="startClose(t)">Close / review</button>
              <button class="btn danger" (click)="del(t)">Delete</button>
            </div>
          }
        </div>
      } @empty {
        <p class="muted">No open trades. Log trades from an instrument's Trade plan tab after sizing them.</p>
      }
    </div>

    @if (stats(); as s) {
      @if (s.equityCurve.length > 1) {
        <div class="card">
          <h2>Equity curve (realised P&amp;L)</h2>
          <app-chart [t]="curveT()" [lines]="[{ name: 'Cumulative P&L', values: curveV(), color: 'var(--series-1)' }]" [height]="180" ariaLabel="Equity curve" />
        </div>
      }
      <div class="two">
        <div class="card">
          <h2>Results by emotional state</h2>
          <table class="tbl">
            <thead><tr><th>Before the trade</th><th>Trades</th><th>Win rate</th><th>Avg</th><th>P&amp;L</th></tr></thead>
            <tbody>
              @for (k of emotionRows(); track k) {
                <tr><td>{{ EMOTION_LABELS[k] ?? k }}</td><td>{{ s.byEmotion[k].trades }}</td><td>{{ s.byEmotion[k].winRatePct.toFixed(0) }}%</td>
                  <td>{{ fmtR(s.byEmotion[k].avgR) }}</td><td [class]="s.byEmotion[k].pnl >= 0 ? 'pos' : 'neg'">{{ fmtMoney(s.byEmotion[k].pnl) }}</td></tr>
              } @empty { <tr><td colspan="5" class="muted">No closed trades yet.</td></tr> }
            </tbody>
          </table>
        </div>
        <div class="card">
          <h2>Plan adherence &amp; mistakes</h2>
          <table class="tbl">
            <thead><tr><th></th><th>Trades</th><th>Win rate</th><th>Avg</th></tr></thead>
            <tbody>
              <tr><td>Followed the plan</td><td>{{ s.followedPlan?.trades ?? 0 }}</td><td>{{ s.followedPlan ? s.followedPlan.winRatePct.toFixed(0) + '%' : '–' }}</td><td>{{ fmtR(s.followedPlan?.avgR) }}</td></tr>
              <tr><td>Broke the plan</td><td>{{ s.brokePlan?.trades ?? 0 }}</td><td>{{ s.brokePlan ? s.brokePlan.winRatePct.toFixed(0) + '%' : '–' }}</td><td>{{ fmtR(s.brokePlan?.avgR) }}</td></tr>
            </tbody>
          </table>
          <ul class="mlist">
            @for (m of mistakeRows(); track m[0]) { <li><b>{{ m[1] }}×</b> {{ m[0] }}</li> }
          </ul>
        </div>
      </div>
    }

    <div class="card">
      <h2>Closed trades</h2>
      <div class="scroll">
        <table class="tbl">
          <thead><tr><th>Closed</th><th>Instrument</th><th>Side</th><th>Qty</th><th>Entry</th><th>Exit</th><th>P&amp;L</th><th>R</th><th>Felt</th><th>Plan</th><th>Mistakes / lesson</th></tr></thead>
          <tbody>
            @for (t of closedTrades(); track t.id) {
              <tr>
                <td>{{ fmtTime(t.closed_t!, true) }}</td><td>{{ t.label }}</td><td>{{ t.direction }}</td><td>{{ t.qty }}</td>
                <td>{{ fmtNum(t.entry) }}</td><td>{{ fmtNum(t.exit) }}</td>
                <td [class]="(t.pnl ?? 0) >= 0 ? 'pos' : 'neg'">{{ fmtMoney(t.pnl) }}</td><td>{{ fmtR(t.r) }}</td>
                <td>{{ EMOTION_LABELS[t.emotion_before ?? ''] ?? '–' }} → {{ EMOTION_LABELS[t.emotion_after ?? ''] ?? '–' }}</td>
                <td>{{ t.followed_plan ? '✓' : '✗' }}</td>
                <td class="muted">{{ t.mistakes.join(', ') }}{{ t.lessons ? ' · ' + t.lessons : '' }}</td>
              </tr>
            } @empty { <tr><td colspan="11" class="muted">Nothing yet.</td></tr> }
          </tbody>
        </table>
      </div>
    </div>

    @if (model(); as m) {
      <div class="card">
        <h2>Model journal (all instruments, auto-graded)</h2>
        <p>{{ m.stats.trades }} graded plans · {{ m.stats.open }} open · win rate {{ m.stats.winRatePct != null ? m.stats.winRatePct.toFixed(0) + '%' : '–' }}
          · avg {{ fmtR(m.stats.avgR) }} · total {{ fmtR(m.stats.totalR) }} · max drawdown {{ m.stats.maxDrawdownR ? '−' + m.stats.maxDrawdownR.toFixed(1) + 'R' : '–' }}</p>
        <div class="scroll">
          <table class="tbl">
            <thead><tr><th>Time</th><th>Instrument</th><th>Side</th><th>Verdict</th><th>Score</th><th>Status</th></tr></thead>
            <tbody>
              @for (p of m.plans.slice(0, 200); track p.id) {
                <tr><td>{{ fmtTime(p.t, true) }}</td><td>{{ p.label }}</td><td>{{ p.direction }}</td><td>{{ p.verdict }}</td><td>{{ p.score }}</td>
                  <td [class]="(p.r ?? 0) > 0 ? 'pos' : (p.r ?? 0) < 0 ? 'neg' : ''">{{ p.status }} {{ p.status !== 'open' ? fmtR(p.r) : '' }}</td></tr>
              } @empty { <tr><td colspan="6" class="muted">No plans yet.</td></tr> }
            </tbody>
          </table>
        </div>
      </div>
    }
  `,
  styles: `
    .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-bottom: 12px; }
    .tile { background: var(--surface-2); border: 1px solid var(--border); border-radius: 10px; padding: 10px 12px; display: flex; flex-direction: column; gap: 2px; }
    .tile b { font-size: 20px; font-variant-numeric: tabular-nums; }
    .insight { background: var(--surface-2); border-left: 3px solid var(--accent); padding: 8px 12px; margin-bottom: 8px; border-radius: 4px; }
    .open { border-bottom: 1px solid var(--border); padding: 10px 0; }
    .otop { display: flex; gap: 10px; flex-wrap: wrap; align-items: baseline; }
    .row { display: flex; gap: 8px; margin-top: 8px; }
    .close-form { margin-top: 8px; display: flex; flex-wrap: wrap; gap: 8px 20px; align-items: center; }
    .close-form label { display: flex; gap: 8px; align-items: center; font-size: 13px; }
    .close-form input[type='number'] { width: 120px; }
    .wide input { width: 420px; }
    .mist { width: 100%; display: flex; flex-wrap: wrap; gap: 4px 16px; }
    .mist > span { width: 100%; }
    .chk input { width: auto; }
    .two { display: grid; grid-template-columns: 1fr 1fr; gap: 12px; }
    @media (max-width: 900px) { .two { grid-template-columns: 1fr; } }
    .mlist { margin: 10px 0 0; padding-left: 18px; }
    .scroll { max-height: 420px; overflow: auto; }
  `,
})
export class JournalPage {
  private api = inject(Api);
  trades = signal<UserTrade[]>([]);
  stats = signal<TraderStats | null>(null);
  desk = signal<Desk | null>(null);
  model = signal<{ plans: PlanRow[]; stats: ModelStats } | null>(null);
  err = signal('');
  closing = signal<number | null>(null);

  exitPrice: number | null = null;
  emotionAfter = '';
  followed = true;
  lesson = '';
  mistakes = new Set<string>();

  protected readonly EMOTION_LABELS = EMOTION_LABELS;
  protected readonly emotionKeys = Object.keys(EMOTION_LABELS);
  protected readonly MISTAKES = MISTAKES;
  protected readonly fmtMoney = fmtMoney;
  protected readonly fmtNum = fmtNum;
  protected readonly fmtR = fmtR;
  protected readonly fmtTime = fmtTime;

  openTrades = computed(() => this.trades().filter((t) => t.status === 'open'));
  closedTrades = computed(() => this.trades().filter((t) => t.status === 'closed'));
  emotionRows = computed(() => Object.keys(this.stats()?.byEmotion ?? {}));
  mistakeRows = computed(() => Object.entries(this.stats()?.mistakes ?? {}).sort((a, b) => b[1] - a[1]));
  curveT = computed(() => (this.stats()?.equityCurve ?? []).map((p) => p.t));
  curveV = computed(() => (this.stats()?.equityCurve ?? []).map((p) => p.equity));

  constructor() {
    this.load();
  }

  async load() {
    try {
      const [t, m] = await Promise.all([this.api.trades(), this.api.planJournal()]);
      this.trades.set(t.trades);
      this.stats.set(t.stats);
      this.desk.set(t.desk);
      this.model.set(m);
      this.err.set('');
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  startClose(t: UserTrade) {
    this.closing.set(t.id);
    this.exitPrice = t.target ?? t.entry;
    this.emotionAfter = '';
    this.followed = !!t.followed_plan;
    this.lesson = '';
    this.mistakes = new Set();
  }

  toggle(m: string) {
    if (this.mistakes.has(m)) this.mistakes.delete(m);
    else this.mistakes.add(m);
  }

  async close(t: UserTrade) {
    if (!this.exitPrice) return;
    try {
      await this.api.closeTrade(t.id, {
        exit: Number(this.exitPrice),
        emotionAfter: this.emotionAfter || null,
        mistakes: [...this.mistakes],
        lessons: this.lesson || null,
        followedPlan: this.followed,
      });
      this.closing.set(null);
      this.load();
    } catch (e) {
      this.err.set(errText(e));
    }
  }

  async del(t: UserTrade) {
    if (!confirm('Delete this trade from the journal?')) return;
    await this.api.deleteTrade(t.id);
    this.load();
  }
}
