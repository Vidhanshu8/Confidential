import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';
import { fmtNum, fmtTime } from '../format';
import { Num } from '../models';

export interface LineSeries {
  name: string;
  values: Num[];
  color: string; // CSS color or var(--...)
  width?: number;
}
export interface BandSeries {
  name: string;
  upper: Num[];
  lower: Num[];
}
export interface BarSeries {
  name: string;
  values: Num[];
}
export interface Marker {
  index: number;
  kind: 'buy' | 'sell';
  label: string;
}
export interface ChartZone {
  fromT: number;
  lo: number;
  hi: number;
  kind: 'bull' | 'bear' | 'neutral';
  label: string;
}
export interface ChartLevel {
  value: number;
  label: string;
  kind: 'bull' | 'bear' | 'neutral';
  fromT?: number;
}
export interface RefLine {
  value: number;
  label: string;
}

const W = 1000; // viewBox width; the SVG stretches horizontally, strokes stay crisp via non-scaling-stroke

/**
 * Single-axis time-series chart (lines, optional band, optional polarity bars, buy/sell markers).
 * Text, markers and the crosshair live in an HTML overlay so they never stretch with the SVG.
 */
@Component({
  selector: 'app-chart',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <div class="legend" aria-hidden="true">
      @for (l of lines(); track l.name) {
        <span><i class="sw line" [style.background]="l.color"></i>{{ l.name }}</span>
      }
      @if (band(); as b) {
        <span><i class="sw band"></i>{{ b.name }}</span>
      }
      @if (bars(); as b) {
        @if (barMono()) {
          <span><i class="sw mono"></i>{{ b.name }}</span>
        } @else {
          <span><i class="sw pos"></i><i class="sw neg"></i>{{ b.name }}</span>
        }
      }
      @if (zones().length) {
        <span><i class="sw zb"></i><i class="sw zs"></i>bullish / bearish zones (OB, FVG, breaker, IFVG, BPR, unicorn; grey = opening gap)</span>
      }
      @if (levels().length) {
        <span><i class="sw line lv"></i>key levels</span>
      }
      @if (markers().length) {
        <span><b class="buy">▲</b> buy signal</span>
        <span><b class="sell">▼</b> sell signal</span>
      }
    </div>

    <div class="frame">
      <div
        class="plot"
        [style.height.px]="height()"
        (mousemove)="onMove($event)"
        (mouseleave)="hover.set(null)"
        role="img"
        [attr.aria-label]="ariaLabel()"
      >
        <svg [attr.viewBox]="'0 0 ' + W + ' ' + height()" preserveAspectRatio="none">
          @for (tk of geo().ticks; track tk.v) {
            <line class="grid" x1="0" [attr.x2]="W" [attr.y1]="tk.y" [attr.y2]="tk.y" vector-effect="non-scaling-stroke" />
          }
          @for (r of geo().refs; track r.label) {
            <line class="ref" x1="0" [attr.x2]="W" [attr.y1]="r.y" [attr.y2]="r.y" vector-effect="non-scaling-stroke" />
          }
          @for (z of geo().zones; track $index) {
            <rect [attr.x]="z.x" [attr.y]="z.y" [attr.width]="z.w" [attr.height]="z.h" [class]="'zone ' + z.kind" />
          }
          @for (lv of geo().levels; track $index) {
            <line [attr.x1]="lv.x" [attr.x2]="W" [attr.y1]="lv.y" [attr.y2]="lv.y" [class]="'lvl ' + lv.kind" vector-effect="non-scaling-stroke" />
          }
          @if (geo().bandPath) {
            <path class="band" [attr.d]="geo().bandPath" />
          }
          @for (b of geo().bars; track b.i) {
            <rect [attr.x]="b.x" [attr.y]="b.y" [attr.width]="b.w" [attr.height]="b.h" [class]="barMono() ? 'bar mono' : b.pos ? 'bar pos' : 'bar neg'" />
          }
          @for (p of geo().paths; track p.name) {
            <path
              [attr.d]="p.d"
              fill="none"
              [attr.stroke]="p.color"
              [attr.stroke-width]="p.width"
              stroke-linejoin="round"
              stroke-linecap="round"
              vector-effect="non-scaling-stroke"
            />
          }
        </svg>

        @for (m of geo().marks; track m.i + m.kind) {
          <span class="mk" [class]="'mk ' + m.kind" [style.left.%]="m.x" [style.top.%]="m.y" [title]="m.label">{{
            m.kind === 'buy' ? '▲' : '▼'
          }}</span>
        }
        @for (z of geo().zones; track $index) {
          @if (z.showLabel) {
            <span class="zlbl" [style.left.%]="z.lx" [style.top.%]="z.ly">{{ z.label }}</span>
          }
        }
        @for (lv of geo().levels; track $index) {
          @if (lv.showLabel) {
            <span class="llbl" [style.top.%]="lv.pct">{{ lv.label }}</span>
          }
        }
        @for (r of geo().refs; track r.label) {
          <span class="reflbl" [style.top.%]="r.pct">{{ r.label }}</span>
        }

        @if (tip(); as tp) {
          <div class="xhair" [style.left.%]="tp.x"></div>
          <div class="tip" [class.left]="tp.x > 60" [style.left.%]="tp.x">
            <div class="tt">{{ tp.time }}</div>
            @for (row of tp.rows; track row.name) {
              <div class="tr">
                @if (row.color) {
                  <i class="sw line" [style.background]="row.color"></i>
                }
                <span>{{ row.name }}</span><b>{{ row.value }}</b>
              </div>
            }
          </div>
        }
      </div>
      <div class="yaxis" [style.height.px]="height()">
        @for (tk of geo().ticks; track tk.v) {
          <span [style.top.%]="tk.pct">{{ tk.label }}</span>
        }
      </div>
    </div>
    <div class="xaxis">
      @for (x of xLabels(); track $index) {
        <span>{{ x }}</span>
      }
    </div>
  `,
  styles: `
    :host { display: block; }
    .legend { display: flex; flex-wrap: wrap; gap: 4px 14px; font-size: 12px; color: var(--text-secondary); margin-bottom: 6px; }
    .legend span { display: inline-flex; align-items: center; gap: 5px; }
    .sw { display: inline-block; width: 12px; height: 12px; border-radius: 3px; }
    .sw.line { height: 3px; border-radius: 2px; }
    .sw.band { background: var(--band); border: 1px solid var(--border-strong); }
    .sw.pos { background: var(--polar-pos); }
    .sw.neg { background: var(--polar-neg); margin-left: -3px; }
    .buy { color: var(--good); } .sell { color: var(--critical); }
    .frame { display: flex; gap: 6px; }
    .plot { position: relative; flex: 1; min-width: 0; cursor: crosshair; }
    svg { position: absolute; inset: 0; width: 100%; height: 100%; overflow: visible; }
    .grid { stroke: var(--grid); stroke-width: 1; }
    .ref { stroke: var(--text-tertiary); stroke-width: 1; stroke-dasharray: 4 4; }
    .band { fill: var(--band); }
    .bar.pos { fill: var(--polar-pos); } .bar.neg { fill: var(--polar-neg); }
    .bar.mono { fill: var(--series-1); opacity: .55; }
    .zone.bull { fill: rgba(51, 140, 237, .14); stroke: rgba(51, 140, 237, .45); stroke-width: 1; }
    .zone.bear { fill: rgba(235, 98, 99, .14); stroke: rgba(235, 98, 99, .45); stroke-width: 1; }
    .zone.neutral { fill: rgba(140, 140, 140, .12); stroke: rgba(140, 140, 140, .45); stroke-width: 1; stroke-dasharray: 3 3; }
    .sw.zb { background: rgba(51, 140, 237, .35); } .sw.zs { background: rgba(235, 98, 99, .35); margin-left: -3px; }
    .sw.lv { background: var(--text-tertiary); }
    .sw.mono { background: var(--series-1); opacity: .55; }
    .lvl { stroke-width: 1; stroke-dasharray: 2 3; }
    .lvl.bull { stroke: var(--polar-pos); } .lvl.bear { stroke: var(--polar-neg); } .lvl.neutral { stroke: var(--text-tertiary); }
    .zlbl { position: absolute; transform: translateY(-110%); font-size: 10px; color: var(--text-secondary); white-space: nowrap; pointer-events: none; }
    .llbl { position: absolute; right: 4px; transform: translateY(-115%); font-size: 10px; color: var(--text-secondary); white-space: nowrap; pointer-events: none;
            background: color-mix(in srgb, var(--surface-2) 70%, transparent); padding: 0 3px; border-radius: 3px; }
    .yaxis { position: relative; width: 64px; flex: none; font-size: 11px; color: var(--text-tertiary); font-variant-numeric: tabular-nums; }
    .yaxis span { position: absolute; left: 0; transform: translateY(-50%); white-space: nowrap; }
    .xaxis { display: flex; justify-content: space-between; margin-right: 70px; font-size: 11px; color: var(--text-tertiary); margin-top: 4px; }
    .mk { position: absolute; transform: translate(-50%, -50%); font-size: 11px; line-height: 1; pointer-events: auto;
          text-shadow: 0 0 2px var(--surface-1), 0 0 2px var(--surface-1); }
    .mk.buy { color: var(--good); margin-top: 10px; } .mk.sell { color: var(--critical); margin-top: -10px; }
    .reflbl { position: absolute; left: 4px; transform: translateY(-120%); font-size: 10px; color: var(--text-tertiary); }
    .xhair { position: absolute; top: 0; bottom: 0; width: 1px; background: var(--text-tertiary); pointer-events: none; }
    .tip { position: absolute; top: 4px; margin-left: 10px; background: var(--surface-3); border: 1px solid var(--border-strong);
           border-radius: 6px; padding: 6px 8px; font-size: 12px; pointer-events: none; z-index: 2; min-width: 150px;
           box-shadow: 0 4px 16px rgba(0,0,0,.35); }
    .tip.left { transform: translateX(-100%); margin-left: -10px; }
    .tt { color: var(--text-secondary); margin-bottom: 3px; }
    .tr { display: flex; align-items: center; gap: 6px; }
    .tr span { flex: 1; color: var(--text-secondary); }
    .tr b { font-weight: 600; font-variant-numeric: tabular-nums; color: var(--text-primary); }
  `,
})
export class Chart {
  readonly W = W;

  t = input.required<number[]>();
  lines = input<LineSeries[]>([]);
  band = input<BandSeries | null>(null);
  bars = input<BarSeries | null>(null);
  markers = input<Marker[]>([]);
  refLines = input<RefLine[]>([]);
  zones = input<ChartZone[]>([]);
  levels = input<ChartLevel[]>([]);
  barMono = input(false);
  height = input(220);
  yMin = input<number | null>(null);
  yMax = input<number | null>(null);
  ariaLabel = input('Chart');
  /** Optional custom x-axis / tooltip time formatter (e.g. years for annual data). */
  xFormat = input<((t: number) => string) | null>(null);

  hover = signal<number | null>(null);

  private n = computed(() => this.t().length);

  private domain = computed(() => {
    const vals: number[] = [];
    const push = (arr: Num[]) => arr.forEach((v) => v !== null && Number.isFinite(v) && vals.push(v));
    this.lines().forEach((l) => push(l.values));
    const b = this.band();
    if (b) {
      push(b.upper);
      push(b.lower);
    }
    const bars = this.bars();
    if (bars) {
      push(bars.values);
      vals.push(0);
    }
    this.refLines().forEach((r) => vals.push(r.value));
    let lo = this.yMin() ?? Math.min(...vals);
    let hi = this.yMax() ?? Math.max(...vals);
    if (!vals.length || !Number.isFinite(lo) || !Number.isFinite(hi)) {
      lo = 0;
      hi = 1;
    }
    if (hi === lo) {
      const d = Math.abs(hi) * 0.01 || 1;
      lo -= d;
      hi += d;
    }
    if (this.yMin() === null) lo -= (hi - lo) * 0.06;
    if (this.yMax() === null) hi += (hi - lo) * 0.06;
    return { lo, hi };
  });

  private x = (i: number) => (this.n() <= 1 ? W / 2 : (i / (this.n() - 1)) * W);

  geo = computed(() => {
    const H = this.height();
    const { lo, hi } = this.domain();
    const y = (v: number) => H - ((v - lo) / (hi - lo)) * H;
    const pct = (v: number) => (y(v) / H) * 100;
    const n = this.n();

    const toPath = (vals: Num[]) => {
      let d = '';
      let pen = false;
      vals.forEach((v, i) => {
        if (v === null || !Number.isFinite(v)) {
          pen = false;
          return;
        }
        d += `${pen ? 'L' : 'M'}${this.x(i).toFixed(2)},${y(v).toFixed(2)}`;
        pen = true;
      });
      return d;
    };

    const paths = this.lines().map((l) => ({ name: l.name, color: l.color, width: l.width ?? 2, d: toPath(l.values) }));

    let bandPath = '';
    const b = this.band();
    if (b) {
      const idx = b.upper.map((u, i) => (u !== null && b.lower[i] !== null ? i : -1)).filter((i) => i >= 0);
      if (idx.length > 1) {
        bandPath =
          idx.map((i, k) => `${k ? 'L' : 'M'}${this.x(i).toFixed(2)},${y(b.upper[i]!).toFixed(2)}`).join('') +
          idx
            .slice()
            .reverse()
            .map((i) => `L${this.x(i).toFixed(2)},${y(b.lower[i]!).toFixed(2)}`)
            .join('') +
          'Z';
      }
    }

    const bars: { i: number; x: number; y: number; w: number; h: number; pos: boolean }[] = [];
    const bs = this.bars();
    if (bs && n) {
      const step = n > 1 ? W / (n - 1) : W;
      const w = Math.max(1, step * 0.6);
      const y0 = y(0);
      bs.values.forEach((v, i) => {
        if (v === null) return;
        const yv = y(v);
        bars.push({ i, x: this.x(i) - w / 2, y: Math.min(y0, yv), w, h: Math.max(0.5, Math.abs(yv - y0)), pos: v >= 0 });
      });
    }

    // Marker y follows the first line (price).
    const base = this.lines()[0]?.values ?? [];
    const marks = this.markers()
      .filter((m) => m.index >= 0 && m.index < n && base[m.index] != null)
      .map((m) => ({ ...m, i: m.index, x: (this.x(m.index) / W) * 100, y: pct(base[m.index]!) }));

    // ~4 nice ticks
    const span = hi - lo;
    const raw = span / 4;
    const mag = Math.pow(10, Math.floor(Math.log10(raw)));
    const step = [1, 2, 2.5, 5, 10].map((k) => k * mag).find((s) => span / s <= 5) ?? raw;
    const ticks: { v: number; y: number; pct: number; label: string }[] = [];
    for (let v = Math.ceil(lo / step) * step; v <= hi + 1e-9; v += step) {
      ticks.push({ v, y: y(v), pct: pct(v), label: fmtTick(v, step) });
    }

    const refs = this.refLines().map((r) => ({ ...r, y: y(r.value), pct: pct(r.value) }));

    // SMC overlays are clipped to the visible price range so far-away levels don't squash the chart.
    const tArr = this.t();
    const idxOf = (ts: number | undefined) => {
      if (ts === undefined || !tArr.length || ts <= tArr[0]) return 0;
      const i = tArr.findIndex((v) => v >= ts);
      return i < 0 ? -1 : i;
    };
    const clamp = (v: number) => Math.max(lo, Math.min(hi, v));
    const zones = this.zones()
      .map((z) => ({ z, i: idxOf(z.fromT) }))
      .filter(({ z, i }) => i >= 0 && z.hi >= lo && z.lo <= hi)
      .map(({ z, i }) => {
        const yt = y(clamp(z.hi)), yb = y(clamp(z.lo));
        return { x: this.x(i), y: yt, w: Math.max(2, W - this.x(i)), h: Math.max(1, yb - yt), kind: z.kind, label: z.label,
                 lx: (this.x(i) / W) * 100, ly: (yt / H) * 100, showLabel: true };
      });
    const placed: number[] = [];
    const free = (p: number) => {
      if (placed.some((q) => Math.abs(q - p) < 5)) return false;
      placed.push(p);
      return true;
    };
    const levels = this.levels()
      .filter((l) => l.value >= lo && l.value <= hi)
      .map((l) => ({ ...l, x: this.x(Math.max(0, idxOf(l.fromT))), y: y(l.value), pct: pct(l.value) }))
      .map((l) => ({ ...l, showLabel: free(l.pct) }));
    for (const z of zones) (z as { showLabel?: boolean }).showLabel = free(z.ly);
    return { paths, bandPath, bars, marks, ticks, refs, zones, levels };
  });

  xLabels = computed(() => {
    const t = this.t();
    if (!t.length) return [];
    const multiDay = t[t.length - 1] - t[0] > 20 * 3600 * 1000;
    const picks = t.length < 3 ? t : [t[0], t[Math.floor(t.length / 2)], t[t.length - 1]];
    const f = this.xFormat();
    return picks.map((v) => (f ? f(v) : fmtTime(v, multiDay)));
  });

  tip = computed(() => {
    const i = this.hover();
    if (i === null || !this.n()) return null;
    const rows: { name: string; value: string; color?: string }[] = this.lines().map((l) => ({
      name: l.name,
      value: fmtNum(l.values[i]),
      color: l.color,
    }));
    const b = this.band();
    if (b) rows.push({ name: b.name, value: `${fmtNum(b.lower[i])} – ${fmtNum(b.upper[i])}` });
    const bs = this.bars();
    if (bs) rows.push({ name: bs.name, value: fmtNum(bs.values[i]) });
    const m = this.markers().find((mk) => mk.index === i);
    if (m) rows.push({ name: 'Signal', value: m.label });
    const f = this.xFormat();
    return { x: (this.x(i) / W) * 100, time: f ? f(this.t()[i]) : fmtTime(this.t()[i], true), rows };
  });

  onMove(e: MouseEvent) {
    const el = e.currentTarget as HTMLElement;
    const r = el.getBoundingClientRect();
    const n = this.n();
    if (!n) return;
    const i = Math.round(((e.clientX - r.left) / r.width) * (n - 1));
    this.hover.set(Math.max(0, Math.min(n - 1, i)));
  }
}

function fmtTick(v: number, step: number): string {
  const d = step >= 1 ? (step % 1 === 0 ? 0 : 1) : Math.min(8, Math.ceil(-Math.log10(step)) + 1);
  return v.toLocaleString(undefined, { minimumFractionDigits: d, maximumFractionDigits: d });
}
