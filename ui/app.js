// app.js — 前端只负责画与转发；所有状态都来自 Python 侧
const $ = (s) => document.querySelector(s);
const api = () => window.pywebview?.api;

const HIST = 240;                  // 折线保留点数（4Hz × 60 秒）
const hist = { t: [], l: [], r: [] };
const shown = { t: 0, l: 0, r: 0, w: 0, ms: 0 };
const target = { t: 0, l: 0, r: 0, w: 0, ms: 0 };
let BUDGET = 12.5;                 // 服务端写入上限 = 1/k5_min_iv，默认 0.08s → 12.5 写/s

let muted = false, canvas, ctx, dpr = 1;
let dark = false;   // 深色模式（面板切换，配置持久化）
let themeGuard = 0; // 手动切换后的宽限期：配置写读竞态会让轮询短暂读到旧值，
                    // 不加守卫就会出现"闪好久才切过去"（2026-11-22 用户实测）

// ---------- 参数表：界面由数据生成，加一个旋钮只改这里 ----------
const SPEC = {
  motor: [
    { k: 'threshold', label: '噪声门限', min: 0, max: 20, step: 0.5, dec: 1,
      desc: '低于它的声音不算震动' },
    { k: 'strength', label: '震动强度', min: 0, max: 200, step: 1,
      desc: '整体比例，100 = 原始' },
    { k: 'boost_x', label: '转子增益', min: 0.5, max: 4, step: 0.1, dec: 1,
      desc: 'k5 是偏心转子，比音圈更需要过驱才起转' },
    { k: 'boost_add', label: '起转地板', min: 0, max: 200, step: 1,
      desc: '非零电平直接抬到这里，补转子的启动死区（旧两级增益用）' },
    { k: 'k5_rotor_gain', type: 'switch', label: '合并增益',
      desc: '开=单级转子曲线（D1，推荐）；关=旧两级增益（回滚）' },
    { k: 'k5_floor', label: '曲线地板', min: 0, max: 254, step: 1,
      desc: '合并曲线的起转高度，低于它转子不转' },
    { k: 'k5_gamma', label: '曲线指数', min: 0.1, max: 2, step: 0.05, dec: 2,
      desc: '<1 中段更响，>1 中段更轻' },
    { k: 'k5_knee', label: '软限幅点', min: 50, max: 254, step: 1,
      desc: '超过它 tanh 压缩渐近 255，不再硬裁' },
    { k: 'k5_transient_k', label: '瞬态灵敏度', min: 0.5, max: 8, step: 0.1, dec: 1,
      desc: 'D3：起手判定 = 末两帧超出基线几倍"波动std"，越小越容易抓弱打击' },
    { k: 'k5_transient_floor', label: '瞬态门限', min: 0, max: 30, step: 1,
      desc: '起手判定的绝对下限（安静段 std≈0 时的兜底）' },
    { k: 'k5_transient_hold_ms', label: '起手保持', min: 0, max: 400, step: 10,
      desc: '命中后锁存电平的时长：挡住滑窗衰减瀑布，控写入预算（140 ≈ 一下鼓点 1~2 写）' },
    { k: 'hold_ms', label: '节拍保持', min: 0, max: 400, step: 10,
      desc: '鼓点间隙不归零，避免一跳一跳' },
    { k: 'pcm_gain', label: '音频增益', min: 100, max: 200, step: 1,
      desc: '软膝曲线的斜率' },
  ],
  throttle: [
    { k: 'k5_min_iv', label: '写入间隔', min: 0.05, max: 0.2, step: 0.005, ms: true,
      desc: '越小越跟手，但接收器每次写会卡内核约 20ms' },
    { k: 'k5_hard_iv', label: '最小硬间隔', min: 0.02, max: 0.08, step: 0.002, ms: true,
      desc: '两帧之间的绝对下限，防背靠背把驱动写挂' },
    { k: 'k5_jump_bypass', label: '抢发跳变', min: 0, max: 255, step: 5,
      desc: '电平跳变超过它时立刻发一帧（打击起手），欠账随后偿还（旧两级增益用）' },
    { k: 'k5_jump_bypass_merged', label: '抢发跳变(合并)', min: 10, max: 255, step: 5,
      desc: '合并曲线的起手电平更低，阈值相应下调（默认 40）' },
  ],
  impact: [
    { k: 'tr_p2_max', label: '冲击强度', min: 60, max: 255, step: 1 },
    { k: 'tr_head_ms', label: '起振时长', min: 5, max: 80, step: 1,
      desc: '越短越"点"，越长越"闷"' },
    { k: 'tr_lockout_ms', label: '连打抑制', min: 20, max: 250, step: 5,
      desc: '这段时间内不再起新的头' },
    { k: 'tr_body_hold_ms', label: '余震保持', min: 0, max: 400, step: 10 },
    { k: 'tr_release_ms', label: '释放时间', min: 60, max: 500, step: 10,
      desc: '越大越"黏"' },
    { k: 'tr_p3_min', label: '频率下限', min: 20, max: 120, step: 5 },
    { k: 'tr_p3_max', label: '频率上限', min: 20, max: 120, step: 5 },
    { k: 'tr_head_floor', label: '起振门限', min: 0, max: 120, step: 5,
      desc: '低于它不判为打击' },
    { k: 'tr_enable', type: 'switch', label: '冲击层',
      desc: '关闭后扳机只剩阻尼' },
  ],
  damp: [
    { k: 'tf_enable', type: 'switch', label: '阻尼层',
      desc: '手指按在行程内才摸得到' },
    { k: 'tf_max', label: '峰值力度', min: 20, max: 255, step: 1 },
    { k: 'tf_base', label: '基线力度', min: 1, max: 60, step: 1,
      desc: '静默时的常态阻力，1 = 最轻' },
    { k: 'tf_attack_ms', label: '上升时间', min: 1, max: 80, step: 1 },
    { k: 'tf_release_ms', label: '下降时间', min: 20, max: 600, step: 10,
      desc: '比上升慢才有"惯性"' },
  ],
  legacy: [
    { k: 'trig_burst', type: 'switch', label: '旧爆发',
      desc: '固定时长的 mode 2，冲击层会接班' },
    { k: 'trig_threshold', label: '触发门限', min: 0, max: 80, step: 1 },
    { k: 'trig_burst_ms', label: '爆发时长', min: 60, max: 400, step: 10 },
  ],
};

// ---------- 画布 ----------
function sizeCanvas() {
  canvas = canvas || $('#wave');
  if (!canvas) return;
  dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  canvas.width = Math.round(w * dpr);
  canvas.height = Math.round(h * dpr);
  ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
}

function drawGrid(w, h) {
  const top = 6, bottom = h - 6, span = bottom - top;
  ctx.lineWidth = 1;
  for (let i = 0; i <= 4; i++) {
    const y = Math.round(bottom - (span * i) / 4) + 0.5;
    ctx.strokeStyle = dark
      ? (i === 0 ? 'rgba(255,255,255,.1)' : 'rgba(255,255,255,.05)')
      : (i === 0 ? 'rgba(0,0,0,.08)' : 'rgba(0,0,0,.04)');
    ctx.beginPath(); ctx.moveTo(0, y); ctx.lineTo(w, y); ctx.stroke();
  }
}

function curve(key, color, fill) {
  const a = hist[key];
  if (a.length < 2) return;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  const step = w / (HIST - 1);
  const x0 = w - (a.length - 1) * step;
  // 苹果健康风格：曲线下方加一层渐变淡填充，读数更"软"
  ctx.beginPath();
  ctx.strokeStyle = color; ctx.lineWidth = 2; ctx.lineJoin = 'round';
  for (let i = 0; i < a.length; i++) {
    const y = h - 6 - (a[i] / 255) * (h - 12);
    const x = x0 + i * step;
    i ? ctx.lineTo(x, y) : ctx.moveTo(x, y);
  }
  ctx.stroke();
  if (fill) {
    const g = ctx.createLinearGradient(0, 0, 0, h);
    g.addColorStop(0, fill);
    g.addColorStop(1, 'rgba(0,0,0,0)');
    ctx.lineTo(x0 + (a.length - 1) * step, h - 6);
    ctx.lineTo(x0, h - 6);
    ctx.closePath();
    ctx.fillStyle = g;
    ctx.fill();
  }
}

function draw() {
  if (!ctx) return;
  const w = canvas.clientWidth, h = canvas.clientHeight;
  if (!w || !h) return;
  ctx.clearRect(0, 0, w, h);
  drawGrid(w, h);
  const peak = hist.t.length ? Math.max(...hist.t, ...hist.l, ...hist.r) : 0;
  if (peak <= 0) {
    ctx.fillStyle = dark ? 'rgba(245,245,247,.3)' : 'rgba(29,29,31,.32)';
    ctx.font = '11px "Segoe UI","Microsoft YaHei UI",system-ui';
    ctx.textAlign = 'center';
    ctx.fillText('等待信号 · 播放任意声音', w / 2, h / 2 - 14);
    ctx.textAlign = 'left';
    return;
  }
  if (dark) {
    curve('l', 'rgba(10,132,255,.95)', 'rgba(10,132,255,.18)');
    curve('r', 'rgba(255,159,10,.95)', 'rgba(255,159,10,.16)');
    curve('t', 'rgba(245,245,247,.94)', 'rgba(245,245,247,.10)');
  } else {
    curve('l', 'rgba(0,113,227,.9)', 'rgba(0,113,227,.14)');
    curve('r', 'rgba(255,159,10,.9)', 'rgba(255,159,10,.13)');
    curve('t', 'rgba(29,29,31,.92)', 'rgba(29,29,31,.10)');
  }
}

// ---------- 数字补间 ----------
function tween(dt) {
  const k = 1 - Math.pow(0.0015, dt);
  for (const key of ['t', 'l', 'r', 'w', 'ms']) {
    shown[key] += (target[key] - shown[key]) * k;
    if (Math.abs(target[key] - shown[key]) < .05) shown[key] = target[key];
  }
  const set = (id, v) => { const el = $(id); if (el) el.textContent = v; };
  set('#v-t', Math.round(shown.t));
  set('#v-l', Math.round(shown.l));
  set('#v-r', Math.round(shown.r));
  set('#v-w', shown.w.toFixed(1));
  set('#v-ms', shown.ms.toFixed(2));
}

let lastT = performance.now();
function frame(now) {
  // 位图尺寸必须跟着 CSS 尺寸走：首帧时布局可能还没完成，之后窗口缩放也会变
  if (canvas && (canvas.width !== Math.round(canvas.clientWidth * dpr) ||
                 canvas.height !== Math.round(canvas.clientHeight * dpr))) {
    sizeCanvas();
  }
  tween(Math.min(.1, (now - lastT) / 1000));
  draw();
  lastT = now;
  requestAnimationFrame(frame);
}

// ---------- 参数面板 ----------
function fmt(spec, v) {
  if (spec.ms) return Math.round(Number(v) * 1000);
  if (spec.dec) return Number(v).toFixed(spec.dec);
  return Math.round(Number(v));
}

function buildParam(spec) {
  const box = document.createElement('div');
  if (spec.type === 'switch') {
    box.className = 'switch';
    box.dataset.key = spec.k;
    box.innerHTML =
      '<div><label>' + spec.label + '</label>' +
      (spec.desc ? '<span class="sub">' + spec.desc + '</span>' : '') + '</div>' +
      '<button class="tg" aria-pressed="false"><i></i></button>';
    return box;
  }
  box.className = 'slider';
  box.dataset.key = spec.k;
  box.innerHTML =
    '<label>' + spec.label + '<span class="val">—</span>' +
    (spec.ms ? '<span class="ru"> ms</span>' : '') + '</label>' +
    '<input type="range" min="' + spec.min + '" max="' + spec.max +
    '" step="' + spec.step + '" value="' + spec.min + '">' +
    (spec.desc ? '<span class="desc">' + spec.desc + '</span>' : '');
  return box;
}

function buildAll() {
  const map = { motor: '#params-motor', throttle: '#params-throttle',
                impact: '#params-impact', damp: '#params-damp',
                legacy: '#params-legacy' };
  for (const [group, sel] of Object.entries(map)) {
    const host = $(sel);
    if (!host) continue;
    host.textContent = '';
    for (const spec of SPEC[group]) host.appendChild(buildParam(spec));
  }
}

function bindParams() {
  document.querySelectorAll('.params .slider').forEach((box) => {
    const spec = findSpec(box.dataset.key);
    const input = box.querySelector('input');
    const val = box.querySelector('.val');
    let timer = null;
    const paint = () => { val.textContent = fmt(spec, input.value); };
    paint();
    input.addEventListener('input', () => {
      paint();
      clearTimeout(timer);
      // 拖的时候只更新数字，停手 150ms 才写配置：一次拖动只落一版
      timer = setTimeout(() => api()?.set_cfg(spec.k, Number(input.value)), 150);
    });
  });

  document.querySelectorAll('.params .switch').forEach((box) => {
    const spec = findSpec(box.dataset.key);
    const tg = box.querySelector('.tg');
    tg.addEventListener('click', async () => {
      const next = tg.getAttribute('aria-pressed') !== 'true';
      tg.setAttribute('aria-pressed', String(next));
      await api()?.set_cfg(spec.k, next ? 1 : 0);
      flash(spec.label + (next ? ' 已开启' : ' 已关闭'));
    });
  });
}

function findSpec(key) {
  for (const list of Object.values(SPEC)) {
    for (const s of list) if (s.k === key) return s;
  }
  return { k: key, dec: 0 };
}

function applyCfg(cfg) {
  for (const list of Object.values(SPEC)) {
    for (const spec of list) {
      if (cfg[spec.k] === undefined) continue;
      const box = document.querySelector('.params [data-key="' + spec.k + '"]')
               || document.querySelector('[data-key="' + spec.k + '"]');
      if (!box) continue;
      const v = Number(cfg[spec.k]);
      if (spec.type === 'switch') {
        box.querySelector('.tg').setAttribute('aria-pressed', String(v === 1));
      } else {
        const input = box.querySelector('input');
        input.value = String(v);
        box.querySelector('.val').textContent = fmt(spec, v);
      }
    }
  }
}

// ---------- 状态 ----------
function setLink(state, text) {
  $('#link').className = 'pill ' + (state || '');
  $('#link-text').textContent = text;
}

async function poll() {
  if (!api()) return;
  try {
    const s = await api().state();
    if (!s) return;
    target.t = s.channels?.[0] || 0;
    target.l = s.channels?.[1] || 0;
    target.r = s.channels?.[2] || 0;
    target.w = s.writes_per_s || 0;
    target.ms = s.avg_ms || 0;
    
// ---------- 液态玻璃：边缘折射（SVG 位移贴图，参考 nikdelvin/liquid-glass） ----------
const LG = {
  supported: (() => {
    const t = document.createElement('div');
    t.style.cssText = 'backdrop-filter: url(#t)';
    return /url/.test(t.style.backdropFilter);
  })(),
  map(w, h, radius, depth) {
    const svg = `<svg height="${h}" width="${w}" viewBox="0 0 ${w} ${h}" xmlns="http://www.w3.org/2000/svg">
      <style>.mix{mix-blend-mode:screen}</style>
      <defs>
        <linearGradient id="Y" x1="0" x2="0" y1="${Math.ceil((radius / h) * 15)}%" y2="${Math.floor(100 - (radius / h) * 15)}%">
          <stop offset="0%" stop-color="#0F0"/><stop offset="100%" stop-color="#000"/>
        </linearGradient>
        <linearGradient id="X" x1="${Math.ceil((radius / w) * 15)}%" x2="${Math.floor(100 - (radius / w) * 15)}%" y1="0" y2="0">
          <stop offset="0%" stop-color="#F00"/><stop offset="100%" stop-color="#000"/>
        </linearGradient>
      </defs>
      <rect width="${w}" height="${h}" fill="#808080"/>
      <g filter="blur(2px)">
        <rect width="${w}" height="${h}" fill="#000080"/>
        <rect width="${w}" height="${h}" fill="url(#Y)" class="mix"/>
        <rect width="${w}" height="${h}" fill="url(#X)" class="mix"/>
        <rect x="${depth}" y="${depth}" height="${h - 2 * depth}" width="${w - 2 * depth}" fill="#808080" rx="${radius}" ry="${radius}" filter="blur(${depth}px)"/>
      </g>
    </svg>`;
    return 'data:image/svg+xml;utf8,' + encodeURIComponent(svg);
  },
  filter(w, h, radius, depth, strength) {
    const href = LG.map(w, h, radius, depth);
    return 'data:image/svg+xml;utf8,' + encodeURIComponent(
      `<svg height="${h}" width="${w}" viewBox="0 0 ${w} ${h}" xmlns="http://www.w3.org/2000/svg">
        <defs><filter id="lg" color-interpolation-filters="sRGB" x="0" y="0" width="100%" height="100%">
          <feImage x="0" y="0" width="${w}" height="${h}" href="${href}" result="map" preserveAspectRatio="none"/>
          <feDisplacementMap in="SourceGraphic" in2="map" scale="${strength}" xChannelSelector="R" yChannelSelector="G"/>
        </filter></defs>
      </svg>`) + '#lg';
  },
  apply(el) {
    const rect = el.getBoundingClientRect();
    const w = Math.round(rect.width), h = Math.round(rect.height);
    if (!w || !h) return;
    const radius = parseFloat(getComputedStyle(el).borderTopLeftRadius) || 20;
    const depth = 9, strength = dark ? 40 : 55;
    const bf = `blur(10px) url('${LG.filter(w, h, radius, depth, strength)}') blur(12px) saturate(1.65)`;
    el.style.backdropFilter = bf;
    el.style.webkitBackdropFilter = bf;
  },
};
let glassTimer = null;
function initGlass() {
  if (!LG.supported) return;              // 不支持 url() 位移的内核回退纯磨砂
  clearTimeout(glassTimer);
  glassTimer = setTimeout(() => {
    document.querySelectorAll('.bar, .card').forEach((el) => LG.apply(el));
  }, 60);
}
window.addEventListener('resize', initGlass);
window.addEventListener('pywebviewready', () => setTimeout(initGlass, 400));

// ---------- 主题 ----------
function applyTheme(isDark) {
  if (isDark === dark) return;
  dark = isDark;
  document.body.classList.toggle('dark', dark);
  const b = $('#btn-theme');
  // 图标由 CSS 按主题切换（SVG，不用 emoji）
}
function initTheme(t) {
  dark = (t === 'dark');
  document.body.classList.toggle('dark', dark);
  const b = $('#btn-theme');
  // 图标由 CSS 按主题切换（SVG，不用 emoji）
}
$('#btn-theme').addEventListener('click', () => {
  const next = dark ? 'light' : 'dark';
  themeGuard = Date.now() + 2500;
  applyTheme(next === 'dark');
  setTimeout(initGlass, 80);
  api()?.set_theme(next).catch(() => {});
});

// 只有探针真的出了新样本才入图：探针 10 次/秒、界面 4 次/秒轮询，
    // 不去重会把同一帧记成好几个点，曲线看着像"卡住不动"。
    const seq = s.seq ?? 0;
    if (seq !== lastSeq) {
      lastSeq = seq;
      hist.t.push(target.t); hist.l.push(target.l); hist.r.push(target.r);
      for (const k of ['t', 'l', 'r']) if (hist[k].length > HIST) hist[k].shift();
    }

    $('#v-f').textContent = s.fails ?? 0;
    if (s.theme !== undefined && Date.now() > themeGuard) applyTheme(s.theme === 'dark');
    setLink(s.link_state, s.link_text || '未知');

    const tm = $('#trig-mode');
    tm.textContent = s.trig_mode || '常态';
    tm.className = 'hint' + (s.trig_mode === '冲击' ? ' hot' : '');
    if (s.trig_mode === '冲击') hit($('#v-t'));
    const tstate = $('#trig-state');
    if (tstate) tstate.textContent = s.trig_mode || '—';

    $('#st-line').textContent = s.status_line || '';

    // 引擎侧健康/报错（飞智自己的视角，§28-B3）
    const eng = s.engine;
    const kEng = $('#k-eng');
    if (kEng) {
      if (eng) {
        kEng.textContent = (eng.dev || '—') + ' · 会话' + (eng.sess || '—')
          + ' · HID' + (eng.hid ? '连' : '断') + ' · 发' + (eng.fps ?? '—') + '/s'
          + ' · 写失败' + (eng.wf ?? '—') + ' · ' + (eng.out === 'run' ? '输出中' : '停');
        const row = $('#eng-err-row');
        if (row) {
          if (eng.err) { row.style.display = ''; $('#k-eng-err').textContent = eng.err; }
          else row.style.display = 'none';
        }
      } else {
        kEng.textContent = '诊断不可达（引擎没起或重启中）';
        const row = $('#eng-err-row');
        if (row) row.style.display = 'none';
      }
    }
    $('#k-pid').textContent = s.engine_pid || '未运行';
    $('#k-link').textContent = s.handshake || '—';

    const rate = s.writes_per_s || 0;
    // 分母跟着 k5_min_iv 走：写死 12.5 时，把 min_iv 调小以后表会一直红着，
    // 看着像故障，其实只是预算变宽了（2026-11-21 读到 16~30 正是这个误读）。
    if (s.budget_per_s) BUDGET = s.budget_per_s;
    $('#k-w').textContent = rate.toFixed(1);
    const bl = $('#k-b');
    if (bl) bl.textContent = BUDGET.toFixed(1);
    const fill = $('#m-fill');
    fill.style.width = Math.min(100, (rate / BUDGET) * 100) + '%';
    fill.classList.toggle('hi', rate > BUDGET * 0.9);

    if (s.log) {
      const el = $('#log');
      const atBottom = el.scrollHeight - el.scrollTop - el.clientHeight < 26;
      el.textContent = s.log.join('\n');
      if (atBottom) el.scrollTop = el.scrollHeight;
    }
    applyMute(s.muted);
  } catch (e) {
    setLink('bad', '界面失联');
  }
}

function applyMute(on) {
  muted = !!on;
  $('#btn-mute').classList.toggle('armed', muted);
  $('#mute-label').textContent = muted ? '恢复震动' : '暂停震动';
}

// ---------- 交互 ----------
function bindActions() {
  document.querySelectorAll('[data-act]').forEach((btn) => {
    btn.addEventListener('click', async () => {
      const act = btn.dataset.act, label = btn.textContent;
      btn.disabled = true;
      if (act === 'recycle') btn.textContent = '重连中';
      if (act === 'reload') btn.textContent = '重载中';
      try {
        const r = await api()?.action(act);
        flash(r?.message || '完成');
      } catch (e) {
        flash('操作失败');
      } finally {
        btn.disabled = false;
        btn.textContent = label;
      }
    });
  });

  $('#btn-mute').addEventListener('click', async () => {
    const next = !muted;
    applyMute(next);
    const r = await api()?.set_mute(next);
    flash(r?.message || (next ? '已暂停' : '已恢复'));
  });

  $('#btn-clear').addEventListener('click', () => { $('#log').textContent = ''; });
}

function bindTabs() {
  document.querySelectorAll('.tab').forEach((tab) => {
    tab.addEventListener('click', () => {
      const view = tab.dataset.view;
      document.querySelectorAll('.tab').forEach((t) => t.classList.toggle('on', t === tab));
      document.querySelectorAll('.view').forEach((v) => {
        v.classList.toggle('on', v.dataset.view === view);
      });
      // 画布在隐藏视图里尺寸是 0，切回来必须重新量一次
      if (view === 'monitor') { sizeCanvas(); }
    });
  });
}

const hitTimers = new WeakMap();
function hit(el) {
  el.classList.add('hit');
  clearTimeout(hitTimers.get(el));
  hitTimers.set(el, setTimeout(() => el.classList.remove('hit'), 200));
}

let flashTimer = null;
let lastSeq = -1;
function flash(msg) {
  const n = $('#note');
  if (!n) return;
  n.textContent = msg;
  n.style.color = 'var(--text)';
  clearTimeout(flashTimer);
  flashTimer = setTimeout(() => {
    n.textContent = '参数热加载，约 1 秒生效。';
    n.style.color = '';
  }, 2800);
}

// ---------- 启动 ----------
window.addEventListener('pywebviewready', async () => {
  buildAll();
  bindParams();
  bindActions();
  bindTabs();
  sizeCanvas();
  const cfg = await api()?.cfg();
  if (cfg) applyCfg(cfg);
  setInterval(poll, 250);
  poll();
  requestAnimationFrame(frame);
});

window.addEventListener('resize', () => { sizeCanvas(); });
document.addEventListener('contextmenu', (e) => e.preventDefault());
