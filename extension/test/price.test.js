// Run: node test/price.test.js
const assert = require('assert');
const parsePrice = require('../src/price.js');
const cases = [
  ['$1,234.56', 1234.56], ['₹1,23,456.70', 123456.7], ['1.234,56 €', 1234.56], ['BTC 64 123.5', 64123.5],
  ['-0.0042', -0.0042], ["1'234.50", 1234.5], ['−12.5', -12.5], ['12,5', 12.5], ['1,234', 1234],
  ['1.234.567', 1234567], ['Last: 98.10 (+1.2%)', 98.1], ['no number', null], ['42', 42], ['0,00012', 0.00012],
];
for (const [inp, want] of cases) assert.strictEqual(parsePrice(inp), want, `${inp} -> ${parsePrice(inp)}`);
console.log(`price parser: ${cases.length} cases passed`);
