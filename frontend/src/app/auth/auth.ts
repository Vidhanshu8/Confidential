import { HttpClient, HttpErrorResponse, HttpInterceptorFn } from '@angular/common/http';
import { Injectable, inject, signal } from '@angular/core';
import { CanActivateFn, Router } from '@angular/router';
import { catchError, firstValueFrom, throwError } from 'rxjs';

export interface AuthStatus {
  enabled: boolean;
  authenticated: boolean;
  user: string | null;
  expires: number | null;
  problems: string[];
}

/** Session state. The token itself lives in an HttpOnly cookie the page can't read; this only tracks status. */
@Injectable({ providedIn: 'root' })
export class AuthService {
  private http = inject(HttpClient);
  readonly status = signal<AuthStatus | null>(null);

  async refresh(): Promise<AuthStatus> {
    try {
      const s = await firstValueFrom(this.http.get<AuthStatus>('/api/auth/status'));
      this.status.set(s);
      return s;
    } catch {
      // backend unreachable: let pages load and show their own "offline" states
      const s: AuthStatus = { enabled: false, authenticated: true, user: null, expires: null, problems: [] };
      this.status.set(null);
      return s;
    }
  }

  async login(username: string, password: string): Promise<void> {
    await firstValueFrom(this.http.post('/api/auth/login', { username, password }));
    await this.refresh();
  }

  async logout(): Promise<void> {
    try {
      await firstValueFrom(this.http.post('/api/auth/logout', {}));
    } finally {
      this.status.set({ enabled: true, authenticated: false, user: null, expires: null, problems: [] });
    }
  }

  signedOut() {
    const s = this.status();
    if (s?.enabled) this.status.set({ ...s, authenticated: false, user: null, expires: null });
  }
}

/** Only a relative path inside the app may be a return address (no //host or scheme). */
export function safeNext(next: string | null | undefined): string {
  return next && next.startsWith('/') && !next.startsWith('//') && !next.startsWith('/login') ? next : '/';
}

export const authGuard: CanActivateFn = async (_route, state) => {
  const auth = inject(AuthService);
  const router = inject(Router);
  const s = auth.status()?.authenticated ? auth.status()! : await auth.refresh();
  return !s.enabled || s.authenticated ? true : router.createUrlTree(['/login'], { queryParams: { next: state.url } });
};

/** Any 401 from the API (an expired or revoked session) sends the user to the login page. */
export const authInterceptor: HttpInterceptorFn = (req, next) => {
  const auth = inject(AuthService);
  const router = inject(Router);
  return next(req).pipe(
    catchError((e: unknown) => {
      if (e instanceof HttpErrorResponse && e.status === 401 && !req.url.startsWith('/api/auth/')) {
        auth.signedOut();
        if (!router.url.startsWith('/login')) router.navigate(['/login'], { queryParams: { next: router.url } });
      }
      return throwError(() => e);
    }),
  );
};
