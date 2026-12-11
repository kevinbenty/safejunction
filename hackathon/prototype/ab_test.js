// Before/after test: the same junction and the same traffic (same seeds),
// one simulated hour each, with and without the fix the dashboard points to.
// Usage: node ab_test.js [hours=1] [seeds=5]
const { Sim } = require('./sim.js');
const hours = +process.argv[2] || 1, seeds = +process.argv[3] || 5;
const keys = ['users', 'conflicts', 'ttc', 'pet', 'severe', 'vru', 'collisions', 'per1000'];
const out = {};
for (const fix of [false, true]) {
  const tot = Object.fromEntries(keys.map((k) => [k, 0]));
  for (let seed = 1; seed <= seeds; seed++) {
    const s = new Sim({ seed, fix });
    const n = Math.round((hours * 3600) / s.dt);
    for (let i = 0; i < n; i++) s.step();
    const r = s.summary();
    for (const k of keys) tot[k] += r[k] / seeds;
  }
  out[fix ? 'after' : 'before'] = tot;
}
out.change = Object.fromEntries(keys.map((k) => [k, out.before[k] ? (100 * (out.after[k] - out.before[k])) / out.before[k] : 0]));
console.log(JSON.stringify(out, (k, v) => (typeof v === 'number' ? +v.toFixed(1) : v), 2));
require('fs').writeFileSync(__dirname + '/ab_results.json', JSON.stringify(out, null, 2));
