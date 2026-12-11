import { HttpClient, HttpParams } from '@angular/common/http';
import { Injectable, inject } from '@angular/core';
import { firstValueFrom } from 'rxjs';
import {
  Account, AccountResponse, BacktestResult, CalendarEvent, CalendarStatus, HistorySource, LiveCandle, NewsContext, ProviderStatus, Desk, Direction, Instrument, InstrumentDetail, InstrumentSpec,
  InvestSettings, ModelStats, Outlook, PlanRow, Settings, SignalRow, SizeResult, StockDetail, StockRow, TraderStats, UserTrade,
  InstrumentContext, Job, MarketContext, NewsReaction, OrderFlow, Ownership, PeerCompare, Portfolio, PortfolioSettings,
  PracticeReveal, PracticeView, Quarterly, ScanResult, ValidationResult, Watchlist, WeeklyReview,
} from './models';

export interface SizeRequest {
  instrumentId?: number | null;
  direction: Direction;
  entry: number;
  stop: number;
  targets: (number | null)[];
  riskPct?: number | null;
  emotion?: string | null;
  confidence?: number | null;
  newsSoon?: boolean;
  planVerdict?: string | null;
}

export interface TradeOpenRequest {
  instrumentId?: number | null;
  label: string;
  direction: Direction;
  entry: number;
  stop: number;
  target?: number | null;
  qty: number;
  planScore?: number | null;
  planVerdict?: string | null;
  emotion: string;
  confidence: number;
  followedPlan: boolean;
  setup?: string | null;
  notes?: string | null;
}

export interface TradeCloseRequest {
  exit: number;
  emotionAfter?: string | null;
  mistakes: string[];
  lessons?: string | null;
  followedPlan?: boolean | null;
}

/** Talks to the Python backend. In dev, `/api` is proxied to http://localhost:8000 (see proxy.conf.json). */
@Injectable({ providedIn: 'root' })
export class Api {
  private http = inject(HttpClient);
  private base = '/api';
  private get<T>(path: string, params?: Record<string, string | number>) {
    return firstValueFrom(this.http.get<T>(this.base + path, { params: params ? new HttpParams({ fromObject: params }) : undefined }));
  }
  private send<T>(method: 'post' | 'put' | 'delete', path: string, body?: unknown) {
    const url = this.base + path;
    const req = method === 'delete' ? this.http.delete<T>(url) : this.http[method]<T>(url, body ?? {});
    return firstValueFrom(req);
  }

  health() { return this.get<{ ok: boolean }>('/health'); }
  instruments() { return this.get<Instrument[]>('/instruments'); }
  instrument(id: number, limit = 300) { return this.get<InstrumentDetail>(`/instruments/${id}`, { limit }); }
  signals(id: number, limit = 100) { return this.get<SignalRow[]>(`/instruments/${id}/signals`, { limit }); }
  backtest(id: number, feePct = 0) { return this.get<BacktestResult>(`/instruments/${id}/backtest`, { feePct }); }
  planBacktest(id: number, evals = 300, minVerdict: 'TAKE' | 'CONSIDER' = 'CONSIDER') {
    return this.get<{ trades: PlanRow[]; stats: ModelStats; evaluatedCandles: number }>(`/instruments/${id}/plan-backtest`, { evals, minVerdict });
  }
  deleteInstrument(id: number) { return this.send<{ ok: boolean }>('delete', `/instruments/${id}`); }
  saveSpec(id: number, spec: InstrumentSpec) { return this.send<InstrumentSpec>('put', `/instruments/${id}/spec`, spec); }
  importCsv(label: string, csv: string, instrumentId?: number) {
    return this.send<{ instrumentId: number; imported: number; candleSec: number; from: number; to: number }>('post', '/import', { label, csv, instrumentId });
  }

  historySources() { return this.get<HistorySource[]>('/history/sources'); }
  fetchHistory(body: { source: string; symbol: string; candleSec: number; days: number; label?: string | null; autoUpdate?: boolean }) {
    return this.send<{ instrumentId: number; imported: number; candleSec: number; days: number; from: number; to: number; name: string | null; note?: string | null }>('post', '/history/fetch', body);
  }
  calendar(impact = 'High,Medium,Low,Holiday', currencies?: string, refresh = false) {
    const p: Record<string, string> = { impact };
    if (currencies) p['currencies'] = currencies;
    if (refresh) p['refresh'] = 'true';
    return this.get<{ status: CalendarStatus; events: CalendarEvent[] }>('/calendar', p);
  }
  live(id: number) { return this.get<LiveCandle>(`/instruments/${id}/live`); }
  instrumentNews(id: number) { return this.get<NewsContext>(`/instruments/${id}/news`); }

  settings() { return this.get<Settings>('/settings'); }
  saveSettings(s: Settings) { return this.send<Settings>('put', '/settings', s); }

  account(currency?: string) { return this.get<AccountResponse>('/account' + (currency ? `?currency=${currency}` : '')); }
  saveAccount(a: Account) { return this.send<Account>('put', '/account', a); }
  resetPeak(currency?: string) { return this.send<Account>('post', '/account/reset-peak' + (currency ? `?currency=${currency}` : '')); }
  outlook(currency?: string) { return this.get<{ outlook: Outlook; modelStats: ModelStats; desk: Desk }>('/account/outlook' + (currency ? `?currency=${currency}` : '')); }
  risk() { return this.get<Desk>('/risk'); }
  size(req: SizeRequest) { return this.send<SizeResult>('post', '/position-size', req); }

  planJournal(instrumentId?: number) {
    return this.get<{ plans: PlanRow[]; stats: ModelStats }>('/journal/plans', instrumentId ? { instrumentId } : undefined);
  }
  trades() { return this.get<{ trades: UserTrade[]; stats: TraderStats; desk: Desk; emotions: string[] }>('/trades'); }
  openTrade(t: TradeOpenRequest) { return this.send<UserTrade>('post', '/trades', t); }
  closeTrade(id: number, c: TradeCloseRequest) { return this.send<UserTrade>('post', `/trades/${id}/close`, c); }
  deleteTrade(id: number) { return this.send<{ ok: boolean }>('delete', `/trades/${id}`); }

  // investing
  investProvider() { return this.get<ProviderStatus>('/invest/provider'); }
  investSettings() { return this.get<InvestSettings>('/invest/settings'); }
  saveInvestSettings(s: InvestSettings) { return this.send<InvestSettings>('put', '/invest/settings', s); }
  stocks() { return this.get<StockRow[]>('/invest/stocks'); }
  stock(sym: string) { return this.get<StockDetail>(`/invest/stocks/${encodeURIComponent(sym)}`); }
  fetchStock(sym: string, source: 'auto' | 'yfinance' | 'sec' = 'auto') {
    return this.send<StockDetail>('post', `/invest/stocks/${encodeURIComponent(sym)}/fetch?source=${source}`);
  }
  screenerStock(body: { fileBase64: string; symbol?: string | null; price?: number | null; isFinancial: boolean }) {
    return this.send<StockDetail>('post', '/invest/stocks/screener', body);
  }
  manualStock(body: { symbol: string; name?: string; currency?: string; isFinancial: boolean; price: number; financialsCsv: string; priceCsv?: string | null }) {
    return this.send<StockDetail>('post', '/invest/stocks/manual', body);
  }
  stockPeers(sym: string) { return this.get<PeerCompare>(`/invest/stocks/${encodeURIComponent(sym)}/peers`); }
  saveStockPeers(sym: string, symbols: string[]) { return this.send<PeerCompare>('put', `/invest/stocks/${encodeURIComponent(sym)}/peers`, { symbols }); }
  stockQuarterly(sym: string) { return this.get<Quarterly>(`/invest/stocks/${encodeURIComponent(sym)}/quarterly`); }
  stockOwnership(sym: string) { return this.get<Ownership>(`/invest/stocks/${encodeURIComponent(sym)}/ownership`); }
  saveStockOwnership(sym: string, body: Ownership['manual']) { return this.send<Ownership>('put', `/invest/stocks/${encodeURIComponent(sym)}/ownership`, body); }
  portfolio() { return this.get<Portfolio>('/portfolio'); }
  savePortfolioSettings(s: PortfolioSettings) { return this.send<PortfolioSettings>('put', '/portfolio/settings', s); }
  saveHolding(sym: string, h: { qty: number; avgPrice: number; currency?: string | null; sector?: string | null; targetPct?: number | null }) {
    return this.send<{ ok: boolean }>('put', `/portfolio/holdings/${encodeURIComponent(sym)}`, h);
  }
  deleteHolding(sym: string) { return this.send<{ ok: boolean }>('delete', `/portfolio/holdings/${encodeURIComponent(sym)}`); }

  // context, order flow, news reaction
  marketContext(refresh = false) { return this.get<MarketContext>('/context', refresh ? { refresh: 'true' } : undefined); }
  instrumentContext(id: number) { return this.get<InstrumentContext>(`/instruments/${id}/context`); }
  orderflow(id: number) { return this.get<OrderFlow>(`/instruments/${id}/orderflow`); }
  newsReaction(id: number) { return this.get<NewsReaction>(`/instruments/${id}/news-reaction`); }
  calendarEvents(source?: 'ff' | 'manual', days = 60) {
    return this.get<CalendarEvent[]>('/calendar/events', source ? { source, days } : { days });
  }
  addCalendarEvent(e: { t: number; currency: string; title: string; impact: string; forecast?: string | null; previous?: string | null; actual?: string | null }) {
    return this.send<{ ok: boolean }>('post', '/calendar/events', e);
  }
  deleteCalendarEvent(id: number) { return this.send<{ ok: boolean }>('delete', `/calendar/events/${id}`); }

  // validation, scanner, practice, review
  setStopBuffer(id: number, stopBufferAtr: number | null) {
    return this.send<{ stopBufferAtr: number | null }>('put', `/instruments/${id}/stop-buffer`, { stopBufferAtr });
  }
  runValidation(body: { instrumentIds: number[]; evals: number; step: number; slippagePct: number; folds: number; tuneStops?: boolean; exits?: 'target' | 'managed' }) {
    return this.send<Job<ValidationResult>>('post', '/validation/run', body);
  }
  job<T>(id: string) { return this.get<Job<T>>(`/jobs/${id}`); }
  forward(instrumentId?: number) {
    return this.get<import('./models').ForwardResult>('/forward' + (instrumentId ? `?instrumentId=${instrumentId}` : ''));
  }
  optionsForward(symbol?: string) {
    return this.get<import('./models').OptForward>('/options/forward', symbol ? { symbol } : undefined);
  }
  optionSymbols() { return this.get<{ indices: string[]; stocks: string[]; tokenSet: boolean }>('/options/symbols'); }
  options(symbol: string, expiry?: string) {
    return this.get<import('./models').OptionAnalysis>('/options/' + encodeURIComponent(symbol), expiry ? { expiry } : undefined);
  }
  nseWatch() { return this.get<import('./models').NseWatch>('/nsewatch'); }
  nseWatchSync() { return this.send<import('./models').NseWatch>('post', '/nsewatch/sync'); }
  marketWatch() { return this.get<import('./models').MarketWatch>('/marketwatch'); }
  marketWatchSync() { return this.send<import('./models').MarketWatch>('post', '/marketwatch/sync'); }
  telegram() { return this.get<import('./models').TgStatus>('/telegram'); }
  telegramLink() { return this.send<import('./models').TgStatus>('post', '/telegram/link'); }
  telegramTest() { return this.send<import('./models').TgStatus>('post', '/telegram/test'); }
  ml() { return this.get<{ chart: import('./models').MlRecord; india: import('./models').MlRecord }>('/ml'); }
  adapt(refresh = false) { return this.get<import('./models').AdaptState>('/adapt' + (refresh ? '?refresh=true' : '')); }
  resetAdapt() { return this.send<{ ok: boolean }>('delete', '/adapt'); }
  resetForward(instrumentId?: number) {
    return this.send<{ deleted: number }>('delete', '/forward' + (instrumentId ? `?instrumentId=${instrumentId}` : ''));
  }
  validationLatest() {
    return this.get<{ job: Job<ValidationResult> | null; result: ValidationResult | null; weights: Record<string, number> | null; defaults: Record<string, number> }>('/validation/latest');
  }
  saveWeights(weights: Record<string, number>) { return this.send<{ weights: Record<string, number> }>('put', '/weights', { weights }); }
  resetWeights() { return this.send<{ weights: null }>('delete', '/weights'); }
  watchlists() { return this.get<Watchlist[]>('/scanner/watchlists'); }
  saveWatchlists(w: Watchlist[]) { return this.send<Watchlist[]>('put', '/scanner/watchlists', w); }
  runScan(id: string) { return this.send<Job<ScanResult>>('post', `/scanner/run/${encodeURIComponent(id)}`); }
  scanLatest(id: string) { return this.get<{ job: Job<ScanResult> | null; result: ScanResult | null }>(`/scanner/latest/${encodeURIComponent(id)}`); }
  practiceStart(instrumentId: number) { return this.send<PracticeView>('post', '/practice/start', { instrumentId }); }
  practiceAnswer(sid: string, choice: 'LONG' | 'SHORT' | 'SKIP') { return this.send<PracticeReveal>('post', `/practice/${sid}/answer`, { choice }); }
  practiceNext(sid: string) { return this.send<PracticeView>('post', `/practice/${sid}/next`); }
  weeklyReview(weekStart?: number) { return this.get<WeeklyReview>('/review/weekly', weekStart ? { weekStart } : undefined); }

  updateStockPrice(sym: string, price: number) { return this.send<StockDetail>('put', `/invest/stocks/${encodeURIComponent(sym)}/price`, { price }); }
  deleteStock(sym: string) { return this.send<{ ok: boolean }>('delete', `/invest/stocks/${encodeURIComponent(sym)}`); }
}
