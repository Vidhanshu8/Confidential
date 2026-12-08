// Parses a price out of arbitrary on-page text, across number formats used by different platforms:
//   "$1,234.56"  "₹1,23,456.70"  "1.234,56 €"  "BTC 64 123.5"  "-0.0042"  "1'234.50"
(function (g) {
  'use strict';

  function parsePrice(text) {
    if (text == null) return null;
    let s = String(text)
      .replace(/[   ]/g, ' ') // non-breaking / thin spaces
      .replace(/−/g, '-'); // unicode minus
    // Join digit groups separated by single spaces ("64 123.5"), then take the first number-like token.
    s = s.replace(/(\d) (?=\d{3}\b)/g, '$1');
    const m = s.match(/-?\d[\d,.']*/);
    if (!m) return null;
    let t = m[0].replace(/'/g, '').replace(/[.,]+$/, '');
    const neg = t.startsWith('-');
    if (neg) t = t.slice(1);

    const lastDot = t.lastIndexOf('.');
    const lastComma = t.lastIndexOf(',');
    if (lastDot >= 0 && lastComma >= 0) {
      // Whichever separator comes last is the decimal point.
      if (lastDot > lastComma) t = t.replace(/,/g, '');
      else t = t.replace(/\./g, '').replace(',', '.');
    } else if (lastComma >= 0) {
      // Only commas: thousands grouping (incl. Indian 1,23,456) if last group has 3 digits, else decimal comma.
      if (/^\d{1,3}(,\d{2,3})*,\d{3}$/.test(t)) t = t.replace(/,/g, '');
      else if ((t.match(/,/g) || []).length === 1) t = t.replace(',', '.');
      else return null;
    } else if ((t.match(/\./g) || []).length > 1) {
      // "1.234.567" — dots as thousands separators.
      if (/^\d{1,3}(\.\d{3})+$/.test(t)) t = t.replace(/\./g, '');
      else return null;
    }
    const v = parseFloat(t);
    if (!isFinite(v)) return null;
    return neg ? -v : v;
  }

  g.parsePrice = parsePrice;
  if (typeof module !== 'undefined' && module.exports) module.exports = parsePrice;
})(typeof globalThis !== 'undefined' ? globalThis : this);
