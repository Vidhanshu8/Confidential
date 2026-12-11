export type Action = 'STRONG BUY' | 'BUY' | 'HOLD' | 'SELL' | 'STRONG SELL' | 'WAIT';

export interface Instrument {
  id: number;
  key: string;
  label: string;
  host: string;
  url: string | null;
  candle_sec: number;
  last_price: number | null;
  last_action: Action | null;
  last_score: number | null;
  created_at: number;
  updated_at: number;
  candle_count?: number;
  plan_verdict?: Verdict | null;
  plan_direction?: Direction | null;
  plan_score?: number | null;
}

export interface Reason {
  pts: number;
  text: string;
}

export interface Analysis {
  have: number;
  need: number;
  ready: boolean;
  price: number | null;
  score: number;
  reasons: Reason[];
  action: Action;
  stop: number | null;
  target: number | null;
  indicators: Partial<Record<'emaFast' | 'emaSlow' | 'rsi' | 'macdHist' | 'bbUpper' | 'bbLower' | 'atr', number | null>>;
}

export type Num = number | null;

export interface Series {
  t: number[];
  o: number[];
  h: number[];
  l: number[];
  c: number[];
  emaFast: Num[];
  emaSlow: Num[];
  rsi: Num[];
  macd: Num[];
  macdSignal: Num[];
  macdHist: Num[];
  bbMid: Num[];
  bbUpper: Num[];
  bbLower: Num[];
  atr: Num[];
  action: Action[];
  v: Num[];
  relVol: Num[];
}

export interface Settings {
  emaFast: number;
  emaSlow: number;
  rsiPeriod: number;
  rsiLow: number;
  rsiHigh: number;
}

export interface InstrumentDetail {
  instrument: Instrument & { spec: InstrumentSpec };
  analysis: Analysis;
  plan: Plan | null;
  orderbook: OrderBookMetrics | null;
  series: Series;
  settings: Settings;
  totalCandles: number;
  feed?: { error?: string | null; last?: number } | null;
}

export interface SignalRow {
  id: number;
  t: number;
  action: Action;
  score: number;
  price: number;
  stop: number | null;
  target: number | null;
  reasons: Reason[];
}

export interface Trade {
  entryT: number;
  entry: number;
  entryAction: Action;
  stop: number | null;
  target: number | null;
  exitT?: number;
  exit?: number;
  exitReason?: string;
  mark?: number;
  returnPct: number;
}

export interface BacktestResult {
  candles: number;
  trades: Trade[];
  openTrade: Trade | null;
  stats: {
    trades: number;
    winRatePct: number | null;
    totalReturnPct: number;
    maxDrawdownPct: number;
    avgTradePct: number | null;
    buyHoldPct: number | null;
  };
}

// ---------- v2: deep analysis, risk, journals ----------
export type Verdict = 'TAKE' | 'CONSIDER' | 'NO TRADE' | 'WAIT';
export type Direction = 'LONG' | 'SHORT';

export interface PlanCheck {
  key: string;
  label: string;
  ok: boolean | null; // null = not available (no data)
  weight: number;
  detail: string;
}

export interface MtfRow {
  tf: number;
  label: string;
  candles: number;
  enough: boolean;
  bias: 'bull' | 'bear' | 'neutral';
  strength: 'strong' | 'weak' | null;
  structure: 'bull' | 'bear' | null;
  emaTrend: 'bull' | 'bear' | null;
  lastEvent: string | null;
  rsi: number | null;
  relVol: number | null;
  zone: 'premium' | 'discount' | null;
}

export interface Zone {
  t: number;
  dir: 'bull' | 'bear';
  lo: number;
  hi: number;
  event?: string;
  tested?: number;
}

export interface SmcOverlay {
  trend: 'bull' | 'bear' | null;
  events: { t: number; type: 'BOS' | 'CHoCH'; dir: 'bull' | 'bear'; level: number; fromT: number }[];
  orderBlocks: Zone[];
  fvgs: Zone[];
  sweeps: { t: number; dir: 'bull' | 'bear'; level: number; text: string }[];
  bsl: number[];
  ssl: number[];
  equalHighs: number[];
  equalLows: number[];
  range: { high: number; low: number; eq: number; zone: string; pos: number; oteLong: [number, number]; oteShort: [number, number] } | null;
  /** Order blocks price closed through: they flip sides. */
  breakers?: Zone[];
  /** FVGs price closed through: they flip sides. */
  ifvgs?: Zone[];
  /** Balanced price ranges: overlap of a bullish and a bearish FVG. */
  bprs?: Zone[];
  /** Breaker + FVG overlap. */
  unicorns?: Zone[];
}

export interface Plan {
  verdict: Verdict;
  direction: Direction | null;
  score: number;
  headline: string;
  checks: PlanCheck[];
  warnings: string[];
  blockers: string[];
  management: string[];
  entry: number | null;
  limitEntry: number | null;
  stop: number | null;
  tp1: number | null;
  tp2: number | null;
  target: number | null;
  rr1: number | null;
  rr2: number | null;
  rr: number | null;
  mtf: MtfRow[];
  killZone: string | null;
  regime: { er: number | null; state: string; atrPct: number | null; vol: string } | null;
  smc: SmcOverlay;
  t: number | null;
  news?: NewsContext;
  keyLevels?: KeyLevel[];
  ict?: IctLevels | null;
  flow?: OrderFlow | null;
  context?: { assets: string[]; cot: CotRow[]; riskRegime: string | null; warnings: string[]; cotT: number | null };
  costs?: { feePct: number; slipPct: number; costR: number; netRR: number | null } | null;
  rawVerdict?: Verdict;
  evidence?: PlanEvidence | null;
  headwinds?: string[];
  adaptive?: { variant: string; configured: string; reason: string | null; since: number | null };
  planSec?: number;
  engine?: 'topdown' | 'classic';
  stage?: 'data' | 'bias' | 'levels' | 'confirm' | 'entry' | 'ready';
  roles?: PlanRole[];
  exitRules?: { invalidation: number | null; atrEntry: number; entrySec: number; confirmSec: number; structure: number } | null;
  lock?: { status: 'confirming' | 'new' | 'active' | 'stopped' | 'stopped-valid' | 'hunted' | 'target' | 'closed' | 'invalidated' | 'expired' | 'exit'; have?: number; need?: number;
    candles?: number; maxAge?: number; progressR?: number; reason?: string; direction?: Direction; since?: number; tp1Hit?: boolean } | null;
  fresh?: { verdict: Verdict; direction: Direction | null; score: number; headline: string } | null;
  stopPlan?: { stop: number; structure: number; buffer: number; avoided: string[]; roundStep: number } | null;
  guards?: PlanGuards | null;
  spread?: { currentPct: number | null; normalPct: number | null; ratio: number | null; source: string; samples: number; error?: string } | null;
}
export interface PlanGuards {
  kind: 'crypto' | 'india_stock' | 'india_index' | 'fx' | 'other';
  spike: { t: number; z: number; rangeAtr: number; barsAgo: number; up: boolean; news: boolean } | null;
  wick: { t: number; wickAtr: number; side: string; barsAgo: number; news: boolean } | null;
  liquidity: { flatShare: number; turnover: number | null; minTurnover: number | null; thin: boolean };
  gaps: { count: number; p90: number; max: number; p90Pct: number; maxPct: number } | null;
  circuit: { movePct: number; prevClose: number; band: number; toBandPct: number; near: boolean; at: boolean } | null;
}
export interface PlanEvidence { band: string; source: string | null; trades: number; net: boolean; winRatePct: number | null;
  avgR: number | null; needed?: number }

export interface KeyLevel { key: string; label: string; price: number; t: number | null }
export interface IctLevels {
  asian: { high: number; low: number; complete: boolean; t: number } | null;
  midnightOpen: number | null; dailyOpen: number | null; londonOpen: number | null;
  pdh: number | null; pdl: number | null; pwh: number | null; pwl: number | null;
  london?: { high: number; low: number; complete: boolean; t: number } | null;
  ndog?: { lo: number; hi: number; ce: number; t: number } | null;
  nwog?: { lo: number; hi: number; ce: number; t: number } | null;
}
export interface Wall { price: number; qty: number; x: number; ageS?: number; persistent?: boolean }
export interface SpoofInfo { pulledBid: number; pulledAsk: number; pulled: { side: 'bid' | 'ask'; price: number; qty: number; t: number }[];
  historyS: number; windowS: number }
export interface OrderFlow {
  available?: boolean;
  reason?: string;
  source?: string;
  symbol?: string;
  error?: string | null;
  futuresError?: string;
  t?: number;
  book?: { bestBid: number; bestAsk: number; mid: number; spreadPct: number | null; bidQty: number; askQty: number; imbalance: number;
    bandPct: number; depthLevels: number; bidWalls: Wall[]; askWalls: Wall[]; spoof?: SpoofInfo; imbalanceReal?: number | null } | null;
  cvd?: { slope: number; divergence: 'bullish' | 'bearish' | null; bars: number; barSec: number; netPct: number | null;
    series?: { t: number; c: number; delta: number; cvd: number }[] } | null;
  funding?: { rate: number; nextT: number | null } | null;
  openInterest?: { value: number; valueUsd?: number | null; changePct: number | null; windowMin: number } | null;
}
export interface MarketRow { key: string; symbol: string; name: string; last: number; change1dPct: number | null; change5dPct: number | null;
  sma20: number; trend: 'up' | 'down' | 'flat'; t: number; spark: number[] }
export interface CotRow { asset: string; market: string; date: string; long: number; short: number; net: number; change: number;
  netPctOI: number | null; index: number; weeks: number; history: { date: string; net: number }[]; sign?: number }
export interface MarketContext { markets: MarketRow[]; cot: Record<string, CotRow>; marketsT: number | null; cotT: number | null;
  error: string | null; enabled: boolean; refreshing: boolean }
export interface InstrumentContext { assets: string[]; cot: CotRow[]; markets: MarketRow[]; warnings: string[]; riskRegime: string | null;
  marketsT: number | null; cotT: number | null; error: string | null }

export interface ReactionStat { avgAbsMove: number; avgRange: number; maxRange: number; upPct: number }
export interface ReactionGroup { currency: string; title: string; count: number; lastT: number; surpriseAgreementPct?: number;
  surpriseSamples?: number; [h: string]: ReactionStat | string | number | undefined }
export interface NewsReaction { byEvent: ReactionGroup[]; recent: Record<string, unknown>[]; horizons: string[]; measured?: number;
  note?: string | null; currencies: string[]; upcoming: (CalendarEvent & { typical: ReactionGroup | null })[]; actualsNote?: string }

export interface ExposureRow { asset: string; net: number; gross: number; netPct: number | null; grossPct: number | null;
  trades: { id: number | string; label: string; side: 'long' | 'short' }[] }
export interface TiltStatus { score: number; level: 'none' | 'mild' | 'high'; lockUntil: number | null;
  recent: { id: number; label: string; t: number; flags: string[] }[] }

export interface Job<T = unknown> { id: string; kind: string; state: 'running' | 'done' | 'error'; done: number; total: number;
  message: string; startedT: number; finishedT: number | null; result: T | null; error: string | null; meta: Record<string, unknown> }
export interface SimStats { trades: number; winRatePct: number | null; avgR: number | null; totalR: number; profitFactor: number | null; maxDrawdownR: number }
export interface StopStudy {
  buffers: Record<string, SimStats>; current: number; best?: number; recommend: number | null; reason: string;
  folds: { fold: number; buffer: number; picked: SimStats; current: SimStats }[];
  outOfSample: { picked: SimStats; current: SimStats } | null;
}
export interface ValidationResult {
  folds: { fold: number; trainCandidates: number; testCandidates: number; weights: Record<string, number>; default: SimStats; tuned: SimStats }[];
  outOfSample: { current: SimStats; tuned: SimStats; currentGross: SimStats };
  tunedWeights: Record<string, number>; currentWeights: Record<string, number>; recommendApply: boolean; recommendReason?: string;
  calibration: { band: string; candidates: number; winRatePct: number | null; avgRGross: number | null; avgRNet: number | null }[];
  checkEdges: { key: string; passed: number; failed: number; avgRPassed: number | null; avgRFailed: number | null; edge: number | null }[];
  candidates: number; perInstrument: { instrument: string; id: number; candidates: number; feePct: number; avgCostR?: number | null;
    current: SimStats; stopBufferAtr?: number; stopStudy?: StopStudy }[];
  settings: { evals: number; step: number; slippagePct: number; folds: number; tuneStops?: boolean; exits?: 'target' | 'managed' }; t: number; liveJournal: ModelStats;
}

export interface Watchlist { id: string; name: string; source: string; sec: number; days: number; feePct?: number | null; symbols: string[] }
export interface ScanRow { symbol: string; name?: string; source?: string; sec?: number; verdict?: Verdict; direction?: Direction | null; score?: number;
  headline?: string; entry?: number | null; limitEntry?: number | null; stop?: number | null; target?: number | null; rr?: number | null; costR?: number | null;
  killZone?: string | null; regime?: string; blockers?: string[]; warnings?: string[]; price?: number; t?: number; newsBlackout?: string[];
  htf?: string | null; error?: string }
export interface ScanResult { watchlist: Pick<Watchlist, 'id' | 'name' | 'source' | 'sec'>; setups: ScanRow[]; others: ScanRow[]; errors: ScanRow[]; scanned: number; t: number }

export interface Candle { t: number; o: number; h: number; l: number; c: number; v?: number | null }
export interface PracticeScore { rounds: number; agreementPct: number | null; userR: number; engineR: number; userTrades: number; userWins: number;
  engineTrades: number; engineWins: number }
export interface PracticeView { session: { id: string; instrumentId: number; i: number; answered: boolean }; label: string; candleSec: number;
  candles: Candle[]; remaining: number; score: PracticeScore;
  rounds: { t: number; choice: string; engineAction: string; engineScore: number; agree: boolean; userR: number; engineR: number }[] }
export interface Outcome { status: 'win' | 'loss' | 'expired'; closedT: number; exit: number; r: number }
export interface PracticeReveal { plan: Plan; price: number; t: number; agree: boolean; forward: Candle[]; score: PracticeScore;
  engine: { action: string; verdict: Verdict; score: number; outcome: Outcome | null; r: number };
  user: { choice: string; stop: number | null; target: number | null; outcome: Outcome | null; r: number } }

export interface GroupStat { name: string; trades: number; winRatePct: number; pnl: number; avgR: number | null; totalR: number; profitFactor: number | null }
export interface WeeklyReview { weekStart: number; weekEnd: number; overall: Omit<GroupStat, 'name'> | null; previousWeek: Omit<GroupStat, 'name'> | null;
  bySetup: GroupStat[]; bySession: GroupStat[]; byInstrument: GroupStat[]; byEmotion: GroupStat[]; byDirection: GroupStat[]; byWeekday: GroupStat[];
  ruleBreaks: { id: number; label: string; t: number; r: number | null; pnl: number | null; breaks: string[] }[]; breakCounts: Record<string, number>;
  cleanTrades: Omit<GroupStat, 'name'> | null; tradesWithBreaks: Omit<GroupStat, 'name'> | null; best: UserTrade | null; worst: UserTrade | null;
  model: ModelStats; summary: string[] }

export interface PeerCompare { symbol: string; industry?: string | null; sector?: string | null; note?: string;
  peers: ({ symbol: string; name: string; industry: string | null; marketCap: number | null } & Record<string, number | string | null>)[];
  medians: Record<string, number | null>; compare: { key: string; label: string; value: number | null; median: number | null; verdict: string | null; peers: number }[];
  errors: string[] }
export interface QuarterRow { date: string; revenue: number; operatingIncome: number | null; netIncome: number | null; eps: number | null;
  opMarginPct: number | null; netMarginPct: number | null; revYoYPct: number | null; niYoYPct: number | null; revQoQPct: number | null }
export interface Quarterly { symbol: string; quarters: QuarterRow[]; notes: string[]; currency: string | null }
export interface Ownership { insiderPct: number | null; institutionPct: number | null; insiderLabel: string;
  manual: { promoterPct?: number | null; promoterPctPrev?: number | null; pledgePct?: number | null }; flags: string[]; pledgeNote: string | null }
export interface DcfGrid { growthsPct: number[]; rows: { discountRatePct: number; cells: { growthPct: number; value: number | null; upsidePct: number | null }[] }[];
  basePct: { discount: number; growth: number } }

export interface PortfolioSettings { baseCurrency: string; maxPositionPct: number; maxSectorPct: number; minPositions: number }
export interface Holding { symbol: string; name: string; qty: number; avgPrice: number; price: number | null; currency: string; fx: number | null;
  sector: string; value: number | null; valueBase: number | null; cost: number; pnlPct: number | null; targetPct: number | null; verdict: string | null;
  valuation: string | null; upside: number | null; weightPct: number | null; incomeBase: number | null;
  dividend: { history: { t: number; amount: number }[]; trailing12m: number | null; rate: number | null; exDate: number | null; payMonths: number[]; payoutRatio: number | null } | null }
export interface Portfolio { settings: PortfolioSettings; holdings: Holding[]; totalBase: number; costBase: number;
  sectors: { sector: string; weightPct: number }[]; concentration: { top1Pct: number | null; top3Pct: number | null; effectivePositions: number | null };
  hints: { symbol: string | null; kind: string; text: string }[];
  dividendCalendar: { symbol: string; t?: number; month?: number; kind: string; amount?: number | null }[]; annualIncomeBase: number; errors: string[] }

export interface LiveCandle {
  candle: { t: number; o: number; h: number; l: number; c: number; v?: number | null } | null;
  source: string | null;
  ageMs: number | null;
  live: boolean;
  error: string | null;
}

export type Impact = 'High' | 'Medium' | 'Low' | 'Holiday';

export interface CalendarEvent {
  t: number;
  title: string;
  currency: string;
  impact: Impact;
  forecast: string | null;
  previous: string | null;
  actual: string | null;
  id?: number;
  source?: string;
  manual?: boolean;
}

export interface CalendarStatus {
  source: string;
  url: string;
  fetched: number | null;
  error: string | null;
  count: number;
  currencies: string[];
}

export interface NewsContext {
  currencies: string[];
  why: string;
  blackout: CalendarEvent[];
  upcoming: CalendarEvent[];
  beforeMin: number;
  afterMin: number;
  calendar: CalendarStatus;
}

export interface HistorySource {
  id: 'yahoo' | 'mt5' | 'oanda' | 'binance' | 'bybit' | 'okx' | 'coinbase' | 'kraken' | 'upstox' | 'dhan';
  name: string;
  enabled: boolean;
  note: string | null;
  example: string;
  intervals: number[];
  maxDays: Record<string, number>;
}

export interface FundSource {
  id: 'yfinance' | 'sec' | 'screener';
  name: string;
  enabled: boolean;
  note: string;
}

export interface ProviderStatus {
  enabled: boolean;
  name: string | null;
  note: string;
  sources?: FundSource[];
}

export interface OrderBookMetrics {
  bestBid: number;
  bestAsk: number;
  mid: number;
  spread: number;
  spreadPct: number | null;
  bidQty: number;
  askQty: number;
  imbalance: number;
  avgImbalance: number | null;
  levels: number;
  bidWalls: { price: number; qty: number; x: number }[];
  askWalls: { price: number; qty: number; x: number }[];
  bids: [number, number][];
  asks: [number, number][];
  t: number;
  snapshots: number;
}

export interface InstrumentSpec {
  assetClass: 'stock' | 'futures' | 'options' | 'forex' | 'crypto' | 'index' | 'other';
  lotSize: number;
  multiplier: number;
  minQty: number | null;
  feePct: number | null;
  /** Calendar currencies that move this instrument; null = auto-detect from the symbol. */
  newsCurrencies?: string[] | null;
  /** Stop buffer in ATRs for this instrument; null = account default. */
  stopBufferAtr?: number | null;
  /** Set when the instrument was loaded from a data source; drives the live feed. */
  feed?: { source: string; symbol: string } | null;
  autoUpdate?: boolean;
}

export interface Account {
  balance: number;
  currency: string;
  riskAppetite: 'conservative' | 'moderate' | 'aggressive' | 'custom';
  riskPct: number;
  maxDailyLossPct: number;
  maxOpenTrades: number;
  minRR: number;
  monthlyTargetPct: number;
  expectedWinRatePct: number;
  tradesPerMonth: number;
  leverage: number;
  maxPositionPct: number;
  feePct: number;
  maxTradesPerDay: number;
  cooldownAfterLosses: number;
  cooldownMinutes: number;
  maxOpenRiskPct: number;
  maxCurrencyRiskPct: number;
  revengeMinutes: number;
  sizeUpAfterLossX: number;
  overtradeCount: number;
  overtradeWindowMin: number;
  tiltLockMinutes: number;
  stopBufferAtr: number;
  spikeGuard: boolean;
  minTurnoverUsd: number;
  minTurnoverInr: number;
  maxSpreadX: number;
  forwardTest: boolean;
  exitStyle: 'managed' | 'target';
  adaptive: boolean;
  planMinTfSec: number;
  confirmCandles: number;
  engine: 'topdown' | 'classic';
  tfBias: number;
  tfBiasIndia?: number;
  tfLevelsIndia?: number;
  tfConfirmIndia?: number;
  tfEntryIndia?: number;
  indiaIntraday?: boolean;
  tgInvest?: boolean;
  indiaFromMin?: number;
  indiaToMin?: number;
  indiaExitMin?: number;
  tfLevels: number;
  tfConfirm: number;
  tfEntry: number;
  topdownStop: 'swing' | 'structure';
  indiaEntry?: 'market' | 'range';
  optionsIntraday?: boolean;
  nseWatch?: boolean;
  marketWatch?: boolean;
  tgEnabled?: boolean;
  tgChart?: boolean;
  tgIndia?: boolean;
  tgConsider?: boolean;
  tgExits?: boolean;
  drawdownThrottle1Pct: number;
  drawdownThrottle2Pct: number;
  newsGate: boolean;
  newsBeforeMin: number;
  newsAfterMin: number;
  peakBalance?: number;
}

export interface AccountResponse {
  account: Account;
  presets: Record<string, Partial<Account>>;
  emotions: Record<string, string>;
  accounts?: { currency: string; balance: number; peakBalance?: number; leverage?: number; riskPct?: number }[];
}

export interface Desk {
  canTrade: boolean;
  level: 'green' | 'amber' | 'red';
  reasons: string[];
  riskMultiplier: number;
  effectiveRiskPct: number;
  todayPnl: number;
  todayTrades: number;
  dailyLossLimit: number;
  remainingDailyLoss: number;
  consecutiveLosses: number;
  cooldownUntil: number | null;
  openTrades: number;
  openRisk: number;
  openRiskPct: number;
  drawdownPct: number;
  peakBalance: number;
  exposure?: ExposureRow[];
  tilt?: TiltStatus;
}

export interface Outlook {
  winRateUsedPct: number;
  winRateSource: string;
  breakevenWinRatePct: number;
  expectancyR: number;
  expectedMonthlyPct: number;
  tradesNeededForTarget: number | null;
  likelyLosingStreak: number | null;
  drawdownAfterStreakPct: number | null;
  dailyLossLimit: number;
  riskPerTrade: number;
  notes: string[];
}

export interface SizeResult {
  ok: boolean;
  error?: string;
  qty?: number;
  lots?: number;
  lotSize?: number;
  notional?: number;
  marginRequired?: number;
  riskAmount?: number;
  riskPctActual?: number;
  targets?: { target: number; profit: number; rr: number | null }[];
  breakevenWinRatePct?: number | null;
  warnings?: string[];
  allowed: boolean;
  blockers: string[];
  notes: string[];
  riskPctUsed: number;
  desk: Desk;
  news: NewsContext | null;
}

export interface UserTrade {
  id: number;
  instrument_id: number | null;
  label: string;
  direction: Direction;
  opened_t: number;
  entry: number;
  stop: number;
  target: number | null;
  qty: number;
  risk_amount: number | null;
  plan_score: number | null;
  plan_verdict: string | null;
  emotion_before: string | null;
  confidence: number | null;
  followed_plan: number | null;
  setup: string | null;
  notes: string | null;
  status: 'open' | 'closed';
  closed_t: number | null;
  exit: number | null;
  pnl: number | null;
  r: number | null;
  fees: number | null;
  emotion_after: string | null;
  mistakes: string[];
  lessons: string | null;
}

export interface Agg {
  trades: number;
  winRatePct: number;
  pnl: number;
  avgR: number | null;
  profitFactor: number | null;
}

export interface TraderStats {
  overall: Agg | null;
  byEmotion: Record<string, Agg>;
  followedPlan: Agg | null;
  brokePlan: Agg | null;
  disciplinePct: number | null;
  mistakes: Record<string, number>;
  equityCurve: { t: number; equity: number }[];
  insights: string[];
}

export interface ModelStats {
  trades: number;
  open: number;
  winRatePct: number | null;
  avgR: number | null;
  totalR: number;
  maxDrawdownR: number;
  byScore: Record<string, { trades: number; winRatePct: number; avgR: number }>;
}

export interface PlanRow {
  id?: number;
  label?: string;
  t: number;
  direction: Direction;
  verdict: string;
  score: number;
  entry: number;
  stop: number;
  target: number;
  rr: number | null;
  status: 'open' | 'win' | 'loss' | 'expired';
  closed_t?: number | null;
  closedT?: number;
  exit?: number | null;
  r?: number | null;
}

// ---------- investing ----------
export interface StockRow {
  symbol: string;
  name: string;
  currency: string | null;
  sector: string | null;
  price: number;
  source: string;
  verdict: string | null;
  quality: number | null;
  valuation: string | null;
  upside: number | null;
  updated_at: number;
}

export interface FundCheck {
  group: string;
  label: string;
  ok: boolean | null;
  weight: number;
  detail: string;
}

export interface FundYear {
  year: number;
  revenue: number;
  netIncome: number;
  eps: number | null;
  fcf: number | null;
  netMarginPct: number;
  opMarginPct: number | null;
  roePct: number | null;
  rocePct: number | null;
  debtToEquity: number | null;
  currentRatio: number | null;
  interestCover: number | null;
  cashConversion: number | null;
  shares: number;
}

export interface FundAnalysis {
  verdict: 'INVEST' | 'ACCUMULATE' | 'WATCHLIST' | 'HOLD / WATCH' | 'AVOID';
  action: string;
  qualityScore: number;
  valuation: 'UNDERVALUED' | 'FAIR' | 'OVERVALUED' | 'UNKNOWN';
  checks: FundCheck[];
  redFlags: string[];
  years: FundYear[];
  growth: { revenueCagrPct: number | null; epsCagrPct: number | null; shareCagrPct: number | null; years: number };
  ratios: {
    pe: number | null; pb: number | null; peg: number | null; fcfYieldPct: number | null; earningsYieldPct: number | null;
    marketCap: number; avgRoePct: number | null; avgRocePct: number | null; debtToEquity: number | null;
    currentRatio: number | null; interestCover: number | null; altmanZ: number | null;
    piotroski: { score: number; tests: Record<string, boolean> } | null;
  };
  value: {
    price: number; intrinsic: number | null; buyBelow: number | null; upsidePct: number | null;
    dcf: { perShare: number; terminalSharePct: number; growthUsedPct: number } | null;
    dcfGrid?: DcfGrid | null;
    grahamFormula: number | null; grahamNumber: number | null; justifiedPb?: number | null; growthAssumedPct: number;
    assumptions: InvestSettings;
  };
  priceHistory: {
    from: number; to: number; years: number; cagrPct: number | null; maxDrawdownPct: number; volatilityPct: number | null;
    fromHighPct: number | null; above200d: boolean; ma200: number; series: { t: number; c: number }[];
  } | null;
  isFinancial: boolean;
}

export interface InvestSettings {
  discountRatePct: number;
  terminalGrowthPct: number;
  marginOfSafetyPct: number;
  riskFreePct: number;
  maxGrowthPct: number;
}

export interface StockDetail {
  stock: { symbol: string; name: string; currency: string | null; sector: string | null; price: number; source: string; updated_at: number; isFinancial: boolean; note?: string | null };
  analysis: FundAnalysis;
  timing?: InvestTiming;
  combined?: { verdict: string; action: string };
}

export interface InvestTiming {
  ok: boolean; error?: string; price: number; trend: 'up' | 'down' | 'sideways'; stage: string;
  timing: 'BUY' | 'STARTER' | 'WAIT' | 'AVOID'; why: string;
  checks: { label: string; ok: boolean | null; detail: string }[];
  ma50: number | null; ma200: number | null; w30: number | null; hi52: number; lo52: number; baseHigh: number;
  ext200: number | null; ext50: number | null;
  rs: { r6: number; b6: number; d6: number; r12: number | null; b12: number | null; d12: number | null; index: string } | null;
  zone: { lo: number; hi: number }; inZone: boolean;
  tranches: { n: number; price: number; part: string; qty?: number }[];
  thesisStop: number; thesisWhy: string; buyBelow: number | null; target: number | null; targetWhy: string | null;
  sizing?: { currency: string; balance: number; positionCap: number; maxPositionPct: number };
}

export interface FwdStats { closed: number; open: number; void: number; winRatePct: number | null; avgR: number | null; totalR: number;
  profitFactor: number | null; maxDrawdownR: number; avgCostR: number | null; since: number | null;
  losses?: number; hunted?: number; huntChecked?: number; huntedPct?: number | null; huntedOfClosedPct?: number | null;
  unfilled?: number; fillRatePct?: number | null }
export interface FwdTrade { id: number; instrument_id: number; label: string; variant: string; buffer: number; exits: 'target' | 'managed';
  plan_t: number; issued_at: number; direction: Direction; verdict: Verdict; score: number; ref_price: number; entry: number | null;
  entry_t: number | null; stop: number; tp1: number | null; tp2: number | null; target: number; status: string;
  closed_t: number | null; exit: number | null; r_gross: number | null; cost_r: number | null; r_net: number | null;
  exit_reason?: string | null; hunted?: number | null }
export interface ForwardResult {
  variants: string[]; overall: Record<string, FwdStats>; minTrades: number; enabled: boolean;
  perInstrument: { id: number; label: string; current: string; variants: Record<string, FwdStats>; recommendation: { variant: string | null; reason: string } }[];
  recent: FwdTrade[]; active: FwdTrade[]; probe?: FwdStats;
  stopStyles?: Record<string, FwdStats>; huntedOverall?: Partial<FwdStats>;
}
export interface AdaptState {
  t: number | null; enabled: boolean; baseWeights: Record<string, number>; weights: Record<string, number> | null; probeTrades?: number;
  instruments: Record<string, { active: string; configured: string; since: number; reason: string; n: number; p: number | null; label: string }>;
  weightEdges?: { key: string; passed: number; failed: number; edge: number | null; shrunk: number | null; factor: number; base: number; learned: number }[];
  calibration?: { band: string; trades: number; avgR: number | null; winRatePct: number | null }[];
  log: { t: number; instrument: string; what: string; from: string; to: string; why: string }[];
  rules?: { minSwitch: number; pSwitch: number; minProbe: number; minSide: number; priorN: number };
}

/** One rung of the top-down ladder: 4h bias, 15m levels, 5m confirmation, 1m entry. */
export interface PlanRole {
  role: 'bias' | 'levels' | 'confirm' | 'entry';
  name: string;
  tf: number;
  label: string;
  status: 'ok' | 'wait' | 'pending' | 'fail';
  detail: string;
}

/** Indian options: chart direction + option chain + theta/expiry -> the contract to trade. */
export interface OptLeg { action: 'BUY' | 'SELL'; strike: number; kind: 'CE' | 'PE'; premium: number; ltp: number; iv: number;
  delta: number; gamma: number; theta: number; vega: number; oi: number | null }
export interface OptionAnalysis {
  symbol: string; verdict: 'TRADE' | 'HOLD' | 'WAIT' | 'NO TRADE' | 'CHART ONLY' | 'SELL (walled)'; headline: string; lotSize: number; underlyingType: string;
  instrumentId: number; spot: number; tokenSet: boolean; chainError: string | null; chainSource: 'nse' | 'upstox' | null; chainTime: string | null; volumeNote: string | null;
  expiry: { t: number; date: string; weekly: boolean; dte: number }; expiries: { t: number; date: string; weekly: boolean; dte: number }[];
  plan: { verdict: Verdict; direction: Direction | null; score: number; headline: string; entry: number | null; stop: number | null;
    tp1: number | null; tp2: number | null; target: number | null; rr: number | null; roles: PlanRole[] | null; stage: string | null; warnings: string[] };
  patterns: { name: string; dir: 'bull' | 'bear' | null; status: 'forming' | 'confirmed'; level: number | null; target: number | null; tf: string; detail: string; barsAgo: number }[];
  chain: { spot: number; atmStrike: number; dte: number; pcr: number | null; pcrVolume: number | null; maxPain: number | null; callWall: number | null;
    putWall: number | null; freshCallWriting: number | null; freshPutWriting: number | null; atmIv: number | null; skew: number | null;
    straddle: number; expectedRange: [number, number]; buildUp: { ce: string | null; pe: string | null }; sentiment: string; notes: string[] } | null;
  chainRows: { strike: number; ce: OptQuote; pe: OptQuote }[] | null;
  iv: { atmIv: number | null; realisedVol: number | null; ivToRv: number | null; ivRank: number | null; state: string; historyDays: number };
  recommendation: { structure: string | null; legs: OptLeg[]; why: string[]; warnings: string[]; netPremium?: number; maxLoss?: number;
    maxProfit?: number | null; breakeven?: number; premiumStop?: number; premiumTarget?: number; premiumTp1?: number | null; thetaPerDay?: number;
    thetaPerDayLot?: number; thetaWaitPerUnit?: number; deltaNet?: number; rr?: number | null; riskPerLot?: number; lots?: number | null } | null;
  decay: { label: string; t: number; premium: number; thetaDay: number; lostSincePrev: number | null }[];
  decayFor: { strike: number; kind: string; iv: number; ivSource: string };
  expiryNotes: string[]; checks: { label: string; ok: boolean | null; detail: string; hard: boolean }[];
  fundamentals: { symbol: string; verdict: string | null; quality?: number; valuation?: string; note?: string } | null;
  indexBias?: IndexBias | null; menu?: StrikeMenu | null; flow?: OiFlow | null;
}
/** Intraday index bias (NIFTY, BANKNIFTY ...). */
export interface IndexBias {
  ok: boolean; symbol: string; live: boolean; spot: number; bias: 'BULLISH' | 'BEARISH' | 'NEUTRAL'; score: number; coverage: number;
  regime: 'walled' | 'trend' | 'unclear'; headline: string; gates: string[]; blocked: boolean; atr5: number;
  checks: { key: string; label: string; vote: number | null; weight: number; detail: string }[];
  levels: { name: string; price: number }[];
  plan: { direction: Direction; entry: number; stop: number; stopAt: string; tp1: number; tp1At: string; tp2: number; tp2At: string;
    rr1: number | null; rr2: number | null; blockedBy: { name: string; price: number } | null; kind?: string; structure?: number | null } | null;
  day: { vwapIndex: number | null; basis: number; futBuildUp: string | null; vix: number | null; gap: number | null;
    cpr: { p: number; bc: number; tc: number; widthPct: number } | null; openingRange: { h: number; l: number; complete: boolean } | null };
  rule: { biasAt: number; noNewAfter: string; exitBy: string };
  entryStyle?: 'market' | 'range';
  entrySetup?: { stage: string; note: string; range: { hi: number; lo: number; since: number; candles: number; state: string } | null; plan: IndexPlan | null };
  marketPlan?: IndexPlan | null;
  lock?: { status: string; direction?: string; kind?: string; minutes?: number; progressR?: number; tp1Hit?: boolean; pick?: string | null; reason?: string } | null;
  fresh?: { bias: string; score: number; plan: IndexPlan | null; headline: string } | null;
}
export interface IndexPlan { direction: Direction; kind?: string; entry: number; stop: number; stopAt: string; tp1: number; tp1At: string;
  tp2: number; tp2At: string; rr1: number | null; rr2: number | null; structure?: number | null }
export interface BuyCard {
  tag: 'ATM' | 'ITM'; strike: number; kind: 'CE' | 'PE'; label: string; ltp: number; bid: number | null; ask: number | null; iv: number; delta: number;
  entry: number; entryZone: [number, number]; stop: number; tp1: number; tp2: number; rr1: number; rr2: number; riskPerLot: number; lots: number | null;
  costPerLot: number; thetaPerHourLot: number; timeValue: number; oi: number | null; volume: number | null; spreadPct: number | null;
  liquid: boolean; illiquid: string | null; tp1At?: string; tp2At?: string; stopAt?: string; indexEntry?: number; indexStop?: number;
  indexTp1?: number; indexTp2?: number;
}
export interface SellSpread {
  name: string; label: string; legs: { action: 'BUY' | 'SELL'; strike: number; kind: 'CE' | 'PE'; premium: number; delta: number }[];
  credit: number; width: number; creditPerLot: number; maxLossPerLot: number; stopIndex: number; lossAtStopPerLot: number;
  decayByExitPerLot: number; rr: number | null; lots: number | null; breakeven: number; shortDelta: number; liquid: boolean; warning?: string;
}
export interface StrikeMenu {
  buy: BuyCard[]; sell: SellSpread[]; notes: string[]; step: number; preview: boolean;
  pick: { side: 'buy' | 'sell'; label: string | null; tag?: string; why: string } | null;
}
export interface OiFlow {
  ok: boolean; error?: string; warming?: string | null; bias?: 'bull' | 'bear' | 'neutral'; score?: number; reasons?: string[]; snapshots?: number;
  walled?: { walled: boolean; support: number | null; resistance: number | null; note: string; width?: number; dayMove?: number };
}
/** Live forward test of the index-options read: shadow trades graded on real premiums. */
export interface OptFwdStats { n: number; winRate?: number; avgR?: number; totalR?: number; pnlPerLot?: number;
  stopped?: number; hunted?: number; huntChecked?: number; huntedPct?: number | null; pickedOnly?: OptFwdStats }
export interface OptFwdTrade {
  id: number; symbol: string; expiry: string; side: 'buy' | 'sell'; tag: string; label: string; direction: string | null; opened_t: number;
  entry: number; risk: number; stop_idx: number | null; tp1_idx: number | null; tp2_idx: number | null; lot: number; picked: number;
  score: number | null; status: 'open' | 'closed'; closed_t: number | null; exit: number | null; exit_reason: string | null;
  half_exit: number | null; pnl_lot: number | null; r: number | null; price_source: string | null; style?: string | null; hunted?: number | null;
}
export interface OptForward {
  summary: { overall: OptFwdStats; picked: OptFwdStats; groups: Record<string, OptFwdStats>; open: number; styles?: Record<string, OptFwdStats> };
  trades: OptFwdTrade[]; running: boolean;
}
export interface OptQuote { ltp: number | null; oi: number | null; prevOi: number | null; volume: number | null; ivDec: number | null }

export interface MlGroup { trades: number; winRatePct: number | null; avgR: number | null; totalR: number; }
export interface MlRecord {
  kind: string; trained: number; minTrain: number; ready: boolean; baseWinPct: number | null;
  effects: { name: string; w: number }[]; scored: number; minEval: number; cutPct: number; skill?: number | null;
  rulesOnly: MlGroup; filterKeeps: MlGroup; filterSkips: MlGroup; verdict: string; helps?: boolean;
}

export interface TgStatus { token: boolean; chat: boolean; chatName?: string | null; fromEnv: boolean; sent: number;
  failed: number; lastError: string | null; lastSent: number | null; }

export interface NseWatch { running: boolean; enabled: boolean | null; symbols: string[]; ready: number; total: number;
  pollSec: number; listSource: string | null; errors: Record<string, string>; }

export interface MarketWatch { running: boolean; enabled: boolean | null; markets: string[];
  ready: Record<string, string>; errors: Record<string, string>; skipped: Record<string, string> }
