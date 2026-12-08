import { ChangeDetectionStrategy, Component, computed, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { Api } from '../api';
import { CandleChart, PlanLine } from '../chart/candle-chart';
import { Marker } from '../chart/chart';
import { candleLabel, fmtNum, fmtR, fmtTime, verdictClass } from '../format';
import { Candle, Instrument, PracticeReveal, PracticeView, Series } from '../models';

function toSeries(cs: Candle[]): Series {
  const n = cs.length;
  const empty = () => new Array(n).fill(null);
  return {
    t: cs.map((c) => c.t), o: cs.map((c) => c.o), h: cs.map((c) => c.h), l: cs.map((c) => c.l), c: cs.map((c) => c.c),
    v: cs.map((c) => c.v ?? null), emaFast: empty(), emaSlow: empty(), rsi: empty(), macd: empty(), macdSignal: empty(), macdHist: empty(),
    bbMid: empty(), bbUpper: empty(), bbLower: empty(), atr: empty(), action: empty(), relVol: empty(),
  };
}

/** Bar-by-bar replay: decide with the plan hidden, then compare with the engine. */
@Component({
  selector: 'app-practice-page',
  imports: [FormsModule, CandleChart],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Replay practice</h1></div>
    <p class="muted intro">
      You get a past chart with the future hidden and no plan. Decide: long, short, or no trade. Then the engine's plan and what actually
      happened are revealed. Pattern recognition is built by deliberate repetition with feedback, not by watching live charts.
      Stops and targets for your call use the engine's levels when you agree with it, otherwise 1.5 ATR and your minimum R:R.
    </p>

    <div class="card row">
      <select [(ngModel)]="instId" aria-label="Instrument">
        @for (i of instruments(); track i.id) { <option [ngValue]="i.id">{{ i.label }} · {{ candleLabel(i.candle_sec) }} ({{ i.candle_count }})</option> }
      </select>
      <button class="btn primary" (click)="start()" [disabled]="!instId || busy()">{{ view() ? 'New session' : 'Start' }}</button>
      @if (err()) { <span class="neg">{{ err() }}</span> }
      @if (view(); as v) {
        <span class="score">
          You <b [class.pos]="v.score.userR > 0" [class.neg]="v.score.userR < 0">{{ fmtR(v.score.userR) }}</b>
          ({{ v.score.userWins }}/{{ v.score.userTrades }} won) · Engine <b [class.pos]="v.score.engineR > 0" [class.neg]="v.score.engineR < 0">{{ fmtR(v.score.engineR) }}</b>
          ({{ v.score.engineWins }}/{{ v.score.engineTrades }}) · agreement {{ v.score.agreementPct !== null ? v.score.agreementPct.toFixed(0) + '%' : '–' }} over {{ v.score.rounds }} rounds
        </span>
      }
    </div>

    @if (view(); as v) {
      <div class="card">
        <h2>{{ v.label }} · {{ fmtTime(v.candles[v.candles.length - 1].t, true) }} {{ rv() ? '· revealed' : '· what would you do?' }}</h2>
        <app-candle-chart [series]="series()" [planLines]="lines()" [markers]="markers()" [height]="420" ariaLabel="Practice chart" />
        @if (!rv()) {
          <div class="row actions">
            <button class="btn long" (click)="answer('LONG')" [disabled]="busy()">▲ Long</button>
            <button class="btn short" (click)="answer('SHORT')" [disabled]="busy()">▼ Short</button>
            <button class="btn" (click)="answer('SKIP')" [disabled]="busy()">No trade</button>
            <span class="muted small">Keyboard: L / S / N</span>
          </div>
        } @else {
          @let r = rv()!;
          <div class="reveal">
            <div class="tile">
              <div class="k">Your call</div>
              <div class="v">{{ r.user.choice === 'SKIP' ? 'No trade' : r.user.choice }}</div>
              <div class="small">{{ outcomeText(r.user.outcome, r.user.choice) }}</div>
            </div>
            <div class="tile">
              <div class="k">Engine</div>
              <div class="v"><span [class]="'pill ' + verdictClass(r.engine.verdict, r.plan.direction)">{{ r.engine.verdict }}{{ r.plan.direction ? ' · ' + r.plan.direction : '' }}</span> {{ r.engine.score }}</div>
              <div class="small">{{ outcomeText(r.engine.outcome, r.engine.action) }}</div>
            </div>
            <div class="tile">
              <div class="k">Agreement</div>
              <div class="v">{{ r.agree ? '✓ Same call' : '✗ Different call' }}</div>
              <div class="small muted">{{ r.plan.headline }}</div>
            </div>
          </div>
          <details>
            <summary>Engine checklist</summary>
            <ul class="checks">
              @for (c of r.plan.checks; track c.key) {
                <li [class]="c.ok === null ? 'muted' : c.ok ? 'pos' : 'neg'">{{ c.ok === null ? '–' : c.ok ? '✓' : '✗' }} {{ c.label }} <span class="muted small">{{ c.detail }}</span></li>
              }
              @for (b of r.plan.blockers; track b) { <li class="neg">⛔ {{ b }}</li> }
            </ul>
          </details>
          <div class="row actions">
            <button class="btn primary" (click)="next()" [disabled]="busy()">Next situation →</button>
            <span class="muted small">Steps 8–40 bars forward. {{ v.remaining }} bars of future left in this history.</span>
          </div>
        }
      </div>
      @if (v.rounds.length) {
        <div class="card">
          <h2>This session</h2>
          <table class="tbl">
            <thead><tr><th>Time</th><th>You</th><th>Engine</th><th class="num">Engine score</th><th class="num">Your R</th><th class="num">Engine R</th></tr></thead>
            <tbody>
              @for (x of v.rounds.slice().reverse(); track x.t) {
                <tr><td>{{ fmtTime(x.t, true) }}</td><td>{{ x.choice }}</td><td>{{ x.engineAction }}</td><td class="num">{{ x.engineScore }}</td>
                  <td class="num" [class.pos]="x.userR > 0" [class.neg]="x.userR < 0">{{ fmtR(x.userR) }}</td>
                  <td class="num" [class.pos]="x.engineR > 0" [class.neg]="x.engineR < 0">{{ fmtR(x.engineR) }}</td></tr>
              }
            </tbody>
          </table>
        </div>
      }
    }
  `,
  styles: `
    .intro { max-width: 880px; margin-top: -6px; }
    .score { margin-left: auto; font-size: 13px; }
    .actions { margin-top: 10px; }
    .btn.long { color: var(--good-text); border-color: var(--good); }
    .btn.short { color: var(--critical-text); border-color: var(--critical); }
    .reveal { display: grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap: 10px; margin-top: 10px; }
    .checks { list-style: none; padding-left: 0; margin: 6px 0; }
    details { margin-top: 10px; }
  `,
  host: { '(document:keydown)': 'key($event)' },
})
export class PracticePage {
  private api = inject(Api);
  instruments = signal<Instrument[]>([]);
  instId: number | null = null;
  view = signal<PracticeView | null>(null);
  rv = signal<PracticeReveal | null>(null);
  busy = signal(false);
  err = signal('');
  protected readonly fmtNum = fmtNum;
  protected readonly fmtR = fmtR;
  protected readonly fmtTime = fmtTime;
  protected readonly candleLabel = candleLabel;
  protected readonly verdictClass = verdictClass;

  series = computed(() => toSeries([...(this.view()?.candles ?? []), ...(this.rv()?.forward ?? [])]));
  markers = computed<Marker[]>(() => {
    const v = this.view();
    const r = this.rv();
    if (!v || !r || r.user.choice === 'SKIP') return [];
    return [{ index: v.candles.length - 1, kind: r.user.choice === 'LONG' ? 'buy' : 'sell', label: 'You' }];
  });
  lines = computed<PlanLine[]>(() => {
    const r = this.rv();
    if (!r) return [];
    const out: PlanLine[] = [{ price: r.price, label: 'Decision', kind: 'entry' }];
    if (r.engine.action !== 'SKIP') {
      if (r.plan.stop) out.push({ price: r.plan.stop, label: 'Engine stop', kind: 'stop' });
      if (r.plan.target) out.push({ price: r.plan.target, label: 'Engine target', kind: 'target' });
    }
    if (r.user.choice !== 'SKIP' && r.user.stop && r.user.target && r.user.stop !== r.plan.stop) {
      out.push({ price: r.user.stop, label: 'Your stop', kind: 'stop' }, { price: r.user.target, label: 'Your target', kind: 'target' });
    }
    return out;
  });

  constructor() {
    this.api.instruments().then((ins) => {
      const ok = ins.filter((i) => (i.candle_count ?? 0) >= 420);
      this.instruments.set(ok);
      this.instId = ok[0]?.id ?? null;
      if (!ok.length) this.err.set('Load an instrument with at least 420 candles first (Instruments → Load history).');
    });
  }

  private async call<T>(fn: () => Promise<T>): Promise<T | null> {
    this.busy.set(true);
    this.err.set('');
    try {
      return await fn();
    } catch (e: unknown) {
      this.err.set((e as { error?: { detail?: string } }).error?.detail ?? 'Request failed.');
      return null;
    } finally {
      this.busy.set(false);
    }
  }

  async start() {
    const v = await this.call(() => this.api.practiceStart(Number(this.instId)));
    if (v) { this.rv.set(null); this.view.set(v); }
  }

  async answer(choice: 'LONG' | 'SHORT' | 'SKIP') {
    const v = this.view();
    if (!v || this.rv()) return;
    const r = await this.call(() => this.api.practiceAnswer(v.session.id, choice));
    if (r) {
      this.rv.set(r);
      const rounds = [...v.rounds, { t: r.t, choice, engineAction: r.engine.action, engineScore: r.engine.score, agree: r.agree, userR: r.user.r, engineR: r.engine.r }];
      this.view.set({ ...v, score: r.score, rounds });
    }
  }

  async next() {
    const v = this.view();
    if (!v) return;
    const n = await this.call(() => this.api.practiceNext(v.session.id));
    if (n) { this.rv.set(null); this.view.set(n); }
  }

  key(e: KeyboardEvent) {
    if ((e.target as HTMLElement)?.tagName === 'INPUT' || (e.target as HTMLElement)?.tagName === 'SELECT' || !this.view() || this.busy()) return;
    const k = e.key.toLowerCase();
    if (!this.rv()) {
      if (k === 'l') this.answer('LONG');
      else if (k === 's') this.answer('SHORT');
      else if (k === 'n') this.answer('SKIP');
    } else if (k === 'enter' || k === 'arrowright') this.next();
  }

  outcomeText(o: PracticeReveal['user']['outcome'], action: string) {
    if (action === 'SKIP') return 'No position: 0R';
    if (!o) return 'Still open at the end of the data';
    const what = o.status === 'win' ? 'Target hit' : o.status === 'loss' ? 'Stopped out' : 'Timed out';
    return `${what} ${fmtTime(o.closedT, true)} · ${fmtR(o.r)}`;
  }
}
