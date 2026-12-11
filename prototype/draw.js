// Draws the junction as the edge camera "sees" it: road users with tracker
// boxes, live conflict links, and the accumulated risk heatmap.
(function (root) {
  'use strict';
  const { CLASSES, ARMS, CW, B, FOV, leftN, ttc, TTC_MAX } = root.SJ;

  function drawScene(ctx, sim, o) {
    o = o || {};
    const W = o.w || ctx.canvas.width, H = o.h || ctx.canvas.height;
    const sc = o.scale || Math.min(W, H) / 64;   // pixels per metre
    ctx.save();
    ctx.translate(o.x || 0, o.y || 0);
    ctx.beginPath(); ctx.rect(0, 0, W, H); ctx.clip();
    ctx.fillStyle = '#2b3a2f'; ctx.fillRect(0, 0, W, H);
    ctx.translate(W / 2, H / 2); ctx.scale(sc, sc);

    // pavements and roads
    ctx.fillStyle = '#6c757d';
    ctx.fillRect(-60, -9, 120, 18); ctx.fillRect(-9, -60, 18, 120);
    ctx.fillStyle = '#343a40';
    ctx.fillRect(-60, -6.5, 120, 13); ctx.fillRect(-6.5, -60, 13, 120);
    // centre lines
    ctx.strokeStyle = '#f1c40f'; ctx.lineWidth = 0.18; ctx.setLineDash([2, 2]);
    ctx.beginPath();
    ctx.moveTo(-60, 0); ctx.lineTo(-B, 0); ctx.moveTo(B, 0); ctx.lineTo(60, 0);
    ctx.moveTo(0, -60); ctx.lineTo(0, -B); ctx.moveTo(0, B); ctx.lineTo(0, 60);
    ctx.stroke(); ctx.setLineDash([]);
    // crosswalks (raised and coloured when the fix is applied)
    for (const d of ARMS) {
      const n = leftN(d), c = [-d[0] * CW, -d[1] * CW];
      if (sim.fix) {
        ctx.fillStyle = 'rgba(214,40,40,0.55)';
        const w = Math.abs(d[0]) ? [3.4, 13] : [13, 3.4];
        ctx.fillRect(c[0] - w[0] / 2, c[1] - w[1] / 2, w[0], w[1]);
      }
      ctx.fillStyle = '#f8f9fa';
      for (let k = -6; k <= 6; k += 1.3) {
        const px = c[0] + n[0] * k, py = c[1] + n[1] * k;
        if (Math.abs(d[0])) ctx.fillRect(px - 1.3, py - 0.3, 2.6, 0.6);
        else ctx.fillRect(px - 0.3, py - 1.3, 0.6, 2.6);
      }
    }

    // risk heatmap
    if (o.heat !== false) {
      let mx = 0; for (const v of sim.heat) mx = Math.max(mx, v);
      if (mx > 0) {
        for (let gy = 0; gy < 30; gy++) for (let gx = 0; gx < 30; gx++) {
          const v = sim.heat[gy * 30 + gx]; if (!v) continue;
          const k = Math.sqrt(v / mx);
          ctx.fillStyle = `rgba(255,${Math.round(200 - 190 * k)},0,${0.15 + 0.55 * k})`;
          ctx.fillRect(gx * 2 - 30, gy * 2 - 30, 2, 2);
        }
      }
    }

    // camera field of view
    ctx.strokeStyle = 'rgba(76,201,240,0.35)'; ctx.lineWidth = 0.15; ctx.setLineDash([1, 1]);
    ctx.beginPath(); ctx.arc(0, 0, FOV, 0, Math.PI * 2); ctx.stroke(); ctx.setLineDash([]);

    // road users
    for (const a of sim.agents) {
      const C = CLASSES[a.cls];
      ctx.save(); ctx.translate(a.p[0], a.p[1]); ctx.rotate(Math.atan2(a.h[1], a.h[0]));
      ctx.fillStyle = C.col;
      if (a.cls === 'ped') { ctx.beginPath(); ctx.arc(0, 0, 0.4, 0, Math.PI * 2); ctx.fill(); }
      else {
        ctx.fillRect(-C.len / 2, -C.wid / 2, C.len, C.wid);
        if (a.braking) { ctx.fillStyle = '#ff2d2d'; ctx.fillRect(-C.len / 2 - 0.25, -C.wid / 2, 0.3, C.wid); }
      }
      ctx.restore();
      if (o.boxes !== false && Math.hypot(a.p[0], a.p[1]) < FOV) {
        const s = Math.max(C.len, C.wid) / 2 + 0.4;
        ctx.strokeStyle = 'rgba(76,201,240,0.85)'; ctx.lineWidth = 0.12;
        ctx.strokeRect(a.p[0] - s, a.p[1] - s, 2 * s, 2 * s);
      }
    }

    // live conflicts (pairs below the TTC threshold right now)
    const A = sim.agents.filter((a) => Math.hypot(a.p[0], a.p[1]) < FOV);
    for (let i = 0; i < A.length; i++) for (let j = i + 1; j < A.length; j++) {
      const a = A[i], b = A[j];
      if (a.cls === 'ped' && b.cls === 'ped') continue;
      if (Math.max(a.v, b.v) < 3) continue;
      const t = ttc(a, b);
      if (t <= 0 || t > TTC_MAX) continue;
      const sev = t < 0.75;
      ctx.strokeStyle = sev ? '#ff2d2d' : '#ffb703'; ctx.lineWidth = sev ? 0.35 : 0.22;
      ctx.beginPath(); ctx.moveTo(a.p[0], a.p[1]); ctx.lineTo(b.p[0], b.p[1]); ctx.stroke();
      if (o.labels !== false) {
        ctx.save(); ctx.scale(1 / sc, 1 / sc);
        ctx.font = `bold ${Math.round(sc * 1.4)}px Inter, Segoe UI, sans-serif`;
        ctx.fillStyle = sev ? '#ff2d2d' : '#ffb703';
        ctx.fillText('TTC ' + t.toFixed(1) + 's', ((a.p[0] + b.p[0]) / 2) * sc + 6, ((a.p[1] + b.p[1]) / 2) * sc - 6);
        ctx.restore();
      }
    }
    ctx.restore();
  }

  root.drawScene = drawScene;
})(typeof window !== 'undefined' ? window : globalThis);
