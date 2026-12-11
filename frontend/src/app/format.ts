import { Action } from './models';

export function fmtNum(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '–';
  const a = Math.abs(x);
  const d = a >= 100 ? 2 : a >= 20 ? 3 : a >= 1 ? 5 : 6; // 5 decimals for FX majors (1.08495), pips matter
  return x.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: d });
}

export function fmtPct(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '–';
  return (x > 0 ? '+' : '') + x.toFixed(2) + '%';
}

export function fmtTime(t: number, withDate = false): string {
  const d = new Date(t);
  return withDate
    ? d.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' })
    : d.toLocaleTimeString(undefined, { hour: '2-digit', minute: '2-digit', second: '2-digit' });
}

export function timeAgo(t: number): string {
  const s = Math.max(0, Math.round((Date.now() - t) / 1000));
  if (s < 60) return `${s}s ago`;
  if (s < 3600) return `${Math.round(s / 60)}m ago`;
  if (s < 86400) return `${Math.round(s / 3600)}h ago`;
  return `${Math.round(s / 86400)}d ago`;
}

export function candleLabel(sec: number): string {
  return sec >= 3600 ? `${sec / 3600}h` : sec >= 60 ? `${sec / 60}m` : `${sec}s`;
}

/** CSS class for an action. Colors come from the status palette and are always paired with the text label. */
export function actionClass(a: Action | null | undefined): string {
  if (!a) return 'act-wait';
  if (a.includes('BUY')) return 'act-buy';
  if (a.includes('SELL')) return 'act-sell';
  return a === 'HOLD' ? 'act-hold' : 'act-wait';
}

export function actionIcon(a: Action | null | undefined): string {
  if (!a) return '…';
  if (a.includes('BUY')) return '▲';
  if (a.includes('SELL')) return '▼';
  return a === 'HOLD' ? '■' : '…';
}

export function fmtMoney(x: number | null | undefined, currency = ''): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '–';
  const s = Math.abs(x).toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
  return `${x < 0 ? '−' : ''}${currency ? currency + ' ' : ''}${s}`;
}

export function fmtR(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '–';
  return (x > 0 ? '+' : '') + x.toFixed(2) + 'R';
}

export const EMOTION_LABELS: Record<string, string> = {
  calm: '😌 Calm', focused: '🎯 Focused', confident: '💪 Confident', anxious: '😟 Anxious', euphoric: '🤩 Euphoric',
  bored: '🥱 Bored', fomo: '🏃 FOMO', revenge: '😤 Revenge', angry: '😠 Angry', tired: '😴 Tired',
};

export const MISTAKES = [
  'Entered before confirmation', 'Chased entry (FOMO)', 'Moved stop further away', 'No stop-loss',
  'Exited too early', 'Held past target / greed', 'Oversized position', 'Traded against HTF bias',
  'Traded during news', 'Revenge trade', 'Ignored the checklist', 'Overtrading',
];

export function verdictClass(v: string | null | undefined, d?: string | null): string {
  if (v === 'TAKE') return d === 'SHORT' ? 'act-sell' : 'act-buy';
  if (v === 'CONSIDER') return 'act-consider';
  return 'act-hold';
}

export function investClass(v: string | null | undefined): string {
  if (v === 'INVEST' || v === 'ACCUMULATE' || v === 'BUY NOW' || v === 'BUY A STARTER') return 'act-buy';
  if (v === 'WATCHLIST' || v === 'GOOD BUSINESS, WAIT') return 'act-consider';
  if (v === 'AVOID' || v === 'GOOD BUSINESS, DOWNTREND') return 'act-sell';
  return 'act-hold';
}

export function fmtBig(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '–';
  const a = Math.abs(x);
  const [d, u] = a >= 1e12 ? [1e12, 'T'] : a >= 1e9 ? [1e9, 'B'] : a >= 1e6 ? [1e6, 'M'] : a >= 1e3 ? [1e3, 'K'] : [1, ''];
  return (x / d).toLocaleString(undefined, { maximumFractionDigits: 2 }) + u;
}

/** Fixed 2-decimal number (ratios, valuation figures). */
export function fmt2(x: number | null | undefined): string {
  if (x === null || x === undefined || !Number.isFinite(x)) return '–';
  return x.toLocaleString(undefined, { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

export const yearOf = (t: number) => String(new Date(t).getUTCFullYear());
