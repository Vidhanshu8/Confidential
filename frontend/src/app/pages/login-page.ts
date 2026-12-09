import { ChangeDetectionStrategy, Component, inject, input, signal } from '@angular/core';
import { HttpErrorResponse } from '@angular/common/http';
import { FormsModule } from '@angular/forms';
import { Router } from '@angular/router';
import { AuthService, safeNext } from '../auth/auth';

@Component({
  selector: 'app-login-page',
  imports: [FormsModule],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="wrap">
      <form class="card" (ngSubmit)="submit()" autocomplete="on">
        <h1><span class="logo">▲▼</span> Sign in</h1>
        <p class="muted">Trade Signal Assistant is private. Sign in to see your signals, trades and journal.</p>
        <label for="u">User name</label>
        <input id="u" name="username" [(ngModel)]="username" autocomplete="username" autocapitalize="none"
               spellcheck="false" required maxlength="64" autofocus />
        <label for="p">Password</label>
        <div class="pw">
          <input id="p" name="password" [type]="show() ? 'text' : 'password'" [(ngModel)]="password"
                 autocomplete="current-password" required maxlength="256" />
          <button type="button" class="btn" (click)="show.set(!show())" [attr.aria-pressed]="show()">{{ show() ? 'Hide' : 'Show' }}</button>
        </div>
        @if (error()) { <p class="err" role="alert">{{ error() }}</p> }
        <button class="btn primary" type="submit" [disabled]="busy() || !username || !password">{{ busy() ? 'Signing in…' : 'Sign in' }}</button>
        <p class="small muted">Forgot the password? It is <code>TSA_PASSWORD</code> in <code>backend/.env</code> on the server; change it there and restart the backend.</p>
      </form>
    </div>
  `,
  styles: `
    .wrap { display: flex; justify-content: center; padding-top: 8vh; }
    form { width: 100%; max-width: 380px; display: flex; flex-direction: column; gap: 6px; padding: 24px; }
    h1 { font-size: 20px; margin: 0 0 4px; }
    .logo { color: var(--accent); letter-spacing: -2px; margin-right: 6px; }
    label { font-weight: 600; font-size: 13px; margin-top: 8px; }
    input { padding: 8px 10px; }
    .pw { display: flex; gap: 6px; } .pw input { flex: 1; min-width: 0; }
    .btn.primary { margin-top: 14px; padding: 9px; }
    .err { color: var(--critical-text); margin: 6px 0 0; }
    .muted { color: var(--text-secondary); } .small { font-size: 12px; margin-top: 12px; }
  `,
})
export class LoginPage {
  private auth = inject(AuthService);
  private router = inject(Router);
  next = input<string | undefined>();
  username = '';
  password = '';
  busy = signal(false);
  error = signal('');
  show = signal(false);

  async submit() {
    if (this.busy()) return;
    this.busy.set(true);
    this.error.set('');
    try {
      await this.auth.login(this.username.trim(), this.password);
      this.password = '';
      await this.router.navigateByUrl(safeNext(this.next()));
    } catch (e) {
      const st = e instanceof HttpErrorResponse ? e.status : 0;
      const detail = e instanceof HttpErrorResponse && typeof e.error?.detail === 'string' ? e.error.detail : '';
      this.error.set(st === 401 ? 'Wrong user name or password.' : st === 429 ? detail : st === 0 ? 'The backend is not reachable.' : detail || 'Sign-in failed.');
      this.password = '';
    } finally {
      this.busy.set(false);
    }
  }
}
