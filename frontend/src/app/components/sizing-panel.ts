import { ChangeDetectionStrategy, Component, effect, inject, input, signal, untracked } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { HttpErrorResponse } from '@angular/common/http';
import { RouterLink } from '@angular/router';
import { Api } from '../api';
import { EMOTION_LABELS, fmtMoney, fmtNum } from '../format';
import { Account, Direction, Plan, SizeResult } from '../models';

/**
 * Pre-trade gate + position sizing. A professional workflow:
 * 1) state check (emotion, conviction, news)  2) risk desk check  3) size from the stop, not from a gut feeling
 * 4) log the trade with the reasons, so it can be reviewed later.
 */
@Component({
  selector: 'app-sizing-panel',
  imports: [FormsModule, RouterLink],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="card">
      <h2>Before you trade: state check &amp; position size</h2>
      @if (account(); as acc) {
        @if (!acc.balance) {
          <div class="flag amber">Set your account size and risk appetite first on <a routerLink="/account">Account &amp; Risk</a>.</div>
        }
        <div class="cols">
          <div>
            <h3>1 · Your state</h3>
            <label>How do you feel right now?
              <select [(ngModel)]="emotion">
                <option value="">Choose honestly…</option>
                @for (e of emotionKeys; track e) {
                  <option [value]="e">{{ EMOTION_LABELS[e] }}</option>
                }
              </select>
            </label>
            @if (emotion && emotions()[emotion]) {
              <p class="coach">{{ emotions()[emotion] }}</p>
            }
            <label>Conviction in this setup (1–5) <input type="number" min="1" max="5" [(ngModel)]="confidence" /></label>
            <label class="chk"><input type="checkbox" [(ngModel)]="newsSoon" /> High-impact news within 30 min</label>
            <label class="chk"><input type="checkbox" [(ngModel)]="checkedChart" /> I looked at the higher timeframe myself</label>
          </div>
          <div>
            <h3>2 · Trade levels</h3>
            <label>Direction
              <select [(ngModel)]="direction"><option value="LONG">LONG</option><option value="SHORT">SHORT</option></select>
            </label>
            <label>Entry <input type="number" step="any" [(ngModel)]="entry" /></label>
            <label>Stop-loss <input type="number" step="any" [(ngModel)]="stop" /></label>
            <label>Target <input type="number" step="any" [(ngModel)]="target" /></label>
            <label>Risk % (blank = your default) <input type="number" step="0.05" min="0.05" max="10" [(ngModel)]="riskPct" /></label>
            @if (plan()?.limitEntry) {
              <button class="btn small" (click)="entry = plan()!.limitEntry">Use limit entry {{ fmtNum(plan()!.limitEntry) }}</button>
            }
          </div>
        </div>
        <div class="actions">
          <button class="btn primary" (click)="calc()" [disabled]="!emotion || busy()">{{ busy() ? 'Checking…' : 'Check & size the trade' }}</button>
          @if (!emotion) {
            <span class="muted">Pick your emotional state first. It changes the answer.</span>
          }
        </div>

        @if (error()) {
          <div class="flag red">{{ error() }}</div>
        }
        @if (res(); as r) {
          <div class="result" [class.blocked]="!r.allowed">
            <div class="go">{{ r.allowed ? '✓ Allowed' : '■ Do not take this trade' }}</div>
            @for (b of r.blockers; track b) {
              <div class="flag red">{{ b }}</div>
            }
            @if (r.error) {
              <div class="flag red">{{ r.error }}</div>
            }
            @for (n of r.notes; track n) {
              <div class="flag amber">{{ n }}</div>
            }
            @for (w of r.warnings ?? []; track w) {
              <div class="flag amber">{{ w }}</div>
            }
            @if (r.ok) {
              <div class="tiles">
                <div class="tile"><span class="muted">Quantity</span><b>{{ r.qty }}</b><span class="muted small">{{ r.lots }} lot(s) of {{ r.lotSize }}</span></div>
                <div class="tile"><span class="muted">Money at risk</span><b class="neg">{{ fmtMoney(r.riskAmount, acc.currency) }}</b><span class="muted small">{{ r.riskPctActual?.toFixed(2) }}% of account</span></div>
                <div class="tile"><span class="muted">Profit at target</span><b class="pos">{{ fmtMoney(r.targets?.[0]?.profit, acc.currency) }}</b><span class="muted small">{{ r.targets?.[0]?.rr?.toFixed(2) }}R after fees</span></div>
                <div class="tile"><span class="muted">Position value</span><b>{{ fmtMoney(r.notional, acc.currency) }}</b><span class="muted small">margin {{ fmtMoney(r.marginRequired, acc.currency) }}</span></div>
                <div class="tile"><span class="muted">Break-even win rate</span><b>{{ r.breakevenWinRatePct?.toFixed(0) }}%</b><span class="muted small">at this R:R</span></div>
              </div>
            }
          </div>
          @if (r.ok) {
            <div class="log">
              <h3>3 · Took it? Log it</h3>
              <label>Setup name <input [(ngModel)]="setup" placeholder="e.g. OB + sweep, London" /></label>
              <label>Notes / why <input [(ngModel)]="notes" placeholder="What do you see?" /></label>
              @if (!r.allowed) {
                <label class="chk"><input type="checkbox" [(ngModel)]="override" /> I'm taking it anyway (logged as a rule break)</label>
              }
              <button class="btn" (click)="log(r)" [disabled]="(!r.allowed && !override) || busy()">Log trade in journal</button>
              @if (logged()) {
                <span class="pos">Logged ✓ <a routerLink="/journal">open journal</a></span>
              }
            </div>
          }
        }
      } @else {
        <p class="muted">Loading account…</p>
      }
    </div>
  `,
  styles: `
    h3 { font-size: 13px; color: var(--text-secondary); margin: 6px 0; font-weight: 600; }
    .cols { display: grid; grid-template-columns: 1fr 1fr; gap: 24px; }
    @media (max-width: 900px) { .cols { grid-template-columns: 1fr; } }
    label { display: flex; justify-content: space-between; align-items: center; gap: 10px; margin: 7px 0; font-size: 13px; }
    label input, label select { width: 170px; }
    label.chk { justify-content: flex-start; } label.chk input { width: auto; }
    .coach { background: var(--surface-1); border-left: 3px solid var(--accent); padding: 6px 10px; font-size: 13px; margin: 4px 0; }
    .actions { display: flex; align-items: center; gap: 12px; margin: 12px 0 4px; }
    .flag { margin-top: 8px; padding: 6px 10px; border-radius: 6px; font-size: 13px; }
    .flag.red { background: rgba(220, 60, 61, .12); color: var(--critical-text); }
    .flag.amber { background: rgba(251, 179, 21, .10); color: var(--warning); }
    .result { margin-top: 12px; border-top: 1px solid var(--border); padding-top: 10px; }
    .go { font-size: 18px; font-weight: 800; color: var(--good-text); }
    .blocked .go { color: var(--critical-text); }
    .tiles { display: grid; grid-template-columns: repeat(auto-fit, minmax(150px, 1fr)); gap: 10px; margin-top: 10px; }
    .tile { background: var(--surface-1); border: 1px solid var(--border); border-radius: 8px; padding: 8px 10px; display: flex; flex-direction: column; }
    .tile b { font-size: 18px; font-variant-numeric: tabular-nums; }
    .small { font-size: 11px; } .btn.small { padding: 3px 8px; font-size: 12px; }
    .log { margin-top: 14px; border-top: 1px solid var(--border); padding-top: 8px; display: flex; flex-wrap: wrap; gap: 4px 18px; align-items: center; }
    .log h3 { width: 100%; }
    .log label input { width: 220px; }
    a { color: var(--accent); }
  `,
})
export class SizingPanel {
  private api = inject(Api);
  plan = input<Plan | null>(null);
  instrumentId = input<number | null>(null);
  label = input('');

  account = signal<Account | null>(null);
  emotions = signal<Record<string, string>>({});
  res = signal<SizeResult | null>(null);
  error = signal('');
  busy = signal(false);
  logged = signal(false);

  protected readonly EMOTION_LABELS = EMOTION_LABELS;
  protected readonly emotionKeys = Object.keys(EMOTION_LABELS);
  protected readonly fmtMoney = fmtMoney;
  protected readonly fmtNum = fmtNum;

  emotion = '';
  confidence = 3;
  newsSoon = false;
  checkedChart = false;
  direction: Direction = 'LONG';
  entry: number | null = null;
  stop: number | null = null;
  target: number | null = null;
  riskPct: number | null = null;
  setup = '';
  notes = '';
  override = false;
  private seededFor: number | null = null;

  constructor() {
    this.api.account().then((a) => {
      this.account.set(a.account);
      this.emotions.set(a.emotions);
    });
    // Prefill levels from the plan once per plan timestamp (don't overwrite the user's edits on every refresh).
    effect(() => {
      const p = this.plan();
      untracked(() => {
        if (p && p.direction && p.t !== this.seededFor) {
          this.seededFor = p.t;
          this.direction = p.direction;
          this.entry = round(p.entry);
          this.stop = round(p.stop);
          this.target = round(p.target);
        }
      });
    });
  }

  async calc() {
    this.error.set('');
    this.logged.set(false);
    if (!this.entry || !this.stop) return this.error.set('Entry and stop-loss are required.');
    this.busy.set(true);
    try {
      this.res.set(
        await this.api.size({
          instrumentId: this.instrumentId(),
          direction: this.direction,
          entry: Number(this.entry),
          stop: Number(this.stop),
          targets: [this.target ? Number(this.target) : null],
          riskPct: this.riskPct ? Number(this.riskPct) : null,
          emotion: this.emotion,
          confidence: Number(this.confidence),
          newsSoon: this.newsSoon,
          planVerdict: this.plan()?.verdict ?? null,
        }),
      );
    } catch (e) {
      this.error.set(errText(e));
    } finally {
      this.busy.set(false);
    }
  }

  async log(r: SizeResult) {
    this.busy.set(true);
    try {
      const p = this.plan();
      const followed = r.allowed && !!p && p.direction === this.direction && (p.verdict === 'TAKE' || p.verdict === 'CONSIDER');
      await this.api.openTrade({
        instrumentId: this.instrumentId(),
        label: this.label() || 'Manual',
        direction: this.direction,
        entry: Number(this.entry),
        stop: Number(this.stop),
        target: this.target ? Number(this.target) : null,
        qty: r.qty!,
        planScore: p?.score ?? null,
        planVerdict: p?.verdict ?? null,
        emotion: this.emotion,
        confidence: Number(this.confidence),
        followedPlan: followed,
        setup: this.setup || null,
        notes: this.notes || null,
      });
      this.logged.set(true);
    } catch (e) {
      this.error.set(errText(e));
    } finally {
      this.busy.set(false);
    }
  }
}

function round(x: number | null): number | null {
  if (x === null) return null;
  const a = Math.abs(x);
  const d = a >= 100 ? 2 : a >= 1 ? 4 : 6;
  return Number(x.toFixed(d));
}

export function errText(e: unknown): string {
  if (e instanceof HttpErrorResponse) {
    const d = e.error?.detail;
    if (typeof d === 'string') return d;
    if (Array.isArray(d)) return d.map((x: { msg: string }) => x.msg).join('; ');
    return e.status === 0 ? 'Cannot reach the backend.' : `Request failed (${e.status}).`;
  }
  return 'Something went wrong.';
}
