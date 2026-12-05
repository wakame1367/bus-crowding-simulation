#!/usr/bin/env python3
"""make_viewer.py — output/*.json から自己完結の可視化HTMLを生成する"""
import json
import os

HTML_TEMPLATE = r"""<!DOCTYPE html>
<html lang="ja">
<head>
<meta charset="utf-8">
<title>バス車内混雑シミュレーション — 協力率と遅延</title>
<style>
  body { font-family: sans-serif; margin: 20px; background: #f5f5f5; color: #222; }
  h1 { font-size: 20px; }
  h2 { font-size: 15px; margin: 18px 0 6px; }
  .panel { background: #fff; border: 1px solid #ddd; border-radius: 6px; padding: 14px; margin-bottom: 14px; }
  canvas { display: block; }
  .ctrl { margin: 8px 0; }
  .ctrl button, .ctrl select { font-size: 13px; padding: 4px 10px; margin-right: 6px; }
  input[type=range] { width: 480px; vertical-align: middle; }
  .legend span { display: inline-block; margin-right: 14px; font-size: 12px; }
  .dot { display: inline-block; width: 11px; height: 11px; border-radius: 50%; margin-right: 4px; vertical-align: -1px; }
  #metrics { font-family: monospace; font-size: 13px; white-space: pre; }
  table { border-collapse: collapse; font-size: 13px; }
  th, td { border: 1px solid #ccc; padding: 3px 10px; text-align: right; }
  th { background: #eee; }
  .note { font-size: 12px; color: #666; }
</style>
</head>
<body>
<h1>バス車内混雑シミュレーション（前乗り・後ろ降り）</h1>

<div class="panel">
  <h2>アニメーション</h2>
  <div class="ctrl">
    シナリオ:
    <select id="runSelect"></select>
    <button id="playBtn">再生</button>
    速度: <select id="speed">
      <option value="1">1x</option>
      <option value="2" selected>2x</option>
      <option value="4">4x</option>
      <option value="8">8x</option>
    </select>
  </div>
  <div class="ctrl">
    <input type="range" id="scrub" min="0" value="0">
  </div>
  <canvas id="cv" width="960" height="340"></canvas>
  <div id="metrics"></div>
  <div class="legend">
    <span><span class="dot" style="background:#3a7bd5"></span>協力的な乗客（奥へ進む・譲る）</span>
    <span><span class="dot" style="background:#e0713a"></span>非協力的な乗客（入口に留まる・動かない）</span>
    <span><span class="dot" style="background:#888"></span>リュック所持（縁が太い）</span>
    <span>黄色枠=支払い中 / 赤枠=降車しようとしている</span>
  </div>
  <div class="note">前ドア（左下）から乗車・運賃箱で支払い、後ドア（中央右下）から降車。車外の列は乗車待ち。</div>
</div>

<div class="panel">
  <h2>スイープ結果: 協力率 vs 遅延（各20シード）</h2>
  <canvas id="chart" width="960" height="300"></canvas>
  <div id="aggTable"></div>
  <div class="note">
    dwell = ドアが開いてから「降車完了」と「最後の乗客の支払い完了」の遅いほう。過剰時間 = 停車予定(20秒/停留所)を超えた分。
    行程: 4停留所（乗車 12/25/18/5人、降車 0/4/15/22人）、リュック率50%、現金率10%。
  </div>
</div>

<script>
const DATA = __DATA__;

// ---------- ユーティリティ ----------
function aggByRatio(rows) {
  const m = {};
  for (const r of rows) {
    (m[r.ratio] = m[r.ratio] || []).push(r);
  }
  return Object.keys(m).sort().map(k => {
    const arr = m[k];
    const mean = a => a.reduce((x, y) => x + y, 0) / a.length;
    return {
      ratio: parseFloat(k),
      dwell: mean(arr.map(r => r.total_dwell_sec)),
      excess: mean(arr.map(r => r.total_excess_sec)),
      dwells: arr.map(r => r.total_dwell_sec),
      squeezes: mean(arr.map(r => r.squeezes)),
      yields: mean(arr.map(r => r.yields)),
    };
  });
}

// ---------- アニメーション ----------
const CELL = 30, OX = 60, OY = 60;
const cv = document.getElementById('cv');
const ctx = cv.getContext('2d');
let curRun = null, frameIdx = 0, playing = false, timer = null;

function cellRect(x, y) { return [OX + x * CELL, OY + y * CELL, CELL, CELL]; }

function drawBus(meta) {
  ctx.fillStyle = '#fafafa';
  ctx.fillRect(0, 0, cv.width, cv.height);
  for (let x = 0; x < meta.width; x++) {
    for (let y = 0; y < meta.height; y++) {
      const t = meta.layout[x + ',' + y];
      const [rx, ry, w, h] = cellRect(x, y);
      let col = '#333';
      if (t === 'S') col = '#d8c9a8';
      else if (t === 'U') col = '#f0bcd0';
      else if (t === 'A') col = '#e8e8e8';
      else if (t === 'P') col = '#d4ead4';
      else if (t === 'D') col = '#bcd7f0';
      ctx.fillStyle = col;
      ctx.fillRect(rx, ry, w - 1, h - 1);
    }
  }
  // ラベル
  ctx.fillStyle = '#333'; ctx.font = '11px sans-serif';
  ctx.fillText('前ドア・運賃箱', OX + 1 * CELL - 8, OY + meta.height * CELL + 14);
  ctx.fillText('後ドア', OX + 14 * CELL, OY + meta.height * CELL + 14);
  ctx.fillText('前（進行方向 →）', OX, OY - 8);
  // 車体の枠
  ctx.strokeStyle = '#555'; ctx.lineWidth = 2;
  ctx.strokeRect(OX - 2, OY - 2, meta.width * CELL + 2, meta.height * CELL + 2);
  ctx.lineWidth = 1;
}

function stateOf(p) { return p.state; }

function drawFrame(run, fi) {
  const meta = run.meta;
  const fr = run.frames[fi];
  drawBus(meta);
  // 車外の乗車待ち
  ctx.fillStyle = '#333'; ctx.font = '12px sans-serif';
  ctx.fillText('乗車待ち: ' + fr.waiting + '人', OX, OY + meta.height * CELL + 34);
  for (let i = 0; i < Math.min(fr.waiting, 12); i++) {
    ctx.beginPath();
    ctx.fillStyle = '#bbb';
    ctx.arc(OX + 14 + i * 20, OY + meta.height * CELL + 55, 7, 0, Math.PI * 2);
    ctx.fill();
  }
  if (fr.waiting > 12) {
    ctx.fillText('…', OX + 14 + 12 * 20, OY + meta.height * CELL + 60);
  }
  for (const p of fr.people) {
    if (!p.pos) continue;
    const [rx, ry] = cellRect(p.pos[0], p.pos[1]);
    const cx = rx + CELL / 2, cy = ry + CELL / 2;
    ctx.beginPath();
    ctx.fillStyle = p.coop ? '#3a7bd5' : '#e0713a';
    ctx.arc(cx, cy, CELL * 0.34, 0, Math.PI * 2);
    ctx.fill();
    if (p.bp) { ctx.lineWidth = 3; ctx.strokeStyle = '#444'; ctx.stroke(); ctx.lineWidth = 1; }
    if (p.state === 'paying') { ctx.lineWidth = 2.5; ctx.strokeStyle = '#e7c30a'; ctx.stroke(); ctx.lineWidth = 1; }
    if (p.state === 'alighting') { ctx.lineWidth = 2.5; ctx.strokeStyle = '#d53a3a'; ctx.stroke(); ctx.lineWidth = 1; }
  }
  // メトリクス
  const stopInfo = run.summary.stops[fr.stop];
  document.getElementById('metrics').textContent =
    `停留所 ${fr.stop + 1}/${run.summary.stops.length}  t=${(fr.tick * meta.tick_sec).toFixed(1)}s` +
    `  [この停留所: dwell ${stopInfo.dwell_sec}s / 予定超過 ${stopInfo.excess_sec}s]` +
    `  累計 dwell ${run.summary.total_dwell_sec}s  超過 ${run.summary.total_excess_sec}s`;
  document.getElementById('scrub').max = run.frames.length - 1;
  document.getElementById('scrub').value = fi;
}

function loadRun(idx) {
  curRun = DATA.runs[idx];
  frameIdx = 0;
  drawFrame(curRun, 0);
}

function step() {
  if (!curRun) return;
  frameIdx++;
  if (frameIdx >= curRun.frames.length) { frameIdx = curRun.frames.length - 1; pause(); }
  drawFrame(curRun, frameIdx);
}
function play() {
  if (timer) return;
  playing = true;
  document.getElementById('playBtn').textContent = '停止';
  timer = setInterval(() => {
    const sp = parseInt(document.getElementById('speed').value);
    for (let i = 0; i < sp; i++) step();
  }, 100);
}
function pause() {
  playing = false;
  document.getElementById('playBtn').textContent = '再生';
  clearInterval(timer); timer = null;
}
document.getElementById('playBtn').onclick = () => playing ? pause() : play();
document.getElementById('scrub').oninput = e => { pause(); frameIdx = parseInt(e.target.value); drawFrame(curRun, frameIdx); };
document.getElementById('runSelect').onchange = e => { pause(); loadRun(parseInt(e.target.value)); };

// ---------- グラフ ----------
function drawChart() {
  const rows = DATA.sweep;
  if (!rows || !rows.length) return;
  const agg = aggByRatio(rows);
  const c = document.getElementById('chart');
  const g = c.getContext('2d');
  g.fillStyle = '#fff'; g.fillRect(0, 0, c.width, c.height);
  const L = 60, R = 20, T = 20, B = 40;
  const w = c.width - L - R, h = c.height - T - B;
  const maxY = Math.max(...agg.map(a => a.dwell)) * 1.15;
  g.strokeStyle = '#999';
  g.strokeRect(L, T, w, h);
  g.font = '11px sans-serif'; g.fillStyle = '#333';
  for (let i = 0; i <= 4; i++) {
    const y = T + h - h * i / 4;
    g.fillText(Math.round(maxY * i / 4) + 's', 8, y + 4);
    g.strokeStyle = '#eee';
    g.beginPath(); g.moveTo(L, y); g.lineTo(L + w, y); g.stroke();
  }
  const xs = a => L + (a.ratio) * w;
  // 散布（薄く）
  for (const a of agg) {
    for (const d of a.dwells) {
      g.fillStyle = 'rgba(100,100,200,0.25)';
      g.beginPath();
      g.arc(xs(a) + (Math.random() - 0.5) * 30, T + h - h * d / maxY, 3, 0, Math.PI * 2);
      g.fill();
    }
  }
  // 折れ線: 平均 dwell
  g.strokeStyle = '#3a7bd5'; g.lineWidth = 2.5; g.beginPath();
  agg.forEach((a, i) => {
    const x = xs(a), y = T + h - h * a.dwell / maxY;
    i ? g.lineTo(x, y) : g.moveTo(x, y);
  });
  g.stroke();
  agg.forEach(a => {
    g.fillStyle = '#3a7bd5';
    g.beginPath();
    g.arc(xs(a), T + h - h * a.dwell / maxY, 5, 0, Math.PI * 2);
    g.fill();
  });
  // 折れ線: 平均 超過
  g.strokeStyle = '#d53a3a'; g.beginPath();
  agg.forEach((a, i) => {
    const x = xs(a), y = T + h - h * a.excess / maxY;
    i ? g.lineTo(x, y) : g.moveTo(x, y);
  });
  g.stroke();
  agg.forEach(a => {
    g.fillStyle = '#d53a3a';
    g.beginPath();
    g.arc(xs(a), T + h - h * a.excess / maxY, 5, 0, Math.PI * 2);
    g.fill();
    g.fillStyle = '#333';
    g.fillText(Math.round(a.ratio * 100) + '%', xs(a) - 10, T + h + 16);
  });
  g.fillText('協力率 →', L + w / 2 - 20, T + h + 34);
  g.fillStyle = '#3a7bd5'; g.fillText('— 総停車時間（平均）', L + 20, T + 14);
  g.fillStyle = '#d53a3a'; g.fillText('— 予定超過（遅延）', L + 190, T + 14);
  g.fillStyle = 'rgba(100,100,200,0.5)'; g.fillText('● 各シード', L + 330, T + 14);

  // 集計表
  let tbl = '<table><tr><th>協力率</th><th>総停車時間(平均)</th><th>遅延(平均)</th><th>すり抜け回数</th><th>譲り回数</th></tr>';
  for (const a of agg) {
    tbl += `<tr><td>${Math.round(a.ratio * 100)}%</td><td>${a.dwell.toFixed(1)}s</td><td>${a.excess.toFixed(1)}s</td><td>${a.squeezes.toFixed(0)}</td><td>${a.yields.toFixed(0)}</td></tr>`;
  }
  tbl += '</table>';
  document.getElementById('aggTable').innerHTML = tbl;
}

// ---------- 初期化 ----------
(function init() {
  const sel = document.getElementById('runSelect');
  DATA.runs.forEach((r, i) => {
    const o = document.createElement('option');
    o.value = i;
    o.textContent = `協力率 ${Math.round(r.meta.coop_ratio * 100)}%（seed ${r.meta.seed}）— 超過 ${r.summary.total_excess_sec}s`;
    sel.appendChild(o);
  });
  loadRun(0);
  drawChart();
})();
</script>
</body>
</html>
"""


def main():
    runs = []
    for fname in sorted(os.listdir("output")):
        if fname.startswith("run_") and fname.endswith(".json"):
            with open(os.path.join("output", fname)) as f:
                runs.append(json.load(f))
    sweep = []
    if os.path.exists("output/sweep.json"):
        with open("output/sweep.json") as f:
            sweep = json.load(f)
    data = {"runs": runs, "sweep": sweep}
    html = HTML_TEMPLATE.replace("__DATA__", json.dumps(data))
    with open("docs/index.html", "w") as f:
        f.write(html)
    print(f"index.html written: {len(runs)} runs, {len(sweep)} sweep rows, {len(html)//1024}KB")


if __name__ == "__main__":
    main()
