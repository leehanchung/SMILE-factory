"""Shared 16-bit Super Bomberman (SNES) HTML5 Canvas renderer JS.

Used by both `web_game.py` (`pommerman-web`) and `replay.py` (`replay.html`) so live
matches, play-vs-bots games, and offline replays all share the same vibrant, crisp
Super Bomberman arcade visuals with zero external assets or CDNs.
"""
from __future__ import annotations

SUPER_BOMBERMAN_RENDERER_JS = r"""
// =========================================================================
// 16-BIT SUPER BOMBERMAN (SNES) CANVAS RENDERER
// =========================================================================
const SB_PALETTE = [
  // Seat 0: Classic White Bomber (White helmet, Sky-Blue suit, Pink-Cyan bobble)
  { name: 'White', helmet: '#f8fafc', helmetShade: '#cbd5e1', suit: '#0284c7', suitDark: '#0369a1', trim: '#38bdf8', bobble: '#f472b6', boot: '#0284c7', ring: '#38bdf8' },
  // Seat 1: Classic Red/Black Bomber (Crimson helmet/suit, Gold trim)
  { name: 'Red',   helmet: '#ef4444', helmetShade: '#b91c1c', suit: '#dc2626', suitDark: '#991b1b', trim: '#fb7185', bobble: '#facc15', boot: '#991b1b', ring: '#fb7185' },
  // Seat 2: Classic Green Bomber (Emerald helmet/suit, Lime trim)
  { name: 'Green', helmet: '#22c55e', helmetShade: '#15803d', suit: '#16a34a', suitDark: '#166534', trim: '#4ade80', bobble: '#fde047', boot: '#15803d', ring: '#34d399' },
  // Seat 3: Classic Gold Bomber (Sunny Gold helmet/suit, Orange boots)
  { name: 'Gold',  helmet: '#facc15', helmetShade: '#ca8a04', suit: '#eab308', suitDark: '#a16207', trim: '#fde047', bobble: '#fb923c', boot: '#ea580c', ring: '#fbbf24' },
];

function sbRoundRect(c, x, y, w, h, r) {
  const rr = Math.min(r, w / 2, h / 2);
  c.beginPath();
  c.moveTo(x + rr, y);
  c.arcTo(x + w, y, x + w, y + h, rr);
  c.arcTo(x + w, y + h, x, y + h, rr);
  c.arcTo(x, y + h, x, y, rr);
  c.arcTo(x, y, x + w, y, rr);
  c.closePath();
}

function sbDrawStadiumFrame(ctx, W, pad, boardPx, N, cell, showCoords) {
  // Outer chunky SNES metallic battle arena wall
  const grad = ctx.createLinearGradient(0, 0, W, W);
  grad.addColorStop(0, '#64748b');
  grad.addColorStop(0.5, '#475569');
  grad.addColorStop(1, '#334155');
  ctx.fillStyle = grad;
  ctx.fillRect(0, 0, W, W);

  // Outer raised bevel
  ctx.fillStyle = 'rgba(226, 232, 240, 0.32)';
  ctx.fillRect(0, 0, W, 3);
  ctx.fillRect(0, 0, 3, W);
  ctx.fillStyle = 'rgba(15, 23, 42, 0.65)';
  ctx.fillRect(0, W - 3, W, 3);
  ctx.fillRect(W - 3, 0, 3, W);

  // Recessed stadium rim around the green turf
  ctx.fillStyle = '#1e293b';
  ctx.fillRect(pad - 4, pad - 4, boardPx + 8, boardPx + 8);
  ctx.strokeStyle = '#94a3b8';
  ctx.lineWidth = 1.5;
  ctx.strokeRect(pad - 4.5, pad - 4.5, boardPx + 9, boardPx + 9);

  // 4 corner arcade rivets
  const boltOff = Math.max(8, pad * 0.48);
  for (const [bx, by] of [[boltOff, boltOff], [W - boltOff, boltOff], [boltOff, W - boltOff], [W - boltOff, W - boltOff]]) {
    ctx.beginPath(); ctx.arc(bx, by, 4.2, 0, Math.PI * 2);
    ctx.fillStyle = '#0f172a'; ctx.fill();
    ctx.beginPath(); ctx.arc(bx - 0.8, by - 0.8, 2.7, 0, Math.PI * 2);
    ctx.fillStyle = '#cbd5e1'; ctx.fill();
  }

  // Optional crisp coordinate rulers along top & left frame
  if (showCoords) {
    ctx.fillStyle = '#e2e8f0';
    ctx.font = '800 10px ui-monospace, SFMono-Regular, Menlo, monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    for (let i = 0; i < N; i++) {
      ctx.fillText(String(i), pad + (i + 0.5) * cell, pad * 0.45);
      ctx.fillText(String(i), pad * 0.45, pad + (i + 0.5) * cell);
    }
  }
}

function sbDrawHardBlock(ctx, x, y, cell) {
  // 2.5D Super Bomberman riveted steel pillar block
  const m = Math.max(1, cell * 0.03);
  const w = cell - m * 2;
  const h = cell - m * 2;
  const lip = Math.max(4, cell * 0.16);

  // Dark crisp SNES outline
  ctx.fillStyle = '#0f172a';
  sbRoundRect(ctx, x + m, y + m, w, h, 4);
  ctx.fill();

  // Bottom 2.5D shaded front face
  ctx.fillStyle = '#475569';
  sbRoundRect(ctx, x + m + 1.5, y + m + 1.5, w - 3, h - 3, 3);
  ctx.fill();

  // Top raised metallic face
  const topH = h - lip;
  const tg = ctx.createLinearGradient(x, y, x + w, y + topH);
  tg.addColorStop(0, '#e2e8f0');
  tg.addColorStop(0.55, '#94a3b8');
  tg.addColorStop(1, '#64748b');
  ctx.fillStyle = tg;
  sbRoundRect(ctx, x + m + 1.5, y + m + 1.5, w - 3, topH, 3);
  ctx.fill();

  // Inner embossed bevel panel
  const inset = Math.max(4, cell * 0.14);
  ctx.fillStyle = '#cbd5e1';
  ctx.fillRect(x + m + inset, y + m + inset, w - inset * 2, Math.max(4, topH - inset * 1.8));
  ctx.fillStyle = 'rgba(255,255,255,0.55)';
  ctx.fillRect(x + m + inset, y + m + inset, w - inset * 2, 2);
  ctx.fillRect(x + m + inset, y + m + inset, 2, Math.max(4, topH - inset * 1.8));

  // Corner pixel rivets
  ctx.fillStyle = '#334155';
  const rOff = Math.max(4.5, cell * 0.13);
  for (const [rx, ry] of [
    [x + m + rOff, y + m + rOff],
    [x + cell - m - rOff, y + m + rOff],
    [x + m + rOff, y + m + topH - rOff * 0.6],
    [x + cell - m - rOff, y + m + topH - rOff * 0.6],
  ]) {
    ctx.fillRect(rx - 1, ry - 1, 2.2, 2.2);
  }
}

function sbDrawSoftBlock(ctx, x, y, cell, hiddenItem) {
  // 2.5D Super Bomberman warm masonry brick block
  const m = Math.max(1, cell * 0.035);
  const w = cell - m * 2;
  const h = cell - m * 2;
  const lip = Math.max(4, cell * 0.15);

  // Dark crisp outline
  ctx.fillStyle = '#291206';
  sbRoundRect(ctx, x + m, y + m, w, h, 4);
  ctx.fill();

  // Bottom shaded brick edge
  ctx.fillStyle = '#7c2d12';
  sbRoundRect(ctx, x + m + 1.5, y + m + 1.5, w - 3, h - 3, 3);
  ctx.fill();

  // Top face terracotta masonry
  const topH = h - lip;
  const bx = x + m + 1.5;
  const by = y + m + 1.5;
  const bw = w - 3;
  const bg = ctx.createLinearGradient(bx, by, bx, by + topH);
  bg.addColorStop(0, '#f59e0b');
  bg.addColorStop(0.25, '#d97706');
  bg.addColorStop(1, '#b45309');
  ctx.fillStyle = bg;
  sbRoundRect(ctx, bx, by, bw, topH, 3);
  ctx.fill();

  // Classic SNES staggered brick mortar lines + brick top highlights
  ctx.strokeStyle = '#6c240c';
  ctx.lineWidth = 1.5;
  const row1 = by + topH * 0.34;
  const row2 = by + topH * 0.68;
  ctx.beginPath();
  ctx.moveTo(bx, row1); ctx.lineTo(bx + bw, row1);
  ctx.moveTo(bx, row2); ctx.lineTo(bx + bw, row2);
  ctx.moveTo(bx + bw * 0.5, by); ctx.lineTo(bx + bw * 0.5, row1);
  ctx.moveTo(bx + bw * 0.25, row1); ctx.lineTo(bx + bw * 0.25, row2);
  ctx.moveTo(bx + bw * 0.75, row1); ctx.lineTo(bx + bw * 0.75, row2);
  ctx.moveTo(bx + bw * 0.5, row2); ctx.lineTo(bx + bw * 0.5, by + topH);
  ctx.stroke();

  // Bright amber brick top bevel highlights
  ctx.fillStyle = 'rgba(254, 243, 199, 0.42)';
  ctx.fillRect(bx + 2, by + 1, bw - 4, 2);
  ctx.fillRect(bx + 2, row1 + 1.5, bw - 4, 1.5);
  ctx.fillRect(bx + 2, row2 + 1.5, bw - 4, 1.5);

  // Optional God-view hidden power-up peek pill
  if (hiddenItem) {
    const pw = cell * 0.52, ph = cell * 0.38;
    const px = x + (cell - pw) / 2, py = y + (cell - ph) / 2 - 2;
    ctx.fillStyle = 'rgba(15, 23, 42, 0.85)';
    sbRoundRect(ctx, px, py, pw, ph, 4);
    ctx.fill();
    ctx.strokeStyle = hiddenItem.item === 6 ? '#38bdf8' : (hiddenItem.item === 7 ? '#fbbf24' : '#34d399');
    ctx.lineWidth = 1.2;
    ctx.stroke();
    ctx.fillStyle = ctx.strokeStyle;
    ctx.font = `800 ${Math.max(9, Math.round(cell * 0.24))}px ui-monospace, monospace`;
    ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
    ctx.fillText(hiddenItem.label, x + cell / 2, py + ph / 2 + 0.5);
  }
}

function sbDrawPowerup(ctx, x, y, cell, tile, nowMs) {
  // Classic SNES golden-framed arcade power-up tile
  const bob = Math.sin(nowMs / 240 + x * 0.1 + y * 0.1) * 1.6;
  const pad = cell * 0.12;
  const s = cell - pad * 2;
  const px = x + pad;
  const py = y + pad + bob;

  // Ground drop shadow
  ctx.fillStyle = 'rgba(0, 0, 0, 0.32)';
  sbRoundRect(ctx, px + 1, y + pad + 3, s, s, 6);
  ctx.fill();

  // Outer black border + bright SNES gold frame
  ctx.fillStyle = '#0f172a';
  sbRoundRect(ctx, px - 1.5, py - 1.5, s + 3, s + 3, 7);
  ctx.fill();
  ctx.fillStyle = '#facc15';
  sbRoundRect(ctx, px, py, s, s, 6);
  ctx.fill();

  // Inner colored tile field
  const bg = tile === 6 ? '#0369a1' : (tile === 7 ? '#c2410c' : '#047857');
  ctx.fillStyle = bg;
  sbRoundRect(ctx, px + 3, py + 3, s - 6, s - 6, 4);
  ctx.fill();

  const cx = px + s / 2;
  const cy = py + s / 2;

  if (tile === 6) {
    // Extra Bomb icon: mini black bomb + "+"
    ctx.fillStyle = '#0f172a';
    ctx.beginPath(); ctx.arc(cx - 2, cy + 2, s * 0.24, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = '#e0f2fe';
    ctx.beginPath(); ctx.arc(cx - 4.5, cy - 0.5, s * 0.07, 0, Math.PI * 2); ctx.fill();
    ctx.fillStyle = '#facc15';
    ctx.fillRect(cx + 3, cy - 8, 3, 9);
    ctx.fillRect(cx, cy - 5, 9, 3);
  } else if (tile === 7) {
    // Fire Up icon: layered crisp flame
    ctx.fillStyle = '#ef4444';
    ctx.beginPath();
    ctx.moveTo(cx, cy - s * 0.32);
    ctx.quadraticCurveTo(cx + s * 0.32, cy, cx + s * 0.2, cy + s * 0.28);
    ctx.lineTo(cx - s * 0.2, cy + s * 0.28);
    ctx.quadraticCurveTo(cx - s * 0.32, cy, cx, cy - s * 0.32);
    ctx.fill();
    ctx.fillStyle = '#fde047';
    ctx.beginPath();
    ctx.moveTo(cx, cy - s * 0.16);
    ctx.quadraticCurveTo(cx + s * 0.18, cy + s * 0.04, cx + s * 0.1, cy + s * 0.24);
    ctx.lineTo(cx - s * 0.1, cy + s * 0.24);
    ctx.quadraticCurveTo(cx - s * 0.18, cy + s * 0.04, cx, cy - s * 0.16);
    ctx.fill();
  } else {
    // Kick Boot icon: classic Bomberman boot + mini bomb
    ctx.fillStyle = '#f8fafc';
    ctx.strokeStyle = '#0f172a';
    ctx.lineWidth = 1.4;
    sbRoundRect(ctx, cx - s * 0.28, cy - s * 0.18, s * 0.26, s * 0.38, 3);
    ctx.fill(); ctx.stroke();
    sbRoundRect(ctx, cx - s * 0.28, cy + s * 0.05, s * 0.42, s * 0.18, 4);
    ctx.fill(); ctx.stroke();
    ctx.fillStyle = '#0f172a';
    ctx.beginPath(); ctx.arc(cx + s * 0.22, cy - s * 0.05, s * 0.13, 0, Math.PI * 2); ctx.fill();
  }
}

function sbDrawFlameTile(ctx, x, y, cell, r, c, flameSet, nowMs) {
  // Connected Super Bomberman cross-beam plasma fire
  const hasU = flameSet.has(`${r - 1},${c}`);
  const hasD = flameSet.has(`${r + 1},${c}`);
  const hasL = flameSet.has(`${r},${c - 1}`);
  const hasR = flameSet.has(`${r},${c + 1}`);
  const cx = x + cell / 2;
  const cy = y + cell / 2;
  const flick = 0.92 + 0.10 * Math.sin(nowMs / 48 + r * 2.1 + c * 3.7);

  const layers = [
    { col: '#dc2626', w: cell * 0.78 * flick },
    { col: '#f97316', w: cell * 0.62 * flick },
    { col: '#facc15', w: cell * 0.44 * flick },
    { col: '#fefce8', w: cell * 0.24 * flick },
  ];

  for (const ly of layers) {
    ctx.fillStyle = ly.col;
    const hw = ly.w / 2;
    // Center blast hub
    ctx.beginPath();
    ctx.arc(cx, cy, hw * 1.05, 0, Math.PI * 2);
    ctx.fill();
    // Seamless beam connectors to neighboring flame cells
    if (hasU) ctx.fillRect(cx - hw, y, ly.w, cell / 2);
    if (hasD) ctx.fillRect(cx - hw, cy, ly.w, cell / 2);
    if (hasL) ctx.fillRect(x, cy - hw, cell / 2, ly.w);
    if (hasR) ctx.fillRect(cx, cy - hw, cell / 2, ly.w);
    // If isolated single flame tile, draw crisp mini cross starburst
    if (!hasU && !hasD && !hasL && !hasR) {
      sbRoundRect(ctx, cx - hw * 1.25, cy - hw * 0.7, hw * 2.5, hw * 1.4, hw * 0.7);
      ctx.fill();
      sbRoundRect(ctx, cx - hw * 0.7, cy - hw * 1.25, hw * 1.4, hw * 2.5, hw * 0.7);
      ctx.fill();
    }
  }
}

function sbDrawBomb(ctx, x, y, cell, b, nowMs) {
  const cx = x + cell / 2;
  const cy = y + cell * 0.54;
  const freq = Math.max(55, 220 - (10 - b.life) * 18);
  const wave = Math.sin(nowMs / freq);
  const sx = 1 + (b.life <= 2 ? 0.12 : 0.06) * wave;
  const sy = 1 - (b.life <= 2 ? 0.10 : 0.05) * wave;
  const rad = cell * 0.34;
  const pal = SB_PALETTE[b.owner] || SB_PALETTE[0];

  // Ground shadow + subtle owner color ring
  ctx.fillStyle = 'rgba(0, 0, 0, 0.38)';
  ctx.beginPath(); ctx.ellipse(cx, y + cell * 0.86, rad * 0.95, rad * 0.32, 0, 0, Math.PI * 2); ctx.fill();
  ctx.strokeStyle = pal.ring;
  ctx.lineWidth = 2;
  ctx.beginPath(); ctx.ellipse(cx, y + cell * 0.85, rad * 1.02, rad * 0.36, 0, 0, Math.PI * 2); ctx.stroke();

  ctx.save();
  ctx.translate(cx, cy);
  ctx.scale(sx, sy);

  // Brass fuse collar cap on top
  ctx.fillStyle = '#0f172a';
  sbRoundRect(ctx, -rad * 0.32, -rad * 1.15, rad * 0.64, rad * 0.34, 2);
  ctx.fill();
  ctx.fillStyle = '#94a3b8';
  ctx.fillRect(-rad * 0.22, -rad * 1.08, rad * 0.44, rad * 0.2);

  // Fuse cord
  ctx.strokeStyle = '#fde68a';
  ctx.lineWidth = 2.2;
  ctx.beginPath();
  ctx.moveTo(0, -rad * 1.12);
  ctx.quadraticCurveTo(rad * 0.35, -rad * 1.48, rad * 0.62, -rad * 1.25);
  ctx.stroke();

  // Plump glossy SNES bomb sphere (flashes crimson on T<=2!)
  const hotFlash = b.life <= 2 && wave > 0;
  const bg = ctx.createRadialGradient(-rad * 0.32, -rad * 0.34, 1.5, 0, 0, rad);
  if (hotFlash) {
    bg.addColorStop(0, '#fca5a5');
    bg.addColorStop(0.45, '#dc2626');
    bg.addColorStop(1, '#450a0a');
  } else {
    bg.addColorStop(0, '#475569');
    bg.addColorStop(0.45, '#1e293b');
    bg.addColorStop(1, '#020617');
  }
  ctx.fillStyle = bg;
  ctx.beginPath(); ctx.arc(0, 0, rad, 0, Math.PI * 2); ctx.fill();
  ctx.strokeStyle = '#020617';
  ctx.lineWidth = 2;
  ctx.stroke();

  // Classic SNES crescent glossy shine
  ctx.fillStyle = 'rgba(255, 255, 255, 0.85)';
  ctx.beginPath();
  ctx.ellipse(-rad * 0.36, -rad * 0.34, rad * 0.2, rad * 0.12, -0.65, 0, Math.PI * 2);
  ctx.fill();

  // Rotating starburst spark at fuse tip
  const spX = rad * 0.64, spY = -rad * 1.25;
  const rot = nowMs / 90;
  ctx.save();
  ctx.translate(spX, spY);
  ctx.rotate(rot);
  ctx.fillStyle = b.life <= 2 ? '#f43f5e' : '#f97316';
  for (let i = 0; i < 6; i++) {
    ctx.rotate(Math.PI / 3);
    ctx.fillRect(-1.2, -6.5, 2.4, 13);
  }
  ctx.fillStyle = '#fefce8';
  ctx.beginPath(); ctx.arc(0, 0, 3.2, 0, Math.PI * 2); ctx.fill();
  ctx.restore();

  // Crisp countdown number inside bomb
  ctx.fillStyle = b.life <= 2 ? '#fef08a' : '#f8fafc';
  ctx.font = `900 ${Math.max(11, Math.round(cell * 0.32))}px ui-monospace, monospace`;
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(String(b.life), 0, 2);

  ctx.restore();

  // Kicked bomb directional motion badge
  if (b.dir >= 1 && b.dir <= 4) {
    const arrow = ['', '▲', '▼', '◀', '▶'][b.dir];
    ctx.fillStyle = '#38bdf8';
    ctx.font = `900 ${Math.max(10, Math.round(cell * 0.26))}px system-ui`;
    ctx.textAlign = 'center';
    ctx.fillText(arrow, cx, y + cell * 0.18);
  }
}

function sbDrawBomberman(ctx, x, y, cell, agent, dir, nowMs, opts) {
  const pal = SB_PALETTE[agent.id] || SB_PALETTE[0];
  const cx = x + cell / 2;
  const cy = y + cell * 0.56;
  const isHuman = opts && opts.humanSeat === agent.id;
  const isSelected = opts && opts.selectedSeat === agent.id;
  const isWinner = opts && opts.isWinner;

  if (!agent.alive) {
    // Subtle arcade KO marker
    ctx.save();
    ctx.globalAlpha = 0.45;
    ctx.strokeStyle = pal.ring;
    ctx.lineWidth = 3;
    ctx.beginPath();
    ctx.moveTo(cx - cell * 0.18, cy - cell * 0.18);
    ctx.lineTo(cx + cell * 0.18, cy + cell * 0.18);
    ctx.moveTo(cx + cell * 0.18, cy - cell * 0.18);
    ctx.lineTo(cx - cell * 0.18, cy + cell * 0.18);
    ctx.stroke();
    ctx.restore();
    return;
  }

  const walk = Math.sin(nowMs / 170 + agent.id * 1.7);
  const bob = Math.abs(walk) * 2.0;

  // Ground contact shadow
  ctx.fillStyle = 'rgba(0, 0, 0, 0.36)';
  ctx.beginPath();
  ctx.ellipse(cx, y + cell * 0.88, cell * 0.30, cell * 0.11, 0, 0, Math.PI * 2);
  ctx.fill();

  // Selection / Human highlight ring on turf
  if (isSelected || isHuman) {
    ctx.strokeStyle = isHuman ? '#fef08a' : '#ffffff';
    ctx.lineWidth = 2.2;
    ctx.beginPath();
    ctx.ellipse(cx, y + cell * 0.87, cell * 0.38, cell * 0.15, 0, 0, Math.PI * 2);
    ctx.stroke();
  }

  ctx.save();
  ctx.translate(cx, cy - bob);

  // 1. Boots (2-frame waddle)
  const fL = walk * 2.2;
  const fR = -walk * 2.2;
  ctx.fillStyle = pal.boot;
  ctx.strokeStyle = '#0f172a';
  ctx.lineWidth = 1.8;
  ctx.beginPath(); ctx.ellipse(-cell * 0.14, cell * 0.28 + fL * 0.35, cell * 0.12, cell * 0.08, 0, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
  ctx.beginPath(); ctx.ellipse( cell * 0.14, cell * 0.28 + fR * 0.35, cell * 0.12, cell * 0.08, 0, 0, Math.PI * 2); ctx.fill(); ctx.stroke();

  // 2. Jumpsuit Torso + Belt + Gold Buckle
  const bodyW = cell * 0.44, bodyH = cell * 0.28;
  ctx.fillStyle = pal.suit;
  sbRoundRect(ctx, -bodyW / 2, cell * 0.02, bodyW, bodyH, 6);
  ctx.fill();
  ctx.stroke();
  // Dark belt
  ctx.fillStyle = '#0f172a';
  ctx.fillRect(-bodyW / 2 + 1, cell * 0.15, bodyW - 2, cell * 0.07);
  // Gold belt buckle
  ctx.fillStyle = '#facc15';
  ctx.fillRect(-cell * 0.06, cell * 0.145, cell * 0.12, cell * 0.08);

  // 3. Oversized rounded Bomberman mittens
  ctx.fillStyle = pal.bobble;
  ctx.beginPath(); ctx.arc(-cell * 0.28, cell * 0.12 + fR * 0.35, cell * 0.095, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
  ctx.beginPath(); ctx.arc( cell * 0.28, cell * 0.12 + fL * 0.35, cell * 0.095, 0, Math.PI * 2); ctx.fill(); ctx.stroke();

  // 4. Bouncy Super Bomberman Antenna Stem + Pom-Pom Bobble
  const bobbleTilt = Math.sin(nowMs / 190 + agent.id) * 2.8;
  ctx.strokeStyle = '#0f172a';
  ctx.lineWidth = 2.4;
  ctx.beginPath();
  ctx.moveTo(0, -cell * 0.34);
  ctx.quadraticCurveTo(bobbleTilt * 0.8, -cell * 0.48, bobbleTilt, -cell * 0.52);
  ctx.stroke();
  ctx.fillStyle = pal.bobble;
  ctx.beginPath();
  ctx.arc(bobbleTilt, -cell * 0.54, cell * 0.10, 0, Math.PI * 2);
  ctx.fill();
  ctx.lineWidth = 1.6;
  ctx.stroke();
  // Tiny glossy highlight on bobble
  ctx.fillStyle = 'rgba(255,255,255,0.75)';
  ctx.beginPath(); ctx.arc(bobbleTilt - 2, -cell * 0.56, cell * 0.03, 0, Math.PI * 2); ctx.fill();

  // 5. Iconic Round Super Bomberman Helmet
  const headR = cell * 0.29;
  const hg = ctx.createRadialGradient(-headR * 0.3, -cell * 0.22, 1.5, 0, -cell * 0.12, headR * 1.1);
  hg.addColorStop(0, pal.helmet);
  hg.addColorStop(0.75, pal.helmet);
  hg.addColorStop(1, pal.helmetShade);
  ctx.fillStyle = hg;
  ctx.beginPath();
  ctx.ellipse(0, -cell * 0.12, headR * 1.06, headR * 0.94, 0, 0, Math.PI * 2);
  ctx.fill();
  ctx.strokeStyle = '#0f172a';
  ctx.lineWidth = 2;
  ctx.stroke();

  // 6. Face Plate & Signature Vertical Oval Eyes (| |) shifted by facing direction
  // dir: 1=Up (back of helmet), 2=Down (front), 3=Left, 4=Right
  if (dir !== 1) {
    const shiftX = dir === 3 ? -cell * 0.09 : (dir === 4 ? cell * 0.09 : 0);
    const faceW = cell * 0.38;
    const faceH = cell * 0.25;
    ctx.fillStyle = '#fed7aa';
    sbRoundRect(ctx, -faceW / 2 + shiftX, -cell * 0.23, faceW, faceH, 6);
    ctx.fill();
    ctx.strokeStyle = '#9a3412';
    ctx.lineWidth = 1.1;
    ctx.stroke();

    // Tall vertical black oval SNES eyes
    ctx.fillStyle = '#0f172a';
    const eyeSep = cell * 0.085;
    const eyeY = -cell * 0.11;
    ctx.beginPath(); ctx.ellipse(-eyeSep + shiftX, eyeY, cell * 0.034, cell * 0.075, 0, 0, Math.PI * 2); ctx.fill();
    ctx.beginPath(); ctx.ellipse( eyeSep + shiftX, eyeY, cell * 0.034, cell * 0.075, 0, 0, Math.PI * 2); ctx.fill();
    // Tiny eye glint
    ctx.fillStyle = '#ffffff';
    ctx.fillRect(-eyeSep + shiftX - 1, eyeY - cell * 0.045, 1.8, 2.2);
    ctx.fillRect( eyeSep + shiftX - 1, eyeY - cell * 0.045, 1.8, 2.2);
  }

  ctx.restore();

  // Crisp Seat tag badge below feet
  const tag = isHuman ? 'YOU' : `P${agent.id + 1}`;
  const tw = isHuman ? 26 : 20;
  ctx.fillStyle = 'rgba(15, 23, 42, 0.88)';
  sbRoundRect(ctx, cx - tw / 2, y + cell * 0.78, tw, 12, 4);
  ctx.fill();
  ctx.strokeStyle = pal.ring;
  ctx.lineWidth = 1;
  ctx.stroke();
  ctx.fillStyle = isHuman ? '#fef08a' : '#f8fafc';
  ctx.font = '800 8.5px ui-monospace, monospace';
  ctx.textAlign = 'center';
  ctx.textBaseline = 'middle';
  ctx.fillText(tag, cx, y + cell * 0.78 + 6.5);

  // Winner Crown
  if (isWinner) {
    ctx.fillStyle = '#facc15';
    ctx.strokeStyle = '#78350f';
    ctx.lineWidth = 1.2;
    ctx.font = '900 14px system-ui';
    ctx.fillText('👑', cx, y - 2);
  }

  // Radio Speech Bubble
  if (opts && opts.radio && (opts.radio[0] !== 0 || opts.radio[1] !== 0)) {
    const txt = `[${opts.radio[0]},${opts.radio[1]}]`;
    ctx.fillStyle = 'rgba(30, 27, 75, 0.94)';
    sbRoundRect(ctx, cx - 18, y - 10, 36, 14, 5);
    ctx.fill();
    ctx.strokeStyle = '#a5b4fc';
    ctx.lineWidth = 1.2;
    ctx.stroke();
    ctx.fillStyle = '#eef2ff';
    ctx.font = '800 9px ui-monospace, monospace';
    ctx.textAlign = 'center';
    ctx.textBaseline = 'middle';
    ctx.fillText(txt, cx, y - 3);
  }
}

function renderSuperBombermanBoard(ctx, canvas, frame, cfg, nowMs, opts) {
  const N = (cfg && cfg.board_size) || 11;
  const dpr = Math.min(window.devicePixelRatio || 1, 2);
  const cssSize = canvas.clientWidth || 560;
  const targetPx = Math.round(cssSize * dpr);
  if (canvas.width !== targetPx || canvas.height !== targetPx) {
    canvas.width = targetPx;
    canvas.height = targetPx;
  }

  ctx.save();
  ctx.scale(dpr, dpr);
  const W = cssSize;
  const showCoords = opts.showCoords !== false;
  const pad = showCoords ? 24 : 14;
  const boardPx = W - pad * 2;
  const cell = boardPx / N;

  sbDrawStadiumFrame(ctx, W, pad, boardPx, N, cell, showCoords);

  if (!frame) {
    ctx.fillStyle = '#f1f5f9';
    ctx.font = '700 14px system-ui';
    ctx.textAlign = 'center';
    ctx.fillText('Loading Super Bomberman Arena...', W / 2, W / 2);
    ctx.restore();
    return;
  }

  const povSeat = opts.povSeat !== undefined ? opts.povSeat : null;
  const povAgent = povSeat !== null ? frame.agents[povSeat] : null;
  const viewRad = (cfg && cfg.agent_view_size) || 4;
  const isVisible = (r, c) => {
    if (povAgent === null) return true;
    if (!povAgent.alive) return false;
    return Math.abs(r - povAgent.r) <= viewRad && Math.abs(c - povAgent.c) <= viewRad;
  };

  const dangerMap = new Map();
  if (opts.showDanger) {
    for (const [r, c, eta] of (frame.danger || [])) dangerMap.set(`${r},${c}`, eta);
  }
  const hiddenMap = new Map();
  if (povSeat === null && opts.showHidden) {
    for (const h of (frame.hidden_items || [])) hiddenMap.set(`${h.r},${h.c}`, h);
  }
  const flameSet = new Set();
  for (const fl of (frame.flames || [])) {
    if (isVisible(fl.r, fl.c)) flameSet.add(`${fl.r},${fl.c}`);
  }
  for (let r = 0; r < N; r++) {
    for (let c = 0; c < N; c++) {
      if (frame.board[r][c] === 4 && isVisible(r, c)) flameSet.add(`${r},${c}`);
    }
  }

  const pulse = 0.5 + 0.5 * Math.sin(nowMs / 150);

  // PASS 1: Vibrant Super Bomberman green checkerboard grass turf + 2.5D cast shadows
  for (let r = 0; r < N; r++) {
    for (let c = 0; c < N; c++) {
      const x = pad + c * cell;
      const y = pad + r * cell;
      const vis = isVisible(r, c);
      if (!vis) {
        ctx.fillStyle = (r + c) % 2 === 0 ? '#111827' : '#0f172a';
        ctx.fillRect(x, y, cell, cell);
        continue;
      }

      // Lush SNES emerald checkerboard turf
      ctx.fillStyle = (r + c) % 2 === 0 ? '#31ad43' : '#299839';
      ctx.fillRect(x, y, cell, cell);

      // Subtle grass texture tuft dots on light tiles
      if ((r + c) % 2 === 0) {
        ctx.fillStyle = 'rgba(255, 255, 255, 0.08)';
        ctx.fillRect(x + cell * 0.22, y + cell * 0.30, 3, 2);
        ctx.fillRect(x + cell * 0.68, y + cell * 0.66, 3, 2);
      }

      // Signature SNES 2.5D top shadow cast from north wall/block
      const aboveSolid = (r === 0) || (frame.board[r - 1][c] === 1 || frame.board[r - 1][c] === 2);
      if (aboveSolid) {
        ctx.fillStyle = 'rgba(10, 48, 16, 0.34)';
        ctx.fillRect(x, y, cell, Math.max(4, cell * 0.18));
      }
      if (c === 0) {
        ctx.fillStyle = 'rgba(10, 48, 16, 0.22)';
        ctx.fillRect(x, y, Math.max(3, cell * 0.10), cell);
      }
    }
  }

  // PASS 2: Blocks (Hard Rigid + Soft Destructible Brick) & Power-Ups & Danger ETA
  for (let r = 0; r < N; r++) {
    for (let c = 0; c < N; c++) {
      if (!isVisible(r, c)) continue;
      const x = pad + c * cell;
      const y = pad + r * cell;
      const tile = frame.board[r][c];

      if (tile === 1) {
        sbDrawHardBlock(ctx, x, y, cell);
      } else if (tile === 2) {
        sbDrawSoftBlock(ctx, x, y, cell, hiddenMap.get(`${r},${c}`) || null);
      } else if (tile === 6 || tile === 7 || tile === 8) {
        sbDrawPowerup(ctx, x, y, cell, tile, nowMs);
      }

      // Crisp Blast Projection Danger Overlay
      const eta = dangerMap.get(`${r},${c}`);
      if (eta !== undefined && tile !== 1) {
        const urgent = eta <= 1;
        ctx.fillStyle = urgent
          ? `rgba(239, 68, 68, ${(0.34 + 0.18 * pulse).toFixed(2)})`
          : `rgba(250, 204, 21, ${(0.20 + 0.08 * pulse).toFixed(2)})`;
        ctx.fillRect(x + 2, y + 2, cell - 4, cell - 4);
        ctx.strokeStyle = urgent ? 'rgba(254, 202, 202, 0.9)' : 'rgba(254, 240, 138, 0.75)';
        ctx.lineWidth = urgent ? 2 : 1;
        ctx.strokeRect(x + 2.5, y + 2.5, cell - 5, cell - 5);
        // Tiny corner fuse badge
        ctx.fillStyle = 'rgba(15, 23, 42, 0.82)';
        sbRoundRect(ctx, x + cell - 19, y + 2, 17, 11, 3);
        ctx.fill();
        ctx.fillStyle = urgent ? '#fda4af' : '#fde047';
        ctx.font = '800 8px ui-monospace, monospace';
        ctx.textAlign = 'center'; ctx.textBaseline = 'middle';
        ctx.fillText(`T${eta}`, x + cell - 10.5, y + 7.5);
      }
    }
  }

  // PASS 3: Move-Assist safe dots for human player
  if (opts.hints && opts.hints.length && opts.showHints) {
    for (const h of opts.hints) {
      if (!h.valid || h.action < 1 || h.action > 4) continue;
      const [tr, tc] = h.target;
      const tx = pad + (tc + 0.5) * cell;
      const ty = pad + (tr + 0.5) * cell;
      const risky = h.danger_eta !== null && h.danger_eta <= 2;
      ctx.beginPath();
      ctx.arc(tx, ty, cell * 0.14, 0, Math.PI * 2);
      ctx.fillStyle = risky ? 'rgba(244, 63, 94, 0.85)' : 'rgba(254, 240, 138, 0.85)';
      ctx.fill();
      ctx.strokeStyle = '#0f172a';
      ctx.lineWidth = 1.5;
      ctx.stroke();
    }
  }

  // PASS 4: Connected Super Bomberman Cross-Beam Flames
  for (const key of flameSet) {
    const [r, c] = key.split(',').map(Number);
    sbDrawFlameTile(ctx, pad + c * cell, pad + r * cell, cell, r, c, flameSet, nowMs);
  }

  // PASS 5: Bombs
  for (const b of (frame.bombs || [])) {
    if (!isVisible(b.r, b.c)) continue;
    sbDrawBomb(ctx, pad + b.c * cell, pad + b.r * cell, cell, b, nowMs);
  }

  // PASS 6: Bomberman Sprites (sorted top-to-bottom by row for 2.5D overlap!)
  const sortedAgents = [...(frame.agents || [])].sort((a, b) => a.r - b.r);
  for (const a of sortedAgents) {
    if (!isVisible(a.r, a.c)) continue;
    const dir = (opts.lastDir && opts.lastDir[a.id]) || 2;
    const rad = (frame.radio && frame.radio[a.id]) || null;
    const isWinner = Boolean(opts.winners && opts.winners.includes(a.id));
    sbDrawBomberman(ctx, pad + a.c * cell, pad + a.r * cell, cell, a, dir, nowMs, {
      humanSeat: opts.humanSeat,
      selectedSeat: opts.selectedSeat,
      isWinner,
      radio: rad,
    });
  }

  // PASS 7: Fog-of-War viewport frame
  if (povAgent && povAgent.alive) {
    const r0 = Math.max(0, povAgent.r - viewRad);
    const c0 = Math.max(0, povAgent.c - viewRad);
    const r1 = Math.min(N - 1, povAgent.r + viewRad);
    const c1 = Math.min(N - 1, povAgent.c + viewRad);
    ctx.strokeStyle = (SB_PALETTE[povAgent.id] || SB_PALETTE[0]).ring;
    ctx.lineWidth = 2.5;
    ctx.setLineDash([6, 4]);
    ctx.strokeRect(pad + c0 * cell, pad + r0 * cell, (c1 - c0 + 1) * cell, (r1 - r0 + 1) * cell);
    ctx.setLineDash([]);
  }

  // PASS 8: Hover cell reticle
  if (opts.hoverCell) {
    const hx = pad + opts.hoverCell.c * cell;
    const hy = pad + opts.hoverCell.r * cell;
    ctx.strokeStyle = '#fef08a';
    ctx.lineWidth = 2.5;
    ctx.strokeRect(hx + 1.5, hy + 1.5, cell - 3, cell - 3);
  }

  // PASS 9: Arcade round rules — warn on tiles about to collapse, flash HURRY UP!
  const ri = roundInfo(cfg, frame.step);
  if (ri) {
    const pulse = 0.55 + 0.45 * Math.sin(nowMs / 120);
    for (const [r, c, eta] of ri.upcoming) {
      if (eta > 3 || !isVisible(r, c)) continue;
      const x = pad + c * cell, y = pad + r * cell;
      ctx.fillStyle = `rgba(239, 68, 68, ${0.18 + 0.22 * pulse * (4 - eta) / 3})`;
      ctx.fillRect(x + 1, y + 1, cell - 2, cell - 2);
      ctx.strokeStyle = `rgba(254, 202, 202, ${0.6 + 0.4 * pulse})`;
      ctx.lineWidth = 2;
      ctx.strokeRect(x + 2, y + 2, cell - 4, cell - 4);
      ctx.fillStyle = '#fff1f2';
      ctx.font = `800 ${Math.round(cell * 0.32)}px system-ui`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText(eta <= 1 ? '!' : String(eta), x + cell / 2, y + cell / 2);
    }
    if (ri.hurryUp && frame.step - ri.hurryUpStep < 6) {
      const bw = boardPx * 0.62, bh = cell * 1.25;
      const bx = pad + (boardPx - bw) / 2, by = pad + boardPx / 2 - bh / 2;
      ctx.fillStyle = 'rgba(127, 29, 29, 0.88)';
      sbRoundRect(ctx, bx, by, bw, bh, 12);
      ctx.fill();
      ctx.strokeStyle = '#fde047';
      ctx.lineWidth = 3;
      ctx.stroke();
      ctx.fillStyle = `rgba(254, 240, 138, ${0.75 + 0.25 * pulse})`;
      ctx.font = `900 ${Math.round(cell * 0.72)}px system-ui`;
      ctx.textAlign = 'center';
      ctx.textBaseline = 'middle';
      ctx.fillText('HURRY UP!', pad + boardPx / 2, by + bh / 2 + 1);
    }
  }

  ctx.restore();
}

// ---- Arcade round rules (mirrors pommerman_bench/core/round_rules.py) ----
function ringSpiral(N, rings) {
  const out = [];
  for (let k = 0; k < rings; k++) {
    const lo = k, hi = N - 1 - k;
    if (lo > hi) break;
    if (lo === hi) { out.push([lo, lo]); break; }
    for (let c = lo; c < hi; c++) out.push([lo, c]);
    for (let r = lo; r < hi; r++) out.push([r, hi]);
    for (let c = hi; c > lo; c--) out.push([hi, c]);
    for (let r = hi; r > lo; r--) out.push([r, lo]);
  }
  return out;
}

function roundInfo(cfg, step) {
  if (!cfg || cfg.hurry_up_step === undefined || cfg.hurry_up_step === null) return null;
  const N = cfg.board_size || 11;
  const maxSteps = cfg.max_steps || 120;
  const start = cfg.hurry_up_step;
  const tiles = ringSpiral(N, cfg.hurry_up_rings || 3);
  const window_ = Math.max(1, maxSteps - start);
  const s = step || 0;
  const upcoming = [];
  tiles.forEach(([r, c], i) => {
    const at = start + 1 + Math.floor(i * window_ / tiles.length);
    if (at > s) upcoming.push([r, c, at - s]);
  });
  const secs = cfg.round_seconds || 120;
  const left = Math.max(0, secs * (maxSteps - s) / maxSteps);
  const t = Math.max(0, Math.round(left));
  return {
    hurryUp: s >= start,
    hurryUpStep: start,
    timeLeftS: left,
    clock: `${Math.floor(t / 60)}:${String(t % 60).padStart(2, '0')}`,
    upcoming,
  };
}

function roundClockLabel(cfg, step) {
  const ri = roundInfo(cfg, step);
  if (!ri) return '';
  return ri.hurryUp ? `⏱ ${ri.clock} · HURRY UP!` : `⏱ ${ri.clock}`;
}
"""
