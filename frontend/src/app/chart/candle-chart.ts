import { ChangeDetectionStrategy, Component, DestroyRef, ElementRef, afterNextRender, effect, inject, input, untracked, viewChild } from '@angular/core';
import {
  CandlestickSeries,
  ColorType,
  CrosshairMode,
  HistogramSeries,
  IChartApi,
  IPrimitivePaneRenderer,
  IPrimitivePaneView,
  IPriceLine,
  ISeriesApi,
  ISeriesMarkersPluginApi,
  ISeriesPrimitive,
  LineSeries,
  LineStyle,
  SeriesAttachedParameter,
  SeriesMarker,
  Time,
  UTCTimestamp,
  createChart,
  createSeriesMarkers,
} from 'lightweight-charts';
import { LiveCandle, Series } from '../models';
import { ChartLevel, ChartZone, Marker } from './chart';

/** A price line for the trade plan (entry / stop / targets). */
export interface PlanLine {
  price: number;
  label: string;
  kind: 'entry' | 'stop' | 'target';
}

export interface EmaLine {
  name: string;
  values: (number | null)[];
  color: string;
}

/** Lightweight Charts shows UTC; shift timestamps so the axis reads in the viewer's local time. */
const toTime = (ms: number) => (Math.floor(ms / 1000) - new Date(ms).getTimezoneOffset() * 60) as UTCTimestamp;

// Zones are drawn by a tiny series primitive: a box from the zone's origin candle to the right edge.
type Box = { fromT: UTCTimestamp; lo: number; hi: number; fill: string; edge: string; label: string };
type DrawTarget = Parameters<IPrimitivePaneRenderer['draw']>[0];

class ZonesPrimitive implements ISeriesPrimitive<Time> {
  boxes: Box[] = [];
  private p?: SeriesAttachedParameter<Time>;
  private readonly view: IPrimitivePaneView = {
    zOrder: () => 'bottom',
    renderer: () => ({ draw: (t: DrawTarget) => this.draw(t) }),
  };
  attached(p: SeriesAttachedParameter<Time>) { this.p = p; }
  detached() { this.p = undefined; }
  paneViews() { return [this.view]; }
  set(boxes: Box[]) { this.boxes = boxes; this.p?.requestUpdate(); }

  private draw(target: DrawTarget) {
    const p = this.p;
    if (!p) return;
    const ts = p.chart.timeScale();
    target.useBitmapCoordinateSpace(({ context: ctx, horizontalPixelRatio: hr, verticalPixelRatio: vr, bitmapSize }) => {
      ctx.save();
      ctx.font = `${Math.round(10 * vr)}px system-ui, sans-serif`;
      ctx.textBaseline = 'top';
      for (const b of this.boxes) {
        const yHi = p.series.priceToCoordinate(b.hi);
        const yLo = p.series.priceToCoordinate(b.lo);
        if (yHi == null || yLo == null) continue;
        const x0 = ts.timeToCoordinate(b.fromT);
        const x = Math.max(0, (x0 ?? 0) * hr);
        const y = Math.min(yHi, yLo) * vr;
        const h = Math.max(1, Math.abs(yLo - yHi) * vr);
        ctx.fillStyle = b.fill;
        ctx.fillRect(x, y, bitmapSize.width - x, h);
        ctx.fillStyle = b.edge;
        ctx.fillRect(x, y, bitmapSize.width - x, Math.max(1, vr));
        if (h > 11 * vr) ctx.fillText(b.label, x + 4 * hr, y + 2 * vr);
      }
      ctx.restore();
    });
  }
}

/**
 * Candlestick chart (TradingView Lightweight Charts) with volume, EMAs, signal markers, SMC zones and levels,
 * and the trade plan's entry / stop / targets as labelled price lines.
 */
@Component({
  selector: 'app-candle-chart',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div #box class="box" [style.height.px]="height()" role="img" [attr.aria-label]="ariaLabel()"></div>
    <div class="legend">
      <span><i class="sw up"></i><i class="sw dn"></i>Candles (▲ up / ▼ down)</span>
      @for (e of emas(); track e.name) {
        <span><i class="ln" [style.background]="e.color"></i>{{ e.name }}</span>
      }
      @if (zones().length) { <span><i class="sw zb"></i><i class="sw zr"></i>bullish / bearish zones (OB, FVG, breaker, IFVG, BPR, unicorn; grey = opening gap)</span> }
      @if (planLines().length) { <span><i class="ln" style="background: var(--series-1)"></i>entry <i class="ln dash crit"></i>stop <i class="ln dash good"></i>target</span> }
      @if (markers().length) { <span class="pos">▲</span><span class="neg">▼</span><span>signal flips</span> }
    </div>
  `,
  styles: `
    :host { display: block; }
    .box { width: 100%; position: relative; }
    .legend { display: flex; gap: 14px; flex-wrap: wrap; font-size: 12px; color: var(--text-secondary); margin-top: 6px; align-items: center; }
    .legend span { display: inline-flex; align-items: center; gap: 5px; }
    .sw { width: 10px; height: 10px; border-radius: 2px; display: inline-block; }
    .sw.up { background: var(--good); } .sw.dn { background: var(--critical); }
    .sw.zb { background: rgba(51, 140, 237, .35); } .sw.zr { background: rgba(235, 98, 99, .35); }
    .ln { width: 14px; height: 2px; display: inline-block; }
    .ln.dash { background: repeating-linear-gradient(90deg, currentColor 0 4px, transparent 4px 7px); }
    .ln.crit { color: var(--critical); } .ln.good { color: var(--good); }
  `,
})
export class CandleChart {
  series = input.required<Series>();
  emas = input<EmaLine[]>([]);
  zones = input<ChartZone[]>([]);
  levels = input<ChartLevel[]>([]);
  markers = input<Marker[]>([]);
  planLines = input<PlanLine[]>([]);
  height = input(380);
  /** The still-forming candle; updates the last bar in place without redrawing the chart. */
  live = input<LiveCandle['candle']>(null);
  ariaLabel = input('Candlestick price chart');

  private box = viewChild.required<ElementRef<HTMLDivElement>>('box');
  private host = inject(ElementRef<HTMLElement>);
  private chart?: IChartApi;
  private candles?: ISeriesApi<'Candlestick'>;
  private volume?: ISeriesApi<'Histogram'>;
  private emaSeries: ISeriesApi<'Line'>[] = [];
  private markerApi?: ISeriesMarkersPluginApi<Time>;
  private priceLines: IPriceLine[] = [];
  private zonePrim = new ZonesPrimitive();
  private fitted = false;
  private lastTime = 0;
  private lastFirstT = 0;

  constructor() {
    afterNextRender(() => this.init());
    effect(() => this.render());
    effect(() => this.applyLive(this.live()));
    inject(DestroyRef).onDestroy(() => this.chart?.remove());
  }

  private applyLive(c: LiveCandle['candle']) {
    if (!c || !this.candles || !this.volume) return;
    const time = toTime(c.t);
    if (time < this.lastTime) return; // older than the stored history (Lightweight Charts only appends/updates)
    this.candles.update({ time, open: c.o, high: c.h, low: c.l, close: c.c });
    if (c.v != null && this.series().v.some((v) => v)) {
      const color = (c.c >= c.o ? this.css('--good', '#0aac23') : this.css('--critical', '#dc3c3d')) + '66';
      this.volume.update({ time, value: c.v, color });
    }
  }

  private css(name: string, fallback: string) {
    return getComputedStyle(this.host.nativeElement).getPropertyValue(name).trim() || fallback;
  }

  private init() {
    const text = this.css('--text-secondary', '#9c9c9c');
    const grid = this.css('--grid', '#2a2a2a');
    this.chart = createChart(this.box().nativeElement, {
      autoSize: true,
      layout: { background: { type: ColorType.Solid, color: 'transparent' }, textColor: text, fontSize: 11,
        fontFamily: "system-ui, -apple-system, 'Segoe UI', Roboto, sans-serif", attributionLogo: true },
      grid: { vertLines: { visible: false }, horzLines: { color: grid } },
      crosshair: { mode: CrosshairMode.Normal },
      rightPriceScale: { borderColor: grid, scaleMargins: { top: 0.08, bottom: 0.22 } },
      timeScale: { borderColor: grid, timeVisible: true, secondsVisible: false, rightOffset: 6 },
    });
    const up = this.css('--good', '#0aac23');
    const down = this.css('--critical', '#dc3c3d');
    this.candles = this.chart.addSeries(CandlestickSeries, {
      upColor: up, downColor: down, borderUpColor: up, borderDownColor: down, wickUpColor: up, wickDownColor: down,
      priceLineVisible: true, lastValueVisible: true,
    });
    this.candles.attachPrimitive(this.zonePrim);
    this.volume = this.chart.addSeries(HistogramSeries, {
      priceScaleId: 'vol', priceFormat: { type: 'volume' }, lastValueVisible: false, priceLineVisible: false,
    });
    this.chart.priceScale('vol').applyOptions({ scaleMargins: { top: 0.82, bottom: 0 } });
    this.markerApi = createSeriesMarkers(this.candles, []);
    this.render();
  }

  private render() {
    const s = this.series();
    const emas = this.emas();
    const zones = this.zones();
    const levels = this.levels();
    const markers = this.markers();
    const plan = this.planLines();
    const chart = this.chart;
    const cs = this.candles;
    if (!chart || !cs || !this.volume || !s.t.length) return;

    const up = this.css('--good', '#0aac23');
    const down = this.css('--critical', '#dc3c3d');
    const times = s.t.map(toTime);
    // decimals that suit the instrument: 5 for FX majors, 2 for stocks/indices, more for sub-1 coins
    const px = Math.abs(s.c[s.c.length - 1] || 1);
    const precision = px < 0.01 ? 8 : px < 1 ? 6 : px < 20 ? 5 : px < 200 ? 3 : 2;
    cs.applyOptions({ priceFormat: { type: 'price', precision, minMove: 1 / 10 ** precision } });
    cs.setData(s.t.map((_, i) => ({ time: times[i], open: s.o[i], high: s.h[i], low: s.l[i], close: s.c[i] })));
    const hasVol = s.v.some((v) => v);
    this.volume.setData(hasVol
      ? s.t.map((_, i) => ({ time: times[i], value: s.v[i] ?? 0, color: (s.c[i] >= s.o[i] ? up : down) + '66' }))
      : []);

    // EMAs: one line series per input, reused across renders
    while (this.emaSeries.length > emas.length) chart.removeSeries(this.emaSeries.pop()!);
    emas.forEach((e, k) => {
      const color = e.color.startsWith('var(') ? this.css(e.color.slice(4, -1), '#888') : e.color;
      let ls = this.emaSeries[k];
      if (!ls) {
        ls = chart.addSeries(LineSeries, { lineWidth: 1, priceLineVisible: false, lastValueVisible: false, crosshairMarkerVisible: false });
        this.emaSeries.push(ls);
      }
      ls.applyOptions({ color, title: '' });
      ls.setData(e.values.flatMap((v, i) => (v == null ? [] : [{ time: times[i], value: v }])));
    });

    const m: SeriesMarker<Time>[] = markers
      .filter((k) => k.index < times.length)
      .map((k) => ({
        time: times[k.index],
        position: k.kind === 'buy' ? 'belowBar' : 'aboveBar',
        shape: k.kind === 'buy' ? 'arrowUp' : 'arrowDown',
        color: k.kind === 'buy' ? up : down,
        size: 0.8,
      }));
    this.markerApi?.setMarkers(m);

    // price lines: plan levels (strong) and SMC levels (faint)
    this.priceLines.forEach((pl) => cs.removePriceLine(pl));
    this.priceLines = [];
    const blue = this.css('--series-1', '#338ced');
    const neutral = this.css('--text-tertiary', '#7a7a7a');
    for (const l of plan) {
      this.priceLines.push(cs.createPriceLine({
        price: l.price, title: l.label, lineWidth: l.kind === 'entry' ? 2 : 1, axisLabelVisible: true,
        color: l.kind === 'entry' ? blue : l.kind === 'stop' ? down : up,
        lineStyle: l.kind === 'entry' ? LineStyle.Solid : LineStyle.Dashed,
      }));
    }
    for (const l of levels) {
      this.priceLines.push(cs.createPriceLine({
        price: l.value, title: l.label, lineWidth: 1, lineStyle: LineStyle.Dotted, axisLabelVisible: false,
        color: l.kind === 'bull' ? blue + 'aa' : l.kind === 'bear' ? '#eb6263aa' : neutral,
      }));
    }

    this.zonePrim.set(zones.map((z) => ({
      fromT: toTime(Math.max(z.fromT, s.t[0])), lo: z.lo, hi: z.hi, label: z.label,
      fill: z.kind === 'bull' ? 'rgba(51, 140, 237, 0.13)' : z.kind === 'bear' ? 'rgba(235, 98, 99, 0.13)' : 'rgba(140, 140, 140, 0.12)',
      edge: z.kind === 'bull' ? 'rgba(51, 140, 237, 0.55)' : z.kind === 'bear' ? 'rgba(235, 98, 99, 0.55)' : 'rgba(140, 140, 140, 0.55)',
    })));

    this.lastTime = times[times.length - 1];
    untracked(() => this.applyLive(this.live()));

    // fit once (and when the data window jumps, e.g. after an import); keep the user's zoom otherwise
    if (!this.fitted || Math.abs(s.t[0] - this.lastFirstT) > (s.t[1] - s.t[0]) * 50) {
      chart.timeScale().fitContent();
      this.fitted = true;
    }
    this.lastFirstT = s.t[0];
  }
}
