import { ChangeDetectionStrategy, Component, inject, signal } from '@angular/core';
import { FormsModule } from '@angular/forms';
import { HttpErrorResponse } from '@angular/common/http';
import { Api } from '../api';
import { Settings } from '../models';

@Component({
  selector: 'app-settings-page',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="page-head"><h1>Analysis settings</h1></div>
    <div class="card form">
      <p class="muted">
        Used by the dashboard for all instruments. Saving re-scores everything. The in-page panel in the extension has its own
        copy of these settings (extension popup → Settings); keep them the same if you want both views to agree.
      </p>
      @if (s(); as v) {
        <label>EMA fast period <input type="number" min="2" max="200" [(ngModel)]="v.emaFast" /></label>
        <label>EMA slow period <input type="number" min="3" max="400" [(ngModel)]="v.emaSlow" /></label>
        <label>RSI period <input type="number" min="2" max="100" [(ngModel)]="v.rsiPeriod" /></label>
        <label>RSI oversold level <input type="number" min="1" max="99" [(ngModel)]="v.rsiLow" /></label>
        <label>RSI overbought level <input type="number" min="1" max="99" [(ngModel)]="v.rsiHigh" /></label>
        <div class="actions">
          <button class="btn primary" (click)="save(v)" [disabled]="saving()">{{ saving() ? 'Saving…' : 'Save' }}</button>
          <button class="btn" (click)="reset()">Restore defaults</button>
          @if (msg()) {
            <span [class]="ok() ? 'ok' : 'err'">{{ msg() }}</span>
          }
        </div>
      } @else {
        <p class="muted">Loading…</p>
      }
    </div>

    <div class="card">
      <h2>How signals are scored</h2>
      <table class="tbl">
        <thead><tr><th>Rule</th><th>Points</th></tr></thead>
        <tbody>
          <tr><td>Fresh EMA fast/slow crossover</td><td>±2</td></tr>
          <tr><td>EMA fast above / below slow (trend)</td><td>±1</td></tr>
          <tr><td>RSI at or below oversold / at or above overbought</td><td>+1 / −1</td></tr>
          <tr><td>MACD histogram positive &amp; rising / negative &amp; falling</td><td>+1 / −1</td></tr>
          <tr><td>Close below lower / above upper Bollinger Band (20, 2σ)</td><td>+1 / −1</td></tr>
        </tbody>
      </table>
      <p class="muted">
        Score ≥ 3 STRONG BUY · ≥ 2 BUY · ≤ −2 SELL · ≤ −3 STRONG SELL · otherwise HOLD.
        Stop-loss = 1.5 × ATR(14) from price; target = 3 × ATR (1:2 reward/risk).
      </p>
    </div>
  `,
  styles: `
    .form label { display: flex; justify-content: space-between; align-items: center; max-width: 420px; margin: 10px 0; gap: 12px; }
    .form input { width: 120px; }
    .actions { display: flex; gap: 10px; align-items: center; margin-top: 14px; }
    .ok { color: var(--good-text); } .err { color: var(--critical-text); }
  `,
})
export class SettingsPage {
  private api = inject(Api);
  s = signal<Settings | null>(null);
  saving = signal(false);
  msg = signal('');
  ok = signal(true);

  constructor() {
    this.api.settings().then((v) => this.s.set({ ...v }), () => this.fail('Cannot reach the backend.'));
  }

  reset() {
    this.s.set({ emaFast: 9, emaSlow: 21, rsiPeriod: 14, rsiLow: 30, rsiHigh: 70 });
  }

  async save(v: Settings) {
    this.saving.set(true);
    try {
      this.s.set({ ...(await this.api.saveSettings(v)) });
      this.ok.set(true);
      this.msg.set('Saved. All instruments re-scored.');
    } catch (e) {
      const detail = e instanceof HttpErrorResponse ? e.error?.detail : null;
      this.fail(Array.isArray(detail) ? detail.map((d: { msg: string }) => d.msg).join('; ') : 'Save failed.');
    } finally {
      this.saving.set(false);
    }
  }

  private fail(m: string) {
    this.ok.set(false);
    this.msg.set(m);
  }
}
