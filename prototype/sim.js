// SafeJunction prototype: traffic simulator + on-device conflict analytics.
// The simulator stands in for the camera + YOLO + tracker stage: it produces
// the same thing a tracker produces (positions and velocities of every road
// user, 10 times a second). Everything from "ANALYTICS" down is the code that
// would run on the edge box unchanged: TTC and PET conflict detection, event
// records, the risk heatmap and the uplink payload.
(function (root) {
  'use strict';

  function rng(seed) {
    let s = (seed >>> 0) || 1;
    return function () {
      s ^= s << 13; s >>>= 0; s ^= s >>> 17; s ^= s << 5; s >>>= 0;
      return s / 4294967296;
    };
  }

  // Mixed traffic as seen at an Indian urban junction.
  const CLASSES = {
    ped:  { r: 0.35, v: [1.1, 1.6], len: 0.5, wid: 0.5, col: '#ffd166', label: 'Pedestrian' },
    cyc:  { r: 0.7,  v: [3.5, 5.0], len: 1.8, wid: 0.6, col: '#4cc9f0', label: 'Cyclist' },
    tw:   { r: 0.8,  v: [9, 13],    len: 2.0, wid: 0.8, col: '#f8961e', label: 'Two-wheeler' },
    auto: { r: 1.1,  v: [7, 10],    len: 2.8, wid: 1.4, col: '#90be6d', label: 'Auto-rickshaw' },
    car:  { r: 1.3,  v: [8, 12],    len: 4.4, wid: 1.8, col: '#e9ecef', label: 'Car' },
    bus:  { r: 1.8,  v: [6, 9],     len: 10,  wid: 2.5, col: '#b388eb', label: 'Bus / truck' },
  };
  const MIX = [['tw', 0.42], ['car', 0.28], ['auto', 0.13], ['bus', 0.07], ['cyc', 0.10]];

  const ARMS = [[1, 0], [0, 1], [-1, 0], [0, -1]]; // entry headings: from W, N, E, S
  const L = 62;          // arm length (m)
  const B = 7;           // junction box half-size (m)
  const CW = 10.5;       // crosswalk distance from centre (m)
  const FOV = 24;        // camera monitoring radius (m)
  const TTC_MAX = 1.5;   // conflict threshold (s)
  const TTC_SEVERE = 0.75;
  const PET_MAX = 1.0;   // post-encroachment threshold (s)

  const add = (a, b) => [a[0] + b[0], a[1] + b[1]];
  const mul = (a, k) => [a[0] * k, a[1] * k];
  const leftN = (d) => [d[1], -d[0]]; // y points down; left-hand traffic keeps left

  function polyline(pts) {
    const cum = [0];
    for (let i = 1; i < pts.length; i++) {
      cum.push(cum[i - 1] + Math.hypot(pts[i][0] - pts[i - 1][0], pts[i][1] - pts[i - 1][1]));
    }
    return { pts, cum, len: cum[cum.length - 1] };
  }
  function at(path, s) {
    const { pts, cum } = path;
    let i = 1;
    while (i < cum.length - 1 && cum[i] < s) i++;
    const seg = cum[i] - cum[i - 1] || 1;
    const k = Math.min(1, Math.max(0, (s - cum[i - 1]) / seg));
    const a = pts[i - 1], b = pts[i];
    const hx = b[0] - a[0], hy = b[1] - a[1], hl = Math.hypot(hx, hy) || 1;
    return { p: [a[0] + hx * k, a[1] + hy * k], h: [hx / hl, hy / hl] };
  }

  function vehiclePath(arm, turn, off) {
    const d = ARMS[arm], n1 = leftN(d);
    let dout;
    if (turn === 0) dout = d;
    else if (turn === 1) dout = n1;            // left (short) turn
    else dout = mul(n1, -1);                   // right (long) turn, crosses traffic
    const n2 = leftN(dout);
    const start = add(mul(d, -L), mul(n1, off));
    const e1 = add(mul(d, -B), mul(n1, off));
    const x1 = add(mul(dout, B), mul(n2, off));
    const end = add(mul(dout, L), mul(n2, off));
    const pts = [start, e1];
    if (turn !== 0) {
      const c = add(mul(n1, off), mul(n2, off));
      for (let i = 1; i < 12; i++) {
        const t = i / 12, u = 1 - t;
        pts.push([u * u * e1[0] + 2 * u * t * c[0] + t * t * x1[0], u * u * e1[1] + 2 * u * t * c[1] + t * t * x1[1]]);
      }
    }
    pts.push(x1, end);
    return polyline(pts);
  }

  function pedPath(arm, dir, jit) {
    const d = ARMS[arm], n1 = leftN(d);
    const c = add(mul(d, -CW), mul(d, jit));
    const a = add(c, mul(n1, 9 * dir)), b = add(c, mul(n1, -9 * dir));
    return polyline([a, b]);
  }

  function Sim(opts) {
    opts = opts || {};
    this.fix = !!opts.fix;          // intervention: 20 km/h zone + raised, priority crossings
    this.rand = rng(opts.seed || 7);
    this.dt = 0.1;
    this.t = 0;
    this.nextId = 1;
    this.agents = [];
    this.spawnAt = [0, 0.8, 1.6, 2.4].map((x) => x);
    this.pedAt = 1;
    this.vehRate = opts.vehRate || 3.4;  // mean seconds between vehicles per arm
    this.pedRate = opts.pedRate || 4.5;
    // ANALYTICS state
    this.active = new Map();
    this.events = [];
    this.collisions = 0;
    this.collided = new Set();
    this.counts = {};
    for (const k in CLASSES) this.counts[k] = 0;
    this.heat = new Float32Array(30 * 30); // 2 m cells over 60 x 60 m
    this.cells = new Map();
    this.petPairs = new Set();
    this.uplinkBytes = 0;
  }

  Sim.prototype.exp = function (mean) { return -Math.log(1 - this.rand()) * mean; };
  Sim.prototype.pick = function () {
    let r = this.rand();
    for (const [k, w] of MIX) { if ((r -= w) < 0) return k; }
    return 'car';
  };

  Sim.prototype.spawn = function () {
    const R = this.rand;
    for (let arm = 0; arm < 4; arm++) {
      if (this.t < this.spawnAt[arm]) continue;
      const cls = this.pick();
      let off = 3;
      if (cls === 'cyc') off = 4.9;
      if (cls === 'tw') off = 3 + (R() * 2.4 - 1.1);
      if (cls === 'bus') off = 3.2;
      const tr = R();
      const turn = tr < 0.6 ? 0 : tr < 0.8 ? 1 : 2;
      const path = vehiclePath(arm, turn, off);
      const p0 = path.pts[0];
      const blocked = this.agents.some((o) => Math.hypot(o.p[0] - p0[0], o.p[1] - p0[1]) < 9);
      if (blocked) { this.spawnAt[arm] = this.t + 0.5; continue; }
      const C = CLASSES[cls];
      const vmax = C.v[0] + R() * (C.v[1] - C.v[0]);
      this.addAgent(cls, path, vmax, { react: 0.5 + R() * 0.9, antic: 1.6 + R() * 1.6, arm, turn });
      this.spawnAt[arm] = this.t + 0.9 + this.exp(this.vehRate);
    }
    if (this.t >= this.pedAt) {
      const arm = Math.floor(R() * 4), dir = R() < 0.5 ? 1 : -1;
      const path = pedPath(arm, dir, R() * 1.6 - 0.8);
      const C = CLASSES.ped;
      this.addAgent('ped', path, C.v[0] + R() * (C.v[1] - C.v[0]), { arm, react: 1.0 });
      this.pedAt = this.t + 0.5 + this.exp(this.pedRate);
    }
  };

  Sim.prototype.addAgent = function (cls, path, vmax, extra) {
    const a = Object.assign({ id: this.nextId++, cls, path, s: 0, vmax, v: vmax, braking: false, wait: 0 }, extra);
    const q = at(path, 0); a.p = q.p; a.h = q.h; a.vel = mul(q.h, a.v);
    this.agents.push(a);
    this.counts[cls]++;
  };

  // Constant-velocity time to collision of two discs (s), Infinity if none.
  function ttc(a, b) {
    const dx = b.p[0] - a.p[0], dy = b.p[1] - a.p[1];
    const vx = b.vel[0] - a.vel[0], vy = b.vel[1] - a.vel[1];
    const R = CLASSES[a.cls].r + CLASSES[b.cls].r;
    const c = dx * dx + dy * dy - R * R;
    if (c <= 0) return 0;
    const A = vx * vx + vy * vy, Bq = 2 * (dx * vx + dy * vy);
    if (A < 1e-6 || Bq >= 0) return Infinity;
    const disc = Bq * Bq - 4 * A * c;
    if (disc < 0) return Infinity;
    return (-Bq - Math.sqrt(disc)) / (2 * A);
  }

  Sim.prototype.step = function () {
    const dt = this.dt, A = this.agents;
    this.spawn();

    // ---- road-user behaviour (simulator only) ----
    for (const a of A) {
      const C = CLASSES[a.cls];
      let target = a.vmax;
      const dc = Math.hypot(a.p[0], a.p[1]);
      a.braking = false;
      if (a.cls === 'ped') {
        if (a.wait > 0) { a.wait -= dt; target = 0; }
        for (const o of A) {
          if (o === a || o.cls === 'ped') continue;
          const rel = [o.p[0] - a.p[0], o.p[1] - a.p[1]];
          if (Math.hypot(rel[0], rel[1]) > 14) continue;
          if (o.v < 1.5) continue;                       // walk past queued vehicles
          const t = ttc(a, o);
          if (t < 0.9) { a.wait = 0.6; target = 0; }
        }
        a.v = target;
      } else {
        if (this.fix && dc < 24) target = Math.min(target, 5.6);   // 20 km/h zone
        for (const o of A) {
          if (o === a) continue;
          const rx = o.p[0] - a.p[0], ry = o.p[1] - a.p[1];
          const ahead = rx * a.h[0] + ry * a.h[1];
          if (ahead <= 0 || ahead > 30) continue;
          const lat = Math.abs(rx * a.h[1] - ry * a.h[0]);
          const R = C.r + CLASSES[o.cls].r;
          const t = ttc(a, o);
          if (t > 0 && t < 0.45 && !(a.stuck > 5)) { target = 0; a.braking = true; continue; } // last-moment emergency stop
          // both see each other ahead (crossing paths): the one that came first goes
          const mutual = o.cls !== 'ped' && (-rx * o.h[0] - ry * o.h[1]) > 0 && a.id < o.id;
          if (mutual || a.stuck > 5) continue;
          if (lat < R + 0.3) {                                     // car following, ~2 s headway
            const vs = Math.max(0, (ahead - R - 2) / 2.0);
            if (vs < target) target = vs;
          }
          if (this.fix && o.cls === 'ped' && ahead < 14 && lat < 5) { // yield at priority crossing
            const vs = Math.max(0, (ahead - 4) / 1.2);
            if (vs < target) target = vs;
          }
          if (t > 0 && t < a.antic) target = Math.min(target, a.v * 0.5);    // sees it coming, eases off
          if (t > 0 && t < a.react) { target = 0; a.braking = true; }       // late evasive reaction
        }
        a.stuck = a.v < 0.3 ? (a.stuck || 0) + dt : 0;          // drivers inch out of gridlock
        const acc = 2.2, dec = a.braking ? 6.5 : 3.5;
        if (a.v < target) a.v = Math.min(target, a.v + acc * dt);
        else a.v = Math.max(target, a.v - dec * dt);
      }
    }
    for (const a of A) {
      a.s += a.v * dt;
      const q = at(a.path, a.s);
      a.p = q.p; a.h = q.h; a.vel = mul(q.h, a.v);
    }
    this.agents = A.filter((a) => a.s < a.path.len);
    this.t += dt;
    this.analyse();
  };

  // ======================= ANALYTICS (runs on the edge box) =======================
  Sim.prototype.analyse = function () {
    const A = this.agents.filter((a) => Math.hypot(a.p[0], a.p[1]) < FOV);
    const seen = new Set();
    for (let i = 0; i < A.length; i++) {
      for (let j = i + 1; j < A.length; j++) {
        const a = A[i], b = A[j];
        if (a.cls === 'ped' && b.cls === 'ped') continue;
        if (Math.hypot(a.p[0] - b.p[0], a.p[1] - b.p[1]) > 30) continue;
        const key = a.id < b.id ? a.id + ':' + b.id : b.id + ':' + a.id;
        const t = ttc(a, b);
        if (t === 0) {
          const rv = Math.hypot(a.vel[0] - b.vel[0], a.vel[1] - b.vel[1]);
          if (!this.collided.has(key)) { this.collided.add(key); if (rv > 1.5) this.collisions++; }
          continue;
        }
        if (t > TTC_MAX) continue;
        seen.add(key);
        // predicted point of collision, used for the heatmap
        const px = (a.p[0] + a.vel[0] * t + b.p[0] + b.vel[0] * t) / 2;
        const py = (a.p[1] + a.vel[1] * t + b.p[1] + b.vel[1] * t) / 2;
        let rec = this.active.get(key);
        if (!rec) {
          rec = { kind: 'TTC', t0: this.t, a: a.cls, b: b.cls, min: t, x: px, y: py, evasive: false,
                  speed: Math.max(a.v, b.v) };
          this.active.set(key, rec);
        }
        if (t < rec.min) { rec.min = t; rec.x = px; rec.y = py; }
        rec.speed = Math.max(rec.speed, a.v, b.v);
        if (a.braking || b.braking || a.wait > 0 || b.wait > 0) rec.evasive = true;
      }
    }
    for (const [key, rec] of this.active) {
      if (!seen.has(key)) { this.active.delete(key); this.emit(rec); }
    }
    // PET: the same 1 m cell crossed by two road users from different directions
    for (const a of A) {
      if (Math.abs(a.p[0]) > 12 || Math.abs(a.p[1]) > 12) { a.cell = null; continue; }
      const cell = Math.floor(a.p[0]) + ',' + Math.floor(a.p[1]);
      if (cell === a.cell) continue;
      if (a.cell) this.cells.set(a.cell, { id: a.id, cls: a.cls, t: this.t, h: a.h });
      const last = this.cells.get(cell);
      if (last && last.id !== a.id && this.t - last.t < PET_MAX &&
          Math.abs(last.h[0] * a.h[0] + last.h[1] * a.h[1]) < 0.7) {
        const key = Math.min(a.id, last.id) + ':' + Math.max(a.id, last.id);
        if (!this.petPairs.has(key)) {
          this.petPairs.add(key);
          const [cx, cy] = cell.split(',').map(Number);
          this.emit({ kind: 'PET', t0: this.t, a: last.cls, b: a.cls, min: this.t - last.t,
                      x: cx + 0.5, y: cy + 0.5, evasive: false, speed: a.v });
        }
      }
      a.cell = cell;
    }
  };

  Sim.prototype.emit = function (rec) {
    // Traffic Conflict Technique: a conflict needs real approach speed (> ~11 km/h);
    // slow jostling in a queue is not one.
    if (rec.speed < 3) return;
    rec.sev = rec.min < (rec.kind === 'PET' ? 0.5 : TTC_SEVERE) ? 'severe' : 'serious';
    this.events.push(rec);
    this.uplinkBytes += 24; // packed record: time, kind, 2 classes, value, x, y, speed, flags
    const gx = Math.floor((rec.x + 30) / 2), gy = Math.floor((rec.y + 30) / 2);
    if (gx >= 0 && gx < 30 && gy >= 0 && gy < 30) this.heat[gy * 30 + gx] += rec.sev === 'severe' ? 2 : 1;
  };

  Sim.prototype.summary = function () {
    const users = Object.values(this.counts).reduce((s, x) => s + x, 0);
    const ttcEv = this.events.filter((e) => e.kind === 'TTC');
    const sev = this.events.filter((e) => e.sev === 'severe').length;
    const vru = this.events.filter((e) => ['ped', 'cyc', 'tw'].includes(e.a) || ['ped', 'cyc', 'tw'].includes(e.b)).length;
    return {
      minutes: this.t / 60, users, conflicts: this.events.length, ttc: ttcEv.length,
      pet: this.events.length - ttcEv.length, severe: sev, vru, collisions: this.collisions,
      per1000: users ? (1000 * this.events.length) / users : 0,
      uplinkBytes: this.uplinkBytes,
      videoBytes: (this.t * 4e6) / 8, // 1080p stream at 4 Mbit/s
    };
  };

  const api = { Sim, CLASSES, ARMS, CW, B, FOV, TTC_MAX, TTC_SEVERE, PET_MAX, leftN, ttc };
  if (typeof module !== 'undefined' && module.exports) module.exports = api;
  else root.SJ = api;
})(typeof window !== 'undefined' ? window : globalThis);
