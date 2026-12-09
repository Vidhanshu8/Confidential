import { ChangeDetectionStrategy, Component, inject } from '@angular/core';
import { toSignal } from '@angular/core/rxjs-interop';
import { NavigationEnd, Router, RouterLink, RouterLinkActive, RouterOutlet } from '@angular/router';
import { filter, map } from 'rxjs';
import { RiskBanner } from './components/risk-banner';
import { AuthService } from './auth/auth';

@Component({
  selector: 'app-root',
  imports: [RouterOutlet, RouterLink, RouterLinkActive, RiskBanner],
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    @if (onLogin()) {
      <main><router-outlet /></main>
    } @else {
    <header>
      <a routerLink="/" class="brand"><span class="logo">▲▼</span> Trade Signal Assistant</a>
      <div class="modes" role="tablist">
        <a routerLink="/" role="tab" [class.on]="!investing()" [attr.aria-selected]="!investing()">Trading</a>
        <a routerLink="/invest" role="tab" [class.on]="investing()" [attr.aria-selected]="investing()">Investing</a>
      </div>
      <nav>
        @if (investing()) {
          <a routerLink="/invest" routerLinkActive="on" [routerLinkActiveOptions]="{ exact: true }">Stocks</a>
          <a routerLink="/invest/portfolio" routerLinkActive="on">Portfolio</a>
        } @else {
          <a routerLink="/" routerLinkActive="on" [routerLinkActiveOptions]="{ exact: true }">Instruments</a>
          <a routerLink="/scanner" routerLinkActive="on">Scanner</a>
          <a routerLink="/markets" routerLinkActive="on">Markets</a>
          <a routerLink="/calendar" routerLinkActive="on">Calendar</a>
          <a routerLink="/practice" routerLinkActive="on">Practice</a>
          <a routerLink="/options" routerLinkActive="on">Options (India)</a>
          <a routerLink="/live-test" routerLinkActive="on">Live test</a>
          <a routerLink="/lab" routerLinkActive="on">Lab</a>
          <a routerLink="/journal" routerLinkActive="on">Journal</a>
          <a routerLink="/account" routerLinkActive="on">Account &amp; Risk</a>
          <a routerLink="/settings" routerLinkActive="on">Settings</a>
        }
      </nav>
      @if (auth.status()?.enabled && auth.status()?.authenticated) {
        <button class="btn out" (click)="signOut()" [title]="'Signed in as ' + auth.status()?.user">Sign out</button>
      }
    </header>
    @if (!investing()) {
      <app-risk-banner />
    }
    <main>
      <router-outlet />
    </main>
    <footer>Analysis and suggestions only, not financial advice. This app never places trades or orders. No setup or stock is certain: size every position so being wrong is affordable.</footer>
    }
  `,
  styles: `
    header { display: flex; flex-wrap: wrap; align-items: center; gap: 20px; padding: 10px 24px; background: var(--surface-2); border-bottom: 1px solid var(--border); position: sticky; top: 0; z-index: 10; }
    .brand { font-weight: 700; color: var(--text-primary); text-decoration: none; }
    .logo { color: var(--accent); letter-spacing: -2px; margin-right: 6px; }
    .modes { display: flex; background: var(--surface-1); border: 1px solid var(--border-strong); border-radius: 8px; padding: 2px; }
    .modes a { color: var(--text-secondary); text-decoration: none; padding: 5px 14px; border-radius: 6px; font-weight: 600; font-size: 13px; }
    .modes a.on { background: var(--accent); color: #fff; }
    nav { display: flex; gap: 4px; flex-wrap: wrap; }
    nav a { color: var(--text-secondary); text-decoration: none; padding: 6px 10px; border-radius: 6px; }
    nav a.on, nav a:hover { color: var(--text-primary); background: var(--surface-3); }
    main { max-width: 1240px; margin: 0 auto; padding: 20px 24px 40px; }
    .out { margin-left: auto; padding: 5px 12px; font-size: 13px; }
    footer { text-align: center; color: var(--text-tertiary); font-size: 12px; padding: 16px; border-top: 1px solid var(--border); }
  `,
})
export class App {
  private router = inject(Router);
  auth = inject(AuthService);
  private url = toSignal(
    this.router.events.pipe(filter((e) => e instanceof NavigationEnd), map((e) => (e as NavigationEnd).urlAfterRedirects)),
    { initialValue: location.pathname },
  );
  onLogin = () => this.url().startsWith('/login');

  async signOut() {
    await this.auth.logout();
    await this.router.navigate(['/login']);
  }
  investing = toSignal(
    this.router.events.pipe(
      filter((e) => e instanceof NavigationEnd),
      map((e) => (e as NavigationEnd).urlAfterRedirects.startsWith('/invest')),
    ),
    { initialValue: location.pathname.startsWith('/invest') },
  );
}
