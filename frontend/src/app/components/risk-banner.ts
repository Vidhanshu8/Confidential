import { ChangeDetectionStrategy, Component, DestroyRef, inject, signal } from '@angular/core';
import { RouterLink } from '@angular/router';
import { Api } from '../api';
import { fmtMoney } from '../format';
import { Desk } from '../models';

/** Always-visible risk desk status: are you allowed to trade right now? */
@Component({
  selector: 'app-risk-banner',
  imports: [RouterLink],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (desk(); as d) {
      <a class="banner" [class]="'banner ' + d.level" routerLink="/account" [title]="d.reasons.join('\\n')">
        <b>{{ d.level === 'green' ? '● Clear to trade' : d.level === 'amber' ? '▲ Trade with caution' : '■ Stop: no new trades' }}</b>
        <span>Today {{ fmtMoney(d.todayPnl) }} · {{ d.todayTrades }} trades · open risk {{ d.openRiskPct.toFixed(1) }}%
          · risk/trade {{ d.effectiveRiskPct.toFixed(2) }}%</span>
        @if (d.reasons.length) {
          <span class="why">{{ d.reasons[0] }}</span>
        }
      </a>
    }
  `,
  styles: `
    .banner { display: flex; gap: 14px; align-items: center; padding: 6px 24px; font-size: 12px; text-decoration: none; color: var(--text-primary); flex-wrap: wrap; }
    .banner span { color: var(--text-secondary); }
    .banner .why { color: var(--text-primary); }
    .green { background: rgba(10, 172, 35, .10); border-bottom: 1px solid rgba(10, 172, 35, .4); }
    .green b { color: var(--good-text); }
    .amber { background: rgba(251, 179, 21, .10); border-bottom: 1px solid rgba(251, 179, 21, .5); }
    .amber b { color: var(--warning); }
    .red { background: rgba(220, 60, 61, .14); border-bottom: 1px solid var(--critical); }
    .red b { color: var(--critical-text); }
  `,
})
export class RiskBanner {
  private api = inject(Api);
  desk = signal<Desk | null>(null);
  protected readonly fmtMoney = fmtMoney;

  constructor() {
    const load = () => this.api.risk().then((d) => this.desk.set(d), () => this.desk.set(null));
    load();
    const id = setInterval(load, 15000);
    inject(DestroyRef).onDestroy(() => clearInterval(id));
  }
}
