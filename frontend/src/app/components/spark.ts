import { ChangeDetectionStrategy, Component, computed, input, signal } from '@angular/core';

/** Minimal SVG sparkline with a hover readout. One series, one axis. */
@Component({
  selector: 'app-spark',
  changeDetection: ChangeDetectionStrategy.OnPush,
  template: `
    <svg [attr.viewBox]="'0 0 ' + width() + ' ' + height()" [attr.width]="width()" [attr.height]="height()" role="img"
         [attr.aria-label]="label() + ': last ' + fmt(last())" (mousemove)="move($event)" (mouseleave)="hover.set(null)">
      @if (zero() !== null) { <line x1="0" [attr.x2]="width()" [attr.y1]="zero()" [attr.y2]="zero()" class="zero" /> }
      <polyline [attr.points]="points()" fill="none" [attr.stroke]="color()" stroke-width="2" stroke-linejoin="round" stroke-linecap="round" />
      @if (hover(); as h) {
        <line [attr.x1]="h.x" [attr.x2]="h.x" y1="0" [attr.y2]="height()" class="cross" />
        <circle [attr.cx]="h.x" [attr.cy]="h.y" r="4" [attr.fill]="color()" class="dot" />
      }
    </svg>
    <span class="read">{{ hover() ? fmt(hover()!.v) : '' }}</span>
  `,
  styles: `
    :host { display: inline-flex; align-items: center; gap: 6px; position: relative; }
    svg { overflow: visible; cursor: crosshair; }
    .zero { stroke: var(--border-strong); stroke-dasharray: 3 3; }
    .cross { stroke: var(--text-tertiary); stroke-width: 1; }
    .dot { stroke: var(--surface-1); stroke-width: 2; }
    .read { font-size: 11px; color: var(--text-secondary); min-width: 0; font-variant-numeric: tabular-nums; }
  `,
})
export class Spark {
  values = input.required<number[]>();
  width = input(120);
  height = input(32);
  color = input('var(--series-1)');
  label = input('trend');
  showZero = input(false);
  hover = signal<{ x: number; y: number; v: number } | null>(null);

  private scale = computed(() => {
    const v = this.values();
    let lo = Math.min(...v), hi = Math.max(...v);
    if (this.showZero()) { lo = Math.min(lo, 0); hi = Math.max(hi, 0); }
    if (hi === lo) { hi += 1; lo -= 1; }
    const h = this.height() - 4;
    const n = Math.max(1, v.length - 1);
    return { x: (i: number) => (i / n) * this.width(), y: (x: number) => 2 + h - ((x - lo) / (hi - lo)) * h };
  });
  points = computed(() => {
    const s = this.scale();
    return this.values().map((v, i) => `${s.x(i).toFixed(1)},${s.y(v).toFixed(1)}`).join(' ');
  });
  zero = computed(() => (this.showZero() ? this.scale().y(0) : null));
  last = computed(() => this.values()[this.values().length - 1]);

  move(e: MouseEvent) {
    const v = this.values();
    if (!v.length) return;
    const r = (e.currentTarget as SVGElement).getBoundingClientRect();
    const i = Math.max(0, Math.min(v.length - 1, Math.round(((e.clientX - r.left) / r.width) * (v.length - 1))));
    const s = this.scale();
    this.hover.set({ x: s.x(i), y: s.y(v[i]), v: v[i] });
  }

  fmt(x: number | undefined) {
    if (x === undefined || x === null) return '';
    const a = Math.abs(x);
    return a >= 1e6 ? (x / 1e6).toFixed(2) + 'M' : a >= 1e3 ? (x / 1e3).toFixed(1) + 'k' : a >= 1 ? x.toFixed(2) : x.toPrecision(3);
  }
}
