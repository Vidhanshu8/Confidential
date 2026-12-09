import { Routes } from '@angular/router';
import { authGuard } from './auth/auth';

const pages: Routes = [
  { path: '', loadComponent: () => import('./pages/overview').then((m) => m.Overview), title: 'Instruments · Trade Signals' },
  { path: 'instrument/:id', loadComponent: () => import('./pages/instrument-page').then((m) => m.InstrumentPage), title: 'Instrument · Trade Signals' },
  { path: 'account', loadComponent: () => import('./pages/account-page').then((m) => m.AccountPage), title: 'Account & Risk · Trade Signals' },
  { path: 'journal', loadComponent: () => import('./pages/journal-page').then((m) => m.JournalPage), title: 'Journal · Trade Signals' },
  { path: 'scanner', loadComponent: () => import('./pages/scanner-page').then((m) => m.ScannerPage), title: 'Scanner · Trade Signals' },
  { path: 'markets', loadComponent: () => import('./pages/markets-page').then((m) => m.MarketsPage), title: 'Markets & COT · Trade Signals' },
  { path: 'practice', loadComponent: () => import('./pages/practice-page').then((m) => m.PracticePage), title: 'Replay practice · Trade Signals' },
  { path: 'live-test', loadComponent: () => import('./pages/live-test-page').then((m) => m.LiveTestPage), title: 'Live test · Trade Signals' },
  { path: 'options', loadComponent: () => import('./pages/options-page').then((m) => m.OptionsPage), title: 'Options (India) · Trade Signals' },
  { path: 'lab', loadComponent: () => import('./pages/lab-page').then((m) => m.LabPage), title: 'Model lab · Trade Signals' },
  { path: 'invest/portfolio', loadComponent: () => import('./pages/portfolio-page').then((m) => m.PortfolioPage), title: 'Portfolio · Trade Signals' },
  { path: 'calendar', loadComponent: () => import('./pages/calendar-page').then((m) => m.CalendarPage), title: 'Economic calendar · Trade Signals' },
  { path: 'settings', loadComponent: () => import('./pages/settings-page').then((m) => m.SettingsPage), title: 'Settings · Trade Signals' },
  { path: 'invest', loadComponent: () => import('./pages/invest-list').then((m) => m.InvestList), title: 'Investing · Trade Signals' },
  { path: 'invest/:symbol', loadComponent: () => import('./pages/invest-stock').then((m) => m.InvestStock), title: 'Stock analysis · Trade Signals' },
];

/** Every page needs a session when login is on; /login itself does not. */
export const routes: Routes = [
  { path: 'login', loadComponent: () => import('./pages/login-page').then((m) => m.LoginPage), title: 'Sign in · Trade Signals' },
  ...pages.map((r) => ({ ...r, canActivate: [authGuard] })),
  { path: '**', redirectTo: '' },
];
