// app.js — X-Haptic Bridge Toolkit dashboard.
// The page only renders and forwards; all state comes from Python (panel_web.Api).
// Polling: one cheap overview call per second while visible; page-specific
// pollers run only while their page is open and stop when the window hides.
'use strict';

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const api = () => (window.pywebview && window.pywebview.api) || null;
const XH = (window.XH = { page: 'overview', info: null, settings: null, ov: null, timers: {}, busy: {} });

// ------------------------------------------------------------------ helpers
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));
const icon = (n, cls = '') => `<svg class="i ${cls}" aria-hidden="true"><use href="#i-${n}"/></svg>`;
const STATUS_ICON = { ok: 'check', warn: 'alert', bad: 'error', info: 'info', off: 'circle', accent: 'info' };
const chip = (kind, text) => `<span class="chip ${kind}">${icon(STATUS_ICON[kind] || 'circle')}<span class="ctext">${esc(text)}</span></span>`;
const fmtDur = (s) => { s = Math.max(0, s | 0); const h = (s / 3600) | 0, m = ((s % 3600) / 60) | 0, x = s % 60; return (h ? h + 'h ' : '') + (h || m ? m + 'm ' : '') + x + 's'; };

async function call(name, ...args) {
  const a = api();
  if (!a || typeof a[name] !== 'function') return { ok: false, message: 'Backend not ready' };
  try { return await a[name](...args); } catch (e) { console.error(name, e); return { ok: false, message: String(e) }; }
}

function every(key, ms, fn) {
  stop(key);
  const tick = async () => {
    if (document.hidden) return;
    if (XH.busy[key]) return;
    XH.busy[key] = true;
    try { await fn(); } finally { XH.busy[key] = false; }
  };
  tick();
  XH.timers[key] = setInterval(tick, ms);
}
function stop(key) { if (XH.timers[key]) { clearInterval(XH.timers[key]); delete XH.timers[key]; } }

// ------------------------------------------------------------------ toasts & dialogs
function toast(msg, kind = 'info', ms = 4200) {
  if (!msg) return;
  const el = document.createElement('div');
  el.className = 'toast ' + kind;
  el.innerHTML = icon(STATUS_ICON[kind] || 'info') + `<div>${esc(msg)}</div>`;
  $('#toasts').appendChild(el);
  setTimeout(() => el.remove(), ms);
}
function result(r, okMsg) {
  if (!r) return false;
  if (r.ok) { toast(okMsg || r.message, 'ok'); return true; }
  if (r.needs_admin) { needAdmin(XH.page); return false; }
  if (r.error) { showError(r.error); return false; }
  toast(r.message || t('common.failed'), 'bad');
  return false;
}

let dlgResolve = null, dlgReturnFocus = null;
function dialog({ title, body, iconName = 'info', actions, wide = false }) {
  return new Promise((resolve) => {
    dlgResolve = resolve;
    dlgReturnFocus = document.activeElement;
    $('#dlg').classList.toggle('wide', wide);
    $('#dlg-title').innerHTML = icon(iconName) + `<span>${esc(title)}</span>`;
    $('#dlg-body').innerHTML = body;
    const box = $('#dlg-actions');
    box.innerHTML = '';
    (actions || [{ label: t('common.ok'), kind: 'primary', value: true }]).forEach((a) => {
      const b = document.createElement('button');
      b.className = 'btn ' + (a.kind || '');
      b.textContent = a.label;
      b.onclick = () => closeDialog(a.value);
      box.appendChild(b);
    });
    $('#scrim').classList.add('on');
    const btns = $$('button', box);
    (btns[btns.length - 1] || $('#dlg')).focus();
  });
}
function closeDialog(v) {
  $('#scrim').classList.remove('on');
  const r = dlgResolve; dlgResolve = null;
  if (dlgReturnFocus) try { dlgReturnFocus.focus(); } catch (e) { /* gone */ }
  if (r) r(v);
}
document.addEventListener('keydown', (e) => {
  if (!$('#scrim').classList.contains('on')) return;
  if (e.key === 'Escape') { e.preventDefault(); closeDialog(false); }
  if (e.key === 'Tab') {  // focus trap
    const f = $$('#dlg button, #dlg input, #dlg [tabindex]');
    if (!f.length) return;
    const i = f.indexOf(document.activeElement);
    if (e.shiftKey && i <= 0) { e.preventDefault(); f[f.length - 1].focus(); }
    else if (!e.shiftKey && i === f.length - 1) { e.preventDefault(); f[0].focus(); }
  }
});
const confirmDlg = (title, body, okLabel, kind = 'primary', iconName = 'alert') =>
  dialog({ title, body, iconName, actions: [{ label: t('common.cancel'), value: false }, { label: okLabel, kind, value: true }] });

// Technical details with a one-click copy (title + message + technical text).
function techBlock(err) {
  const full = [err.title, err.message, err.action, '', err.technical].filter((x) => x != null).join('\n');
  return `<details class="tech"><summary>${esc(t('common.tech'))}</summary><pre>${esc(err.technical)}</pre>
    <div class="tech-actions"><button class="btn sm" data-copy-text="${esc(full)}">${icon('copy')}<span>${esc(t('common.copy_details'))}</span></button></div></details>`;
}
async function copyText(text, okMsg) {
  const r = await call('copy_text', text);
  if (r && r.ok) toast(okMsg || t('common.copied', null, 'Copied to clipboard'), 'ok', 2500);
  else toast((r && r.message) || 'Copy failed', 'warn');
}
function errorHtml(err, kind = 'bad') {
  if (!err) return '';
  const act = err.action_id ? `<div class="actions"><button class="btn sm" data-err-action="${esc(err.action_id)}">${esc(t('erract.' + err.action_id, null, err.action))}</button></div>` : '';
  return `<div class="alert ${kind}" role="alert">${icon(kind === 'warn' ? 'alert' : 'error')}<div class="a-body"><b>${esc(err.title)}</b>
    <p>${esc(err.message)} ${esc(err.action || '')}</p>${act}
    ${err.technical ? techBlock(err) : ''}</div></div>`;
}
function showError(err) {
  dialog({ title: err.title, iconName: 'error', body: `<p>${esc(err.message)}</p><p><b>${esc(err.action || '')}</b></p>` +
      (err.technical ? techBlock(err) : ''),
    actions: err.action_id ? [{ label: t('common.close'), value: false }, { label: t('erract.' + err.action_id, null, t('common.ok')), kind: 'primary', value: err.action_id }] : undefined,
  }).then((v) => { if (typeof v === 'string') errAction(v); });
}
function errAction(id) {
  if (id === 'fix') go('install');
  else if (id === 'diagnostics') { go('tools'); tab('diag'); }
  else if (id === 'controllers') go('controllers');
  else if (id === 'uninstall') go('uninstall');
  else if (id === 'elevate') needAdmin(XH.page);
  else if (id === 'reboot') askReboot();
}
document.addEventListener('click', (e) => {
  const cp = e.target.closest('[data-copy-text]');
  if (cp) { e.preventDefault(); copyText(cp.dataset.copyText); return; }
  const cf = e.target.closest('[data-copy-from]');
  if (cf) { const src = $(cf.dataset.copyFrom); copyText(src ? src.innerText : ''); return; }
  const b = e.target.closest('[data-err-action]');
  if (b) errAction(b.dataset.errAction);
  const g = e.target.closest('[data-go]');
  if (g) go(g.dataset.go);
});

async function needAdmin(page, then) {
  const ok = await confirmDlg(t('admin.title'), `<p>${esc(t('admin.body'))}</p>`, t('admin.restart'), 'primary', 'shield');
  if (!ok) return;
  const r = await call('relaunch_admin', page || XH.page, then || '');
  if (!r.ok) toast(r.message, 'warn');
}
async function askReboot() {
  const ok = await confirmDlg(t('reboot.title'), `<p>${esc(t('reboot.body'))}</p>`, t('reboot.now'), 'warn', 'rotate');
  if (ok) result(await call('reboot_windows'));
}

// ------------------------------------------------------------------ navigation
const PAGE_ENTER = {}, PAGE_LEAVE = {};
function go(page) {
  if (!$(`.page[data-page="${page}"]`)) page = 'overview';
  if (PAGE_LEAVE[XH.page]) PAGE_LEAVE[XH.page]();
  XH.page = page;
  $$('.nav button').forEach((b) => { if (b.dataset.page === page) b.setAttribute('aria-current', 'page'); else b.removeAttribute('aria-current'); });
  $$('.page').forEach((p) => p.classList.toggle('on', p.dataset.page === page));
  $('#content').scrollTop = 0;
  if (PAGE_ENTER[page]) PAGE_ENTER[page]();
}
XH.go = go;
function bindNav() {
  $$('.nav button').forEach((b) => b.addEventListener('click', () => go(b.dataset.page)));
  $('#nav').addEventListener('keydown', (e) => {
    if (!['ArrowDown', 'ArrowUp'].includes(e.key)) return;
    const items = $$('.nav button');
    const i = items.indexOf(document.activeElement);
    if (i < 0) return;
    e.preventDefault();
    items[(i + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length].focus();
  });
}

// ------------------------------------------------------------------ theme & language
function applyTheme(theme) {
  document.documentElement.dataset.theme = theme;
  $('#btn-theme use').setAttribute('href', theme === 'dark' ? '#i-sun' : '#i-moon');
}
function applyLang(lang) {
  setLang(lang);
  document.documentElement.lang = lang;
  $$('[data-i18n]').forEach((el) => { el.textContent = t(el.dataset.i18n, null, el.textContent); });
  $$('[data-i18n-aria]').forEach((el) => { const v = t(el.dataset.i18nAria); el.setAttribute('aria-label', v); el.title = v; });
  $$('[data-i18n-ph]').forEach((el) => { el.placeholder = t(el.dataset.i18nPh); });
}
async function saveSetting(patch) {
  const r = await call('settings_set', patch);
  if (r.ok) XH.settings = r.settings;
  return r;
}

// ------------------------------------------------------------------ header & overview
function bridgeLabel(s) { return t('state.' + (s || 'stopped')); }
function bridgeKind(s) { return { running: 'ok', starting: 'accent', stopping: 'accent', error: 'bad' }[s] || 'off'; }

function renderHeader(ov) {
  const st = ov.bridge.state;
  $('#chip-bridge').outerHTML = `<span class="chip ${bridgeKind(st)}" id="chip-bridge" title="${esc(t('header.bridge'))}">${icon(st === 'running' ? 'check' : st === 'error' ? 'error' : 'power')}<span class="ctext">${esc(t('header.bridge'))}: ${esc(bridgeLabel(st))}</span></span>`;
  const c = ov.controller;
  const sel = c.selected !== undefined ? c.selected : c.slot >= 0;
  const ck = !sel ? 'warn' : (c.connected ? 'ok' : 'off');
  const ct = !sel ? t('ctrl.not_selected') : (c.connected ? t('ctrl.connected_slot', { n: c.slot }) : t('ctrl.off'));
  $('#chip-ctrl').outerHTML = `<span class="chip ${ck}" id="chip-ctrl" title="${esc(t('header.controller'))}">${icon('gamepad')}<span class="ctext">${esc(ct)}</span></span>`;
  $('#chip-admin').outerHTML = `<span class="chip ${ov.admin ? 'ok' : 'warn'}" id="chip-admin" title="${esc(t('header.admin'))}">${icon('shield')}<span class="ctext">${esc(ov.admin ? t('admin.yes') : t('admin.no'))}</span></span>`;
  $('#foot-dot').className = 'dot ' + ({ ok: 'ok', bad: 'bad', accent: 'warn' }[bridgeKind(st)] || '');
  $('#foot-conn').textContent = bridgeLabel(st) + (c.connected ? ' · ' + t('ctrl.short_on') : '');
  const rq = ov.requirements || {};
  const badge = $('#nav-req-badge');
  if (rq.blocking) { badge.hidden = false; badge.textContent = rq.blocking; badge.className = 'badge'; }
  else if (rq.warnings) { badge.hidden = false; badge.textContent = rq.warnings; badge.className = 'badge warn'; }
  else badge.hidden = true;
  const up = ov.update || {};
  $('#nav-upd-badge').hidden = !up.available;
  if (up.available && XH.updToast !== up.latest) { XH.updToast = up.latest; toast(t('up.available', { v: up.latest }), 'info', 9000); }
}

const PRIMARY = {
  start: { icon: 'play', key: 'ov.p_start', kind: 'primary' },
  stop: { icon: 'stop', key: 'ov.p_stop', kind: 'danger' },
  fix: { icon: 'wrench', key: 'ov.p_fix', kind: 'warn' },
  reboot: { icon: 'rotate', key: 'ov.p_reboot', kind: 'warn' },
  starting: { icon: 'refresh', key: 'ov.p_starting', kind: 'primary', busy: true },
  stopping: { icon: 'refresh', key: 'ov.p_stopping', kind: '', busy: true },
};
function renderOverview(ov) {
  const b = ov.bridge, st = b.state, p = PRIMARY[ov.primary] || PRIMARY.start;
  const btn = $('#ov-primary');
  btn.className = 'btn xl ' + p.kind;
  btn.innerHTML = icon(p.icon, p.busy ? 'spin' : '') + `<span>${esc(t(p.key))}</span>`;
  btn.disabled = !!p.busy;
  btn.dataset.action = ov.primary;
  const ring = $('#ov-ring');
  ring.className = 'hero-ring ' + ({ running: 'ok', error: 'bad', starting: 'busy', stopping: 'busy' }[st] || (ov.primary === 'fix' || ov.primary === 'reboot' ? 'warn' : ''));
  let title = t('ov.t_' + st), sub = '';
  if (st === 'running') sub = t('ov.s_running', { up: fmtDur(b.uptime_s), backend: b.backend });
  else if (st === 'starting' || st === 'stopping') sub = b.step || '';
  else if (st === 'error') sub = (b.error && b.error.message) || '';
  else if (ov.primary === 'fix') { title = t('ov.t_needs_fix'); sub = t('ov.s_needs_fix', { n: ov.requirements.blocking || 0 }); }
  else if (ov.primary === 'reboot') { title = t('ov.t_reboot'); sub = t('ov.s_reboot'); }
  else sub = t('ov.s_ready');
  $('#ov-title').textContent = title;
  $('#ov-sub').textContent = sub;
  const mute = $('#ov-mute');
  mute.hidden = st !== 'running';
  mute.innerHTML = icon(ov.muted ? 'play' : 'pause') + `<span>${esc(t(ov.muted ? 'ov.resume' : 'ov.pause'))}</span>`;
  mute.dataset.muted = ov.muted ? '1' : '';
  $('#ov-alert').innerHTML = st === 'error' && b.error ? errorHtml(b.error) : '';

  const rq = ov.requirements || {};
  const rrow = (label, item, extraOk) => {
    if (rq.busy && !item) return `<div class="ready-row"><span class="lbl">${esc(label)}</span>${chip('accent', t('common.checking'))}</div>`;
    if (!item) return `<div class="ready-row"><span class="lbl">${esc(label)}</span>${chip('off', '—')}</div>`;
    const k = { ok: 'ok', missing: 'bad', mismatch: 'bad', warning: 'warn', info: 'info' }[item.status] || 'off';
    return `<div class="ready-row"><span class="lbl">${esc(label)}</span>${chip(k, item.status === 'ok' ? (extraOk || item.installed) : t('status.' + item.status))}</div>`;
  };
  $('#ov-ready').innerHTML =
    `<div class="ready-row"><span class="lbl"><b>${esc(t('ov.overall'))}</b></span>${rq.ready == null ? chip('accent', t('common.checking')) : rq.ready ? chip('ok', t('ov.ready')) : chip('bad', t('ov.not_ready', { n: rq.blocking }))}</div>` +
    rrow(t('req.n.engine'), rq.engine) + rrow(t('req.n.usbip_win2'), rq.usbip) + rrow(t('req.n.usbip_driver'), rq.driver) +
    `<div class="ready-row"><span class="lbl">${esc(t('ov.validated'))}</span>${ov.verified ? chip('ok', t('common.yes')) : chip('off', t('common.not_yet'))}</div>`;

  const engOn = (b.engine_pids || []).length > 0;
  const fr = b.frames || {};
  const card = (iconName, title, kind, value, sub) => `<div class="card stat"><div class="stat-top"><span>${esc(title)}</span><span class="stat-icon ${kind}">${icon(iconName)}</span></div><b>${esc(value)}</b><small>${esc(sub || '')}</small></div>`;
  const drv = rq.driver;
  $('#ov-cards').innerHTML =
    card('power', t('ov.c_bridge'), bridgeKind(st) === 'accent' ? 'warn' : bridgeKind(st), bridgeLabel(st), st === 'running' ? t('ov.uptime', { up: fmtDur(b.uptime_s) }) : (b.step || '')) +
    card('cpu', t('ov.c_engine'), engOn ? 'ok' : (rq.engine && rq.engine.status !== 'ok' ? 'bad' : ''), engOn ? t('common.running') : (rq.engine && rq.engine.status !== 'ok' ? t('status.' + rq.engine.status) : t('common.not_running')), rq.engine ? rq.engine.installed : '') +
    card('usb', t('ov.c_driver'), drv ? ({ ok: 'ok', warning: 'warn' }[drv.status] || 'bad') : '', drv ? (drv.status === 'ok' ? t('common.active') : t('status.' + drv.status)) : '—', b.virtual_ok ? t('ov.virtual_on') : t('ov.virtual_off')) +
    card('gamepad', t('ov.c_ctrl'), ov.controller.connected ? 'ok' : (!ov.controller.selected ? 'warn' : ''), !ov.controller.selected ? t('ctrl.not_selected') : (ov.controller.connected ? t('common.connected') : t('ctrl.off')), ov.controller.connected ? t('ctrl.slot', { n: ov.controller.slot }) : (ov.controller.selected ? t('ctrl.turn_on') : t('ov.choose_ctrl')));

  const SI = { audio: 'audio', engine: 'cpu', virtual: 'usb', backend: 'layers', controller: 'gamepad' };
  $('#ov-pipeline').innerHTML = ov.stages.map((s, i) => {
    const k = { ok: 'ok', active: 'ok', idle: 'warn', warn: 'warn', muted: 'warn', off: '' }[s.status] || '';
    const label = t('stage.' + s.id + (s.id === 'backend' && s.detail ? '_' + s.detail : ''), null, t('stage.' + s.id));
    const stTxt = t('stage_st.' + s.status, null, s.status);
    return (i ? `<span class="arrow" aria-hidden="true">${icon('arrow')}</span>` : '') +
      `<div class="stage ${k}" role="listitem"><div class="st-top">${icon(SI[s.id])}<span>${esc(label)}</span></div>${chip(k || 'off', stTxt)}</div>`;
  }).join('');
  const hint = ov.audio_hint === 'no_sound';
  if (hint !== XH.audioHintShown) {
    XH.audioHintShown = hint;
    $('#ov-audio-hint').innerHTML = hint ? `<div class="alert warn" style="margin-top:14px">${icon('audio')}<div class="a-body"><b>${esc(t('ov.nosound_t'))}</b><p>${esc(t('ov.nosound_p'))}</p>
      <ol class="hint-list"><li>${esc(t('ov.nosound_1'))}</li><li>${esc(t('ov.nosound_2'))}</li><li>${esc(t('ov.nosound_3'))}</li><li>${esc(t('ov.nosound_4'))}</li></ol>
      <div class="actions"><button class="btn sm primary" data-open-ss>${icon('arrow')}<span>${esc(t('ss.open'))}</span></button><button class="btn sm" data-sound-settings>${icon('audio')}<span>${esc(t('ov.nosound_sound'))}</span></button><button class="btn sm" data-nav="bridge">${icon('rotate')}<span>${esc(t('nav.bridge'))}</span></button></div></div></div>` : '';
  }
}
document.addEventListener('click', (e) => {
  if (e.target.closest('[data-open-ss]')) call('open_url', 'https://space_station.flydigi.com/');
  else if (e.target.closest('[data-sound-settings]')) call('open_sound_settings');
  else { const n = e.target.closest('[data-nav]'); if (n && n.closest('#ov-audio-hint')) go(n.dataset.nav); }
});

async function pollOverview() {
  const ov = await call('overview');
  if (!ov || !ov.bridge) return;
  // Space Station keeps a handle to the previous (re-attached) virtual APEX 6 Pro:
  // remind the user to refresh it whenever the bridge (re)enters Running.
  const st = ov.bridge.state;
  if (st === 'running' && XH.lastBridgeState && XH.lastBridgeState !== 'running') toast(t('ss.refresh_toast'), 'info', 9000);
  XH.lastBridgeState = st;
  XH.ov = ov;
  renderHeader(ov);
  if (XH.page === 'overview') renderOverview(ov);
}

async function primaryAction() {
  const a = $('#ov-primary').dataset.action;
  if (a === 'start') startBridge();
  else if (a === 'stop') stopBridge();
  else if (a === 'fix') go('install');
  else if (a === 'reboot') askReboot();
}
async function startBridge() {
  if (XH.ov && !XH.ov.admin) return needAdmin(XH.page, 'start');
  const r = await call('bridge_start');
  toast(r.message, r.ok ? 'info' : 'warn');
  pollOverview();
}
async function stopBridge() {
  const r = await call('bridge_stop');
  toast(r.message, r.ok ? 'info' : 'warn');
  pollOverview();
}

// ------------------------------------------------------------------ requirements
function reqStatusChip(i) {
  const k = { ok: 'ok', missing: 'bad', mismatch: 'bad', warning: 'warn', info: 'info' }[i.status] || 'off';
  return chip(k, t('status.' + i.status));
}
const REQ_ACTION = {
  install_usbip: 'fix', install_engine: 'fix', configure: 'fix', controllers: 'controllers',
  uninstall_legacy: 'uninstall', reboot: 'reboot', repair_app: 'repair',
};
function renderRequirements(r) {
  const d = r.data;
  if (r.error) { $('#req-summary').innerHTML = errorHtml(r.error); }
  if (!d) {
    $('#req-rows').innerHTML = `<tr><td colspan="5" class="empty">${esc(r.busy ? t('req.scanning') : t('common.loading'))}</td></tr>`;
    return;
  }
  const sum = d.ready
    ? `<div class="alert ok">${icon('check')}<div class="a-body"><b>${esc(t('req.all_ok'))}</b><p>${esc(t('req.scanned', { at: d.scanned_at, s: d.duration_s }))}</p></div></div>`
    : `<div class="alert warn">${icon('alert')}<div class="a-body"><b>${esc(t('req.need', { n: d.blocking }))}</b><p>${esc(t('req.need_help'))}</p></div></div>`;
  $('#req-summary').innerHTML = (d.reboot_required ? `<div class="alert warn">${icon('rotate')}<div class="a-body"><b>${esc(t('ov.t_reboot'))}</b><p>${esc(t('ov.s_reboot'))}</p><div class="actions"><button class="btn sm warn" data-err-action="reboot">${esc(t('reboot.now'))}</button></div></div></div>` : '') + sum;
  $('#req-rows').innerHTML = d.items.map((i) => {
    const act = i.action && REQ_ACTION[i.action];
    let btn = '';
    if (act === 'fix') btn = `<button class="btn sm primary" data-fix="${esc(i.id)}">${esc(t('req.fix'))}</button>`;
    else if (act === 'controllers') btn = `<button class="btn sm" data-go="controllers">${esc(t('req.choose'))}</button>`;
    else if (act === 'uninstall') btn = `<button class="btn sm" data-go="uninstall">${esc(t('req.remove'))}</button>`;
    else if (act === 'reboot') btn = `<button class="btn sm warn" data-err-action="reboot">${esc(t('reboot.now'))}</button>`;
    const detail = i.detail || i.tip ? `<div class="detail">${esc(i.detail || '')}</div>${i.tip ? `<details class="tech"><summary>${esc(t('req.more'))}</summary><pre>${esc(i.tip)}${i.shared ? '\n' + esc(t('req.shared')) : ''}</pre></details>` : ''}` : '';
    return `<tr><td><div class="name">${esc(t('req.n.' + i.id, null, i.name))}</div>${detail}</td><td class="small">${esc(i.expected)}</td><td class="small">${esc(i.installed)}</td><td>${reqStatusChip(i)}</td><td style="text-align:right">${btn}</td></tr>`;
  }).join('');
  $('#req-fixall').disabled = !(d.fixable && d.fixable.length);
}
async function loadRequirements(force) {
  if (force) await call('requirements_scan');
  every('req', 800, async () => {
    const r = await call('requirements_result');
    renderRequirements(r);
    $('#req-rescan').disabled = !!r.busy;
    if (!r.busy && r.data) stop('req');
    if (!r.busy && !r.data && !force) { force = true; await call('requirements_scan'); }
  });
}
PAGE_ENTER.requirements = () => loadRequirements(false);
PAGE_LEAVE.requirements = () => stop('req');

// ------------------------------------------------------------------ install wizard
const STEP_KEYS = ['compat', 'detect', 'download', 'install', 'controller', 'validate'];
function renderInstall(s) {
  const steps = (s.steps && s.steps.length) ? s.steps : STEP_KEYS.map((id) => ({ id, status: 'pending', detail: '' }));
  $('#inst-steps').innerHTML = steps.map((st, i) =>
    `<li class="${st.status}"><span class="num">${st.status === 'done' ? '✓' : st.status === 'failed' ? '!' : st.status === 'skipped' ? '–' : i + 1}</span><div><div class="s-lbl">${esc(t('inst.s.' + st.id))}</div><div class="s-st">${esc(t('step.' + st.status))}${st.detail ? ' — ' + esc(st.detail) : ''}</div></div></li>`).join('');
  const pct = s.overall || 0;
  $('#inst-pct').textContent = pct + '%';
  $('#inst-bar i').style.width = pct + '%';
  $('#inst-bar').setAttribute('aria-valuenow', pct);
  const state = s.state || 'idle';
  $('#inst-state').outerHTML = `<span id="inst-state">${chip({ running: 'accent', done: 'ok', failed: 'bad', cancelled: 'warn' }[state] || 'off', t('job.' + state))}</span>`;
  $('#inst-title').textContent = state === 'idle' ? t('inst.title_idle') : t('inst.title_run');
  $('#inst-current').textContent = s.current ? t('inst.current', { op: s.current }) : '';
  const dl = s.download;
  $('#inst-download').hidden = !dl;
  if (dl) {
    $('#inst-dl-lbl').textContent = `${dl.name}: ${dl.pct}% (${(dl.received / 1048576).toFixed(1)} / ${(dl.total / 1048576).toFixed(1)} MB)`;
    $('#inst-dl-bar').style.width = dl.pct + '%';
  }
  const comps = (s.steps || []).filter((x) => x.detail);
  $('#inst-comps').innerHTML = comps.map((c) => `<div class="comp-row"><span class="lbl">${esc(t('inst.s.' + c.id))}</span>${chip({ done: 'ok', skipped: 'off', failed: 'bad', running: 'accent' }[c.status] || 'off', t('step.' + c.status))}</div>`).join('');
  $('#inst-cancel').disabled = !s.can_cancel;
  $('#inst-cancel-reason').textContent = state === 'running' && !s.can_cancel && s.cancel_reason ? s.cancel_reason : '';
  $('#inst-start').disabled = state === 'running';
  $('#inst-start span').textContent = state === 'idle' ? t('inst.start') : t('inst.again');
  const log = $('#inst-log');
  const atBottom = log.scrollHeight - log.scrollTop - log.clientHeight < 30;
  log.textContent = (s.log || []).join('\n');
  if (atBottom) log.scrollTop = log.scrollHeight;
  let alert = '';
  if (state === 'failed' && s.error) alert = errorHtml(s.error);
  else if (state === 'done' && s.reboot_required) alert = `<div class="alert warn">${icon('rotate')}<div class="a-body"><b>${esc(t('ov.t_reboot'))}</b><p>${esc(t('inst.reboot'))}</p><div class="actions"><button class="btn sm warn" data-err-action="reboot">${esc(t('reboot.now'))}</button></div></div></div>`;
  else if (state === 'done') alert = `<div class="alert ok">${icon('check')}<div class="a-body"><b>${esc(t('inst.done'))}</b><p>${esc(s.result && s.result.ready ? t('inst.done_ready') : t('inst.done_check'))}</p><div class="actions"><button class="btn sm primary" data-go="${s.result && s.result.ready ? 'overview' : 'requirements'}">${esc(t('common.continue'))}</button></div></div></div>`;
  $('#inst-alert').innerHTML = alert;
}
async function loadInstall() {
  every('inst', 500, async () => {
    const s = await call('install_status');
    renderInstall(s || {});
    if (!s || s.state !== 'running') stop('inst');
  });
}
async function startInstall(only) {
  if (XH.ov && !XH.ov.admin) return needAdmin('install');
  const body = `<p>${esc(t('inst.confirm_1'))}</p><ul><li>${esc(t('inst.confirm_2'))}</li><li>${esc(t('inst.confirm_3'))}</li><li>${esc(t('inst.confirm_4'))}</li><li>${esc(t('inst.confirm_5'))}</li></ul>`;
  if (!(await confirmDlg(t('inst.confirm_t'), body, t('inst.start'), 'primary', 'wrench'))) return;
  const r = await call('install_start', only || null);
  if (!result(r)) return;
  go('install');
  loadInstall();
}
PAGE_ENTER.install = () => loadInstall();
PAGE_LEAVE.install = () => stop('inst');

// ------------------------------------------------------------------ bridge control
function renderBridge(s) {
  const st = s.state;
  $('#br-chip').outerHTML = `<span id="br-chip">${chip(bridgeKind(st), bridgeLabel(st))}</span>`;
  $('#br-step').textContent = st === 'starting' || st === 'stopping' ? s.step : '';
  $('#br-start').disabled = !(st === 'stopped' || st === 'error');
  $('#br-stop').disabled = !(st === 'running' || st === 'starting');
  $('#br-restart').disabled = st !== 'running';
  $('#br-start').innerHTML = icon(st === 'starting' ? 'refresh' : 'play', st === 'starting' ? 'spin' : '') + `<span>${esc(st === 'starting' ? t('ov.p_starting') : t('br.start'))}</span>`;
  const fr = s.frames || {};
  const m = (k, v) => `<div class="metric"><span>${esc(t('br.m.' + k))}</span><b>${esc(v == null || v === '' ? '—' : v)}</b></div>`;
  $('#br-metrics').innerHTML = [
    m('status', bridgeLabel(st)), m('uptime', st === 'running' ? fmtDur(s.uptime_s) : '—'), m('pid', s.server_pid),
    m('port', s.port + (s.listening ? ' · ' + t('br.listening') : '')),
    m('virtual', s.virtual_ok ? t('common.present') : t('common.absent')), m('usbip_port', s.usbip_port),
    m('engine', (s.engine_pids || []).length ? t('common.running') + ' (pid ' + s.engine_pids.join(', ') + ')' : t('common.not_running')),
    m('backend', s.backend), m('slot', s.slot >= 0 ? s.slot : t('ctrl.not_selected')),
    m('frames', fr.age_s == null ? '—' : t('br.frames', { n: fr.frames, nz: fr.nonzero, age: Math.round(fr.age_s) })),
    m('verdict', fr.verdict ? t('verdict.' + fr.verdict, null, fr.summary) : '—'),
  ].join('');
  $('#br-alert').innerHTML = st === 'error' && s.error ? errorHtml(s.error) : '';
  $('#br-verified').outerHTML = `<span id="br-verified">${s.verified ? chip('ok', t('br.validated')) : chip('off', t('common.not_yet'))}</span>`;
  $('#br-works').disabled = st !== 'running';
  const ev = $('#br-events');
  ev.textContent = (s.events || []).join('\n') || t('br.no_events');
  ev.scrollTop = ev.scrollHeight;
}
PAGE_ENTER.bridge = () => every('bridge', 1000, async () => { const s = await call('bridge_status'); if (s && s.state) renderBridge(s); });
PAGE_LEAVE.bridge = () => stop('bridge');

// ------------------------------------------------------------------ controllers
let ctData = null, testerSlot = -1;
function padCard(c, sel, backend) {
  if (!c.connected) return `<div class="pad-card off"><div class="pad-head"><div class="pad-ico">${icon('gamepad')}</div><div><b>${esc(t('ctrl.slot', { n: c.slot }))}</b><small>${esc(t('common.disconnected'))}</small></div></div></div>`;
  const kindTxt = c.kind === 'virtual' ? t('ctrl.virtual') : c.kind === 'physical' ? t('ctrl.physical') : t('ctrl.unknown');
  const kindChip = chip(c.kind === 'virtual' ? 'info' : c.kind === 'physical' ? 'ok' : 'warn', kindTxt + (c.kind_reliable ? '' : ' (' + t('ctrl.guess') + ')'));
  const ids = c.vid ? `${c.vid}:${c.pid}` : t('ctrl.no_ids');
  const selected = c.slot === sel;
  const virt = c.kind === 'virtual';
  return `<div class="pad-card ${selected ? 'selected' : ''}" data-slot="${c.slot}">
    <div class="pad-head"><div class="pad-ico">${icon('gamepad')}</div><div style="flex:1"><b>${esc(c.name)}</b><small>${esc(t('ctrl.slot', { n: c.slot }))} · ${esc(ids)}${c.packet_rate != null ? ' · ' + c.packet_rate + ' pkt/s' : ''}</small></div>${selected ? chip('accent', t('ctrl.output')) : ''}</div>
    <div>${chip('ok', t('common.connected'))} ${kindChip}</div>
    <div class="mini-axes" data-live="${c.slot}">
      <div>LT <b data-k="lt">0</b><div class="bar"><i data-b="lt"></i></div></div><div>RT <b data-k="rt">0</b><div class="bar"><i data-b="rt"></i></div></div>
      <div>${esc(t('ctrl.left_stick'))} <b data-k="ls">0, 0</b></div><div>${esc(t('ctrl.right_stick'))} <b data-k="rs">0, 0</b></div>
      <div style="grid-column:1/3">${esc(t('ctrl.buttons'))}: <b data-k="btn">—</b></div>
    </div>
    <div class="actions">
      <button class="btn sm" data-test="left" ${virt ? 'disabled' : ''}>${esc(t('ctrl.t_left'))}</button>
      <button class="btn sm" data-test="right" ${virt ? 'disabled' : ''}>${esc(t('ctrl.t_right'))}</button>
      <button class="btn sm" data-test="both" ${virt ? 'disabled' : ''}>${esc(t('ctrl.t_both'))}</button>
      <button class="btn sm ${selected ? '' : 'primary'}" data-select ${selected || virt ? 'disabled' : ''}>${esc(selected ? t('ctrl.selected') : t('ctrl.select'))}</button>
    </div>
    ${c.kind === 'unknown' ? `<p class="note">${esc(t('ctrl.ambiguous'))}</p>` : ''}
  </div>`;
}
async function scanControllers() {
  $('#ct-rescan').disabled = true;
  $('#ct-pads').innerHTML = `<div class="card empty">${esc(t('ctrl.scanning'))}</div>`;
  const d = await call('controllers_scan');
  $('#ct-rescan').disabled = false;
  ctData = d;
  if (!d || !d.controllers) { $('#ct-pads').innerHTML = `<div class="card empty">${esc(t('common.failed'))}</div>`; return; }
  let alert = '';
  if (!d.available) alert = `<div class="alert bad">${icon('error')}<div class="a-body"><b>${esc(t('ctrl.no_xinput'))}</b></div></div>`;
  else if (d.backend !== 'xinput') alert = `<div class="alert info">${icon('info')}<div class="a-body"><b>${esc(t('ctrl.k5_t'))}</b><p>${esc(t('ctrl.k5'))}</p></div></div>`;
  else if (d.selected < 0) alert = `<div class="alert warn">${icon('alert')}<div class="a-body"><b>${esc(t('ctrl.choose_t'))}</b><p>${esc(t('ctrl.choose'))}</p></div></div>`;
  if (d.bridge_running) alert += `<div class="alert info">${icon('info')}<div class="a-body"><p>${esc(t('ctrl.running_note'))}</p></div></div>`;
  $('#ct-alert').innerHTML = alert;
  const connected = d.controllers.filter((c) => c.connected);
  $('#ct-pads').innerHTML = connected.length ? d.controllers.map((c) => padCard(c, d.selected, d.backend)).join('') :
    `<div class="card empty">${icon('gamepad')}<p>${esc(t('ctrl.none'))}</p></div>`;
  const firstPhys = connected.find((c) => c.slot === d.selected) || connected.find((c) => c.kind !== 'virtual') || connected[0];
  if (testerSlot < 0 || !connected.find((c) => c.slot === testerSlot)) testerSlot = firstPhys ? firstPhys.slot : -1;
  renderTesterSlots(connected);
}
function renderTesterSlots(connected) {
  const seg = $('#ct-tester-slot');
  seg.innerHTML = [0, 1, 2, 3].map((n) => `<button data-ts="${n}" aria-pressed="${n === testerSlot}" ${connected.find((c) => c.slot === n) ? '' : 'disabled'}>${esc(t('ctrl.slot', { n }))}</button>`).join('');
}
document.addEventListener('click', async (e) => {
  const card = e.target.closest('.pad-card');
  if (!card) return;
  const slot = Number(card.dataset.slot);
  const tb = e.target.closest('[data-test]');
  if (tb) {
    tb.disabled = true;
    const r = await call('controller_test', slot, tb.dataset.test);
    tb.disabled = false;
    toast(r.message, r.ok ? 'ok' : 'bad');
    return;
  }
  if (e.target.closest('[data-select]')) {
    const c = ctData.controllers.find((x) => x.slot === slot);
    if (c && !c.kind_reliable) {
      const ok = await confirmDlg(t('ctrl.confirm_t'), `<p>${esc(t('ctrl.confirm', { n: slot }))}</p>`, t('ctrl.select'));
      if (!ok) return;
    }
    const r = await call('controller_select', slot);
    if (result(r)) { testerSlot = slot; scanControllers(); pollOverview(); }
  }
});
document.addEventListener('click', (e) => {
  const b = e.target.closest('[data-ts]');
  if (!b) return;
  testerSlot = Number(b.dataset.ts);
  if (XH.circOn) circToggle(true);
  if ($('#gp-poll-res')) $('#gp-poll-res').textContent = '';
  $$('#ct-tester-slot button').forEach((x) => x.setAttribute('aria-pressed', String(Number(x.dataset.ts) === testerSlot)));
});

// Gamepad tester: landscape diagram + axes + button tiles (Gamepad API order).
const GP_BTNS = [['a', 'A'], ['b', 'B'], ['x', 'X'], ['y', 'Y'], ['lb', 'LB'], ['rb', 'RB'], ['lt', 'LT'], ['rt', 'RT'],
  ['back', 'Back'], ['start', 'Start'], ['ls', 'LS'], ['rs', 'RS'], ['up', 'Up'], ['down', 'Down'], ['left', 'Left'], ['right', 'Right']];
const GP_LS = { cx: 190, cy: 165 }, GP_RS = { cx: 390, cy: 228 };
const gpRate = { last: null, t: 0, n: 0, rate: 0 };
function buildGamepad() {
  const face = [['y', 450, 133], ['x', 418, 165], ['b', 482, 165], ['a', 450, 197]];
  const dpad = [['up', 239, 196, 22, 26], ['down', 239, 242, 22, 26], ['left', 211, 222, 28, 22], ['right', 261, 222, 28, 22]];
  const svg = `<svg viewBox="0 0 640 390" aria-hidden="true">
    <g class="trg"><rect class="trg-bg" x="168" y="10" width="76" height="34" rx="9"/><rect class="trg-fill" data-tf="lt" x="168" y="44" width="76" height="0" rx="9"/><text x="206" y="32" text-anchor="middle">LT</text></g>
    <g class="trg"><rect class="trg-bg" x="396" y="10" width="76" height="34" rx="9"/><rect class="trg-fill" data-tf="rt" x="396" y="44" width="76" height="0" rx="9"/><text x="434" y="32" text-anchor="middle">RT</text></g>
    <rect class="btnc" data-b="lb" x="150" y="54" width="112" height="22" rx="11"/><text x="206" y="69" text-anchor="middle">LB</text>
    <rect class="btnc" data-b="rb" x="378" y="54" width="112" height="22" rx="11"/><text x="434" y="69" text-anchor="middle">RB</text>
    <path class="body" d="M200 88C250 78 390 78 440 88C500 98 540 120 560 170C585 235 610 310 590 345C572 378 530 380 505 350C485 325 465 295 440 285C400 272 240 272 200 285C175 295 155 325 135 350C110 380 68 378 50 345C30 310 55 235 80 170C100 120 140 98 200 88Z"/>
    <circle class="stick-base" cx="${GP_LS.cx}" cy="${GP_LS.cy}" r="34"/><circle class="stick" data-s="ls" cx="${GP_LS.cx}" cy="${GP_LS.cy}" r="19"/>
    <circle class="stick-base" cx="${GP_RS.cx}" cy="${GP_RS.cy}" r="34"/><circle class="stick" data-s="rs" cx="${GP_RS.cx}" cy="${GP_RS.cy}" r="19"/>
    <rect class="dpad-c" x="239" y="222" width="22" height="22"/>
    ${dpad.map(([k, x, y, w, h]) => `<rect class="btnc" data-b="${k}" x="${x}" y="${y}" width="${w}" height="${h}" rx="4"/>`).join('')}
    ${face.map(([k, x, y]) => `<circle class="btnc face" data-b="${k}" cx="${x}" cy="${y}" r="16"/><text class="fl" x="${x}" y="${y + 5}" text-anchor="middle">${k.toUpperCase()}</text>`).join('')}
    <rect class="btnc" data-b="back" x="278" y="158" width="28" height="15" rx="7.5"/><text x="292" y="190" text-anchor="middle" class="sm">BACK</text>
    <rect class="btnc" data-b="start" x="334" y="158" width="28" height="15" rx="7.5"/><text x="348" y="190" text-anchor="middle" class="sm">START</text>
  </svg>`;
  const plot = (k, label) => `<div class="axis-card"><div class="ax-head"><b>${esc(label)}</b><span class="mono small" data-g="${k}-btn"></span></div>
    <svg viewBox="0 0 120 120" class="ax-plot"><circle cx="60" cy="60" r="56" class="ax-ring"/><circle cx="60" cy="60" r="8" class="ax-dz"/>
      <circle cx="60" cy="60" r="50" class="ax-ideal"/><polygon class="ax-circ" data-c="${k}" points=""/>
      <line x1="4" y1="60" x2="116" y2="60" class="ax-cross"/><line x1="60" y1="4" x2="60" y2="116" class="ax-cross"/>
      <line x1="60" y1="60" x2="60" y2="60" class="ax-vec" data-v="${k}"/><circle cx="60" cy="60" r="6" class="ax-dot" data-d="${k}"/></svg>
    <div class="ax-vals mono"><span>X <b data-g="${k}x">0.000</b></span><span>Y <b data-g="${k}y">0.000</b></span></div>
    <div class="ax-raw mono small muted" data-g="${k}raw">0, 0</div><div class="ax-cres mono small" data-cr="${k}"></div></div>`;
  const trig = (k) => `<div class="trig-row"><span class="mono"><b>${k.toUpperCase()}</b></span><div class="bar"><i data-gb="${k}"></i></div><span class="mono" data-g="${k}">0.000</span><span class="mono small muted" data-g="${k}raw">0</span></div>`;
  $('#gp-wrap').innerHTML = `
    <div class="gp-status" id="gp-status" role="status"></div>
    <div class="gp-tools">
      <button class="btn sm" id="gp-circ" aria-pressed="false">${icon('circle')}<span>${esc(t('ct.circ'))}</span></button>
      <button class="btn sm ghost" id="gp-circ-reset">${icon('refresh')}<span>${esc(t('ct.circ_reset'))}</span></button>
      <button class="btn sm" id="gp-poll">${icon('clock')}<span>${esc(t('ct.poll'))}</span></button>
      <span class="gp-poll-res" id="gp-poll-res" role="status"></span>
    </div>
    <p class="note" id="gp-circ-help" hidden>${esc(t('ct.circ_help'))}</p>
    <div class="gp" role="img" aria-label="${esc(t('ct.tester'))}">${svg}</div>
    <div class="gp-sec"><h4>${esc(t('ctrl.axes', null, 'Axes'))}</h4>
      <div class="gp-axes">${plot('ls', t('ctrl.left_stick'))}${plot('rs', t('ctrl.right_stick'))}
        <div class="axis-card trig-card"><div class="ax-head"><b>${esc(t('ctrl.triggers', null, 'Triggers'))}</b></div>${trig('lt')}${trig('rt')}
          <p class="note">${esc(t('ctrl.tester_note'))}</p></div></div></div>
    <div class="gp-sec"><h4>${esc(t('ctrl.buttons'))}</h4>
      <div class="gp-btns">${GP_BTNS.map(([k, l], i) => `<div class="gb" data-gt="${k}"><span class="gi">B${i}</span><b>${esc(l)}</b><span class="gv mono" data-gv="${k}">0.00</span></div>`).join('')}</div></div>`;
  if (XH.circOn) { $('#gp-circ').setAttribute('aria-pressed', 'true'); $('#gp-circ').classList.add('primary'); $('#gp-circ-help').hidden = false; }
}
function renderTester(s) {
  const wrap = $('#gp-wrap');
  if (!wrap || !$('.gp svg', wrap)) return;
  const now = performance.now();
  if (s.connected && s.packet !== gpRate.last) { gpRate.n++; gpRate.last = s.packet; }
  if (now - gpRate.t > 1000) { gpRate.rate = gpRate.n; gpRate.n = 0; gpRate.t = now; }
  wrap.classList.toggle('off', !s.connected);
  $('#gp-status').innerHTML = s.connected
    ? `${icon('check')}<span>${esc(t('ctrl.slot', { n: s.slot }))} · ${esc(t('ctrl.connected', null, 'Connected'))} · ${esc(t('ctrl.packet', null, 'Packet'))} #${s.packet} · ${gpRate.rate} ${esc(t('ctrl.rate', null, 'changes/s'))}</span>`
    : `${icon('alert')}<span>${esc(t('ctrl.no_pad', { n: s.slot }, 'No controller on slot ' + s.slot))}</span>`;
  const st = s.connected ? s : { buttons: [], lt: 0, rt: 0, lx: 0, ly: 0, rx: 0, ry: 0 };
  const on = new Set(st.buttons);
  if (st.lt > 30) on.add('lt');
  if (st.rt > 30) on.add('rt');
  $$('[data-b]', wrap).forEach((el) => el.classList.toggle('on', on.has(el.dataset.b)));
  const n = (v) => Math.max(-1, Math.min(1, v / (v < 0 ? 32768 : 32767)));
  for (const [k, x, y, c] of [['ls', st.lx, st.ly, GP_LS], ['rs', st.rx, st.ry, GP_RS]]) {
    const nx = n(x), ny = n(y);
    const el = $(`[data-s=${k}]`, wrap);
    el.setAttribute('cx', c.cx + nx * 15); el.setAttribute('cy', c.cy - ny * 15);
    el.classList.toggle('on', on.has(k));
    const d = $(`[data-d=${k}]`, wrap), v = $(`[data-v=${k}]`, wrap);
    d.setAttribute('cx', 60 + nx * 50); d.setAttribute('cy', 60 - ny * 50);
    v.setAttribute('x2', 60 + nx * 50); v.setAttribute('y2', 60 - ny * 50);
    d.classList.toggle('on', on.has(k));
    $(`[data-g=${k}x]`, wrap).textContent = nx.toFixed(3);
    $(`[data-g=${k}y]`, wrap).textContent = ny.toFixed(3);
    $(`[data-g=${k}raw]`, wrap).textContent = `${x}, ${y}`;
    $(`[data-g=${k}-btn]`, wrap).textContent = on.has(k) ? t('ctrl.pressed', null, 'pressed') : '';
  }
  for (const k of ['lt', 'rt']) {
    const v = st[k] / 255;
    $(`[data-gb=${k}]`, wrap).style.width = (v * 100) + '%';
    $(`[data-g=${k}]`, wrap).textContent = v.toFixed(3);
    $(`[data-g=${k}raw]`, wrap).textContent = st[k];
    const f = $(`[data-tf=${k}]`, wrap);
    f.setAttribute('height', 34 * v); f.setAttribute('y', 44 - 34 * v);
  }
  GP_BTNS.forEach(([k]) => {
    const val = k === 'lt' || k === 'rt' ? st[k] / 255 : (on.has(k) ? 1 : 0);
    const tile = $(`[data-gt=${k}]`, wrap);
    tile.classList.toggle('on', val > 0.12);
    tile.style.setProperty('--fill', (val * 100) + '%');
    $(`[data-gv=${k}]`, wrap).textContent = val.toFixed(2);
  });
}
function renderLive(states) {
  for (const s of states) {
    const box = $(`[data-live="${s.slot}"]`);
    if (box && s.connected) {
      box.querySelector('[data-k=lt]').textContent = s.lt;
      box.querySelector('[data-k=rt]').textContent = s.rt;
      box.querySelector('[data-b=lt]').style.width = (s.lt / 2.55) + '%';
      box.querySelector('[data-b=rt]').style.width = (s.rt / 2.55) + '%';
      box.querySelector('[data-k=ls]').textContent = `${s.lx}, ${s.ly}`;
      box.querySelector('[data-k=rs]').textContent = `${s.rx}, ${s.ry}`;
      box.querySelector('[data-k=btn]').textContent = s.buttons.length ? s.buttons.join(' ').toUpperCase() : '—';
    }
    if (s.slot === testerSlot) renderTester(s);
  }
}
async function loadMirror() {
  const r = await call('mirror_get');
  if (r) $('#ct-mirror').setAttribute('aria-checked', String(!!r.on));
}
PAGE_ENTER.controllers = () => {
  loadMirror();
  if (!$('#gp-wrap .gp svg')) buildGamepad();
  scanControllers();
  every('live', 50, async () => { const s = await call('controllers_live'); if (Array.isArray(s)) renderLive(s); });
};
PAGE_LEAVE.controllers = () => { stop('live'); if (XH.circOn) circToggle(false); };

// Circularity test: the backend samples the sticks at ~1 kHz and keeps the
// largest radius reached in each 5-degree sector; the trace is drawn on the axes.
function drawCirc(d) {
  for (const k of ['ls', 'rs']) {
    const c = d[k] || { bins: [] };
    const pts = [];
    (c.bins || []).forEach((r, i) => {
      if (r == null) return;
      const a = (i + 0.5) * (2 * Math.PI / c.bins.length);
      pts.push(`${(60 + Math.min(r, 1.15) * 50 * Math.cos(a)).toFixed(1)},${(60 - Math.min(r, 1.15) * 50 * Math.sin(a)).toFixed(1)}`);
    });
    const poly = $(`[data-c=${k}]`);
    if (poly) poly.setAttribute('points', pts.join(' '));
    const res = $(`[data-cr=${k}]`);
    if (res) res.textContent = c.avg_error == null ? (XH.circOn ? t('ct.circ_rotate') : '')
      : t('ct.circ_result', { e: c.avg_error.toFixed(1), c: c.coverage });
  }
}
async function circToggle(on) {
  XH.circOn = on;
  $('#gp-circ').setAttribute('aria-pressed', String(on));
  $('#gp-circ').classList.toggle('primary', on);
  $('#gp-circ-help').hidden = !on;
  if (on) {
    if (testerSlot < 0) { toast(t('ctrl.no_pad', { n: 0 }), 'warn'); return circToggle(false); }
    drawCirc(await call('circularity', 'start', testerSlot));
    every('circ', 120, async () => { const d = await call('circularity', 'get'); drawCirc(d); if (!d.active && XH.circOn) circToggle(false); });
  } else {
    stop('circ');
    drawCirc(await call('circularity', 'stop'));
  }
}
async function measurePoll() {
  if (testerSlot < 0) return;
  const b = $('#gp-poll'), out = $('#gp-poll-res');
  b.disabled = true;
  out.textContent = t('ct.poll_running');
  const r = await call('controller_poll_rate', testerSlot, 3);
  b.disabled = false;
  if (!r || !r.ok) { out.textContent = (r && r.message) ? t('ct.poll_move') : t('common.failed'); return; }
  out.innerHTML = `<b>${esc(r.nominal ? r.nominal + ' Hz' : '≈' + r.hz + ' Hz')}</b> <span class="muted">${esc(t('ct.poll_detail', { hz: r.hz, peak: r.peak_hz }))}</span>`;
}
document.addEventListener('click', (e) => {
  if (e.target.closest('#gp-circ')) circToggle(!XH.circOn);
  else if (e.target.closest('#gp-circ-reset')) call('circularity', 'reset').then(drawCirc);
  else if (e.target.closest('#gp-poll')) measurePoll();
});

// ------------------------------------------------------------------ haptics
const BASIC = [
  { k: 'strength', min: 0, max: 200, step: 5 },
  { k: 'xi_left_gain', min: 0, max: 200, step: 5 },
  { k: 'xi_right_gain', min: 0, max: 200, step: 5 },
];
let hpView = null;
function renderHaptics(v) {
  hpView = v;
  $$('#hp-presets button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.preset === v.preset)));
  $('#hp-basic').innerHTML = BASIC.map((s) => {
    const dis = s.k !== 'strength' && v.backend !== 'xinput';
    return `<div class="field" ${dis ? 'style="opacity:.5"' : ''}><label class="f-lbl" for="hp-${s.k}"><span>${esc(t('hp.k.' + s.k))}</span><output id="hp-o-${s.k}">${v[s.k]}%</output></label>
      <input type="range" id="hp-${s.k}" data-k="${s.k}" min="${s.min}" max="${s.max}" step="${s.step}" value="${v[s.k]}" ${dis ? 'disabled' : ''}>
      <span class="f-help">${esc(dis ? t('hp.k5_only') : t('hp.h.' + s.k))}</span></div>`;
  }).join('');
  $$('#hp-basic input').forEach((inp) => inp.addEventListener('input', () => {
    $('#hp-o-' + inp.dataset.k).textContent = inp.value + '%';
    $$('#hp-presets button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.preset === 'custom')));
  }));
  $('#hp-enabled').setAttribute('aria-checked', String(!v.muted));
  $$('#hp-backend button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.backend === v.backend)));
  $('#hp-slot').innerHTML = `<option value="-1">${esc(t('ctrl.not_selected'))}</option>` + [0, 1, 2, 3].map((n) => `<option value="${n}" ${n === v.slot ? 'selected' : ''}>${esc(t('ctrl.slot', { n }))}</option>`).join('');
  if (v.slot < 0) $('#hp-slot').value = '-1';
  $('#trigger-adv').hidden = v.backend !== 'k5';
  $('#trigger-na').hidden = v.backend === 'k5';
}
async function loadHaptics() {
  const v = await call('haptics_get');
  if (v && v.backend) renderHaptics(v);
  if (!XH.advBuilt) { buildAdvanced(); XH.advBuilt = true; }
  const cfg = await call('cfg');
  if (cfg) applyCfg(cfg);
}
PAGE_ENTER.haptics = loadHaptics;

// ---- advanced tuning (original panel parameters, translated) ----
const ADV = {
  motor: [
    { k: 'threshold', min: 0, max: 20, step: 0.5, dec: 1, l: ['Noise gate', 'Gerbang derau'], d: ['Sound below this level does not vibrate', 'Suara di bawah level ini tidak bergetar'] },
    { k: 'strength', min: 0, max: 200, step: 1, l: ['Vibration strength', 'Kekuatan getar'], d: ['Overall scale, 100 = original', 'Skala keseluruhan, 100 = asli'] },
    { k: 'boost_x', min: 0.5, max: 4, step: 0.1, dec: 1, l: ['Rotor gain', 'Gain rotor'], d: ['Eccentric rotors need overdrive to spin up', 'Rotor eksentrik butuh dorongan ekstra untuk berputar'] },
    { k: 'boost_add', min: 0, max: 200, step: 1, l: ['Spin-up floor', 'Lantai putaran'], d: ['Non-zero levels are raised to at least this (legacy curve)', 'Level bukan nol dinaikkan minimal ke sini (kurva lama)'] },
    { k: 'k5_rotor_gain', type: 'switch', l: ['Merged gain', 'Gain gabungan'], d: ['On = single-stage rotor curve (D1, recommended)', 'Aktif = kurva rotor satu tahap (D1, disarankan)'] },
    { k: 'k5_floor', min: 0, max: 254, step: 1, l: ['Curve floor', 'Lantai kurva'], d: ['Start level of the merged curve', 'Level awal kurva gabungan'] },
    { k: 'k5_gamma', min: 0.1, max: 2, step: 0.05, dec: 2, l: ['Curve exponent', 'Eksponen kurva'], d: ['<1 louder mid-range, >1 softer', '<1 tengah lebih kuat, >1 lebih lembut'] },
    { k: 'k5_knee', min: 50, max: 254, step: 1, l: ['Soft limit knee', 'Titik batas lembut'], d: ['Above this, tanh compression approaches 255', 'Di atas ini, kompresi tanh mendekati 255'] },
    { k: 'k5_transient_k', min: 0.5, max: 8, step: 0.1, dec: 1, l: ['Transient sensitivity', 'Sensitivitas transien'], d: ['Lower catches weaker hits', 'Lebih kecil menangkap pukulan lemah'] },
    { k: 'k5_transient_floor', min: 0, max: 30, step: 1, l: ['Transient floor', 'Ambang transien'], d: ['Absolute minimum for a hit', 'Batas minimum absolut sebuah pukulan'] },
    { k: 'k5_transient_hold_ms', min: 0, max: 400, step: 10, l: ['Hit hold (ms)', 'Tahan pukulan (ms)'], d: ['How long a detected hit is latched', 'Lama pukulan terdeteksi ditahan'] },
    { k: 'hold_ms', min: 0, max: 400, step: 10, l: ['Beat hold (ms)', 'Tahan ketukan (ms)'], d: ['Keeps gaps between beats from dropping to zero', 'Mencegah jeda antar ketukan turun ke nol'] },
    { k: 'pcm_gain', min: 100, max: 200, step: 1, l: ['Audio gain', 'Gain audio'], d: ['Slope of the soft-knee curve', 'Kemiringan kurva soft-knee'] },
  ],
  throttle: [
    { k: 'k5_min_iv', min: 0.03, max: 0.2, step: 0.005, ms: true, l: ['Write interval (ms)', 'Interval tulis (ms)'], d: ['Smaller = snappier; k5 dongle writes cost ~20 ms each', 'Lebih kecil = lebih responsif; tiap tulis dongle k5 ~20 ms'] },
    { k: 'k5_hard_iv', min: 0.02, max: 0.08, step: 0.002, ms: true, l: ['Minimum gap (ms)', 'Jeda minimum (ms)'], d: ['Absolute floor between two writes', 'Batas bawah mutlak antar dua tulis'] },
    { k: 'k5_jump_bypass', min: 0, max: 255, step: 5, l: ['Jump bypass', 'Lompatan bypass'], d: ['Level jump that sends a frame immediately (legacy)', 'Lompatan level yang langsung mengirim frame (lama)'] },
    { k: 'k5_jump_bypass_merged', min: 10, max: 255, step: 5, l: ['Jump bypass (merged)', 'Lompatan bypass (gabungan)'], d: ['Same for the merged curve', 'Sama untuk kurva gabungan'] },
    { k: 'engine_wave', type: 'switch', l: ['Engine waveform capture', 'Tangkap gelombang mesin'], d: ['Correlated with stream stalls upstream; off by default', 'Berkorelasi dengan macet aliran; mati secara default'] },
  ],
  impact: [
    { k: 'tr_enable', type: 'switch', l: ['Impact layer', 'Lapisan hentakan'], d: ['Off leaves only damping', 'Mati hanya menyisakan redaman'] },
    { k: 'tr_p2_max', min: 60, max: 255, step: 1, l: ['Impact strength', 'Kekuatan hentakan'] },
    { k: 'tr_head_ms', min: 5, max: 80, step: 1, l: ['Attack length (ms)', 'Durasi serangan (ms)'] },
    { k: 'tr_lockout_ms', min: 20, max: 250, step: 5, l: ['Repeat lockout (ms)', 'Jeda ulang (ms)'] },
    { k: 'tr_body_hold_ms', min: 0, max: 400, step: 10, l: ['Body hold (ms)', 'Tahan badan (ms)'] },
    { k: 'tr_release_ms', min: 60, max: 500, step: 10, l: ['Release (ms)', 'Lepas (ms)'] },
    { k: 'tr_p3_min', min: 20, max: 120, step: 5, l: ['Frequency min', 'Frekuensi min'] },
    { k: 'tr_p3_max', min: 20, max: 120, step: 5, l: ['Frequency max', 'Frekuensi maks'] },
    { k: 'tr_head_floor', min: 0, max: 120, step: 5, l: ['Attack threshold', 'Ambang serangan'] },
  ],
  damp: [
    { k: 'tf_enable', type: 'switch', l: ['Damping layer', 'Lapisan redaman'], d: ['Felt only while the finger presses the trigger', 'Hanya terasa saat jari menekan pelatuk'] },
    { k: 'tf_max', min: 20, max: 255, step: 1, l: ['Peak force', 'Gaya puncak'] },
    { k: 'tf_base', min: 1, max: 60, step: 1, l: ['Base force', 'Gaya dasar'] },
    { k: 'tf_attack_ms', min: 1, max: 80, step: 1, l: ['Rise (ms)', 'Naik (ms)'] },
    { k: 'tf_release_ms', min: 20, max: 600, step: 10, l: ['Fall (ms)', 'Turun (ms)'] },
  ],
  legacy: [
    { k: 'trig_burst', type: 'switch', l: ['Legacy burst', 'Ledakan lama'], d: ['Fixed-length mode 2; the impact layer replaces it', 'Mode 2 durasi tetap; digantikan lapisan hentakan'] },
    { k: 'trig_threshold', min: 0, max: 80, step: 1, l: ['Burst threshold', 'Ambang ledakan'] },
    { k: 'trig_burst_ms', min: 60, max: 400, step: 10, l: ['Burst length (ms)', 'Durasi ledakan (ms)'] },
  ],
};
const L = (arr) => (arr ? arr[getLang() === 'id' ? 1 : 0] : '');
const fmtAdv = (s, v) => (s.ms ? Math.round(Number(v) * 1000) : s.dec ? Number(v).toFixed(s.dec) : Math.round(Number(v)));
function findAdv(k) { for (const g of Object.values(ADV)) for (const s of g) if (s.k === k) return s; return null; }
function buildAdvanced() {
  for (const [group, list] of Object.entries(ADV)) {
    const host = $('#params-' + group);
    if (!host) continue;
    host.innerHTML = list.map((s) => s.type === 'switch'
      ? `<div class="toggle"><div class="t-txt"><b>${esc(L(s.l))}</b><small>${esc(L(s.d))}</small></div><button class="sw" role="switch" aria-checked="false" data-adv="${s.k}" aria-label="${esc(L(s.l))}"></button></div>`
      : `<div class="field"><label class="f-lbl" for="adv-${s.k}"><span>${esc(L(s.l))}</span><output data-o="${s.k}">—</output></label><input type="range" id="adv-${s.k}" data-adv="${s.k}" min="${s.min}" max="${s.max}" step="${s.step}">${s.d ? `<span class="f-help">${esc(L(s.d))}</span>` : ''}</div>`).join('');
  }
  $$('input[data-adv]').forEach((inp) => {
    const s = findAdv(inp.dataset.adv);
    let timer = null;
    inp.addEventListener('input', () => {
      $(`[data-o="${s.k}"]`).textContent = fmtAdv(s, inp.value);
      clearTimeout(timer);
      timer = setTimeout(async () => { const r = await call('set_cfg', s.k, Number(inp.value)); if (!r.ok) result(r); }, 200);
    });
  });
  $$('button[data-adv]').forEach((b) => b.addEventListener('click', async () => {
    const next = b.getAttribute('aria-checked') !== 'true';
    b.setAttribute('aria-checked', String(next));
    const r = await call('set_cfg', b.dataset.adv, next ? 1 : 0);
    if (!r.ok) { b.setAttribute('aria-checked', String(!next)); result(r); }
  }));
  $$('#mode-seg button').forEach((b) => b.addEventListener('click', async () => {
    const m = { legacy: [0, 0], d1: [1, 0], pcen: [1, 1] }[b.dataset.mode];
    await call('set_cfg', 'k5_rotor_gain', m[0]);
    await call('set_cfg', 'k5_pcen', m[1]);
    syncMode({ k5_rotor_gain: m[0], k5_pcen: m[1] });
    toast(t('adv.mode_set'), 'ok');
  }));
}
function syncMode(cfg) {
  const mode = Number(cfg.k5_pcen) === 1 ? 'pcen' : (Number(cfg.k5_rotor_gain) === 1 ? 'd1' : 'legacy');
  $$('#mode-seg button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.mode === mode)));
}
function applyCfg(cfg) {
  for (const g of Object.values(ADV)) for (const s of g) {
    if (cfg[s.k] === undefined) continue;
    const el = $(`[data-adv="${s.k}"]`);
    if (!el) continue;
    if (s.type === 'switch') el.setAttribute('aria-checked', String(Number(cfg[s.k]) === 1));
    else { el.value = String(cfg[s.k]); $(`[data-o="${s.k}"]`).textContent = fmtAdv(s, cfg[s.k]); }
  }
  syncMode(cfg);
}

// ------------------------------------------------------------------ auto startup
function renderStartup(r) {
  const d = r.data;
  if (r.error) $('#as-alert').innerHTML = errorHtml(r.error);
  if (!d) { $('#as-kv').innerHTML = `<dt>${esc(t('common.loading'))}</dt><dd></dd>`; return; }
  const sw = $('#as-switch');
  sw.setAttribute('aria-checked', String(d.enabled));
  sw.disabled = !d.enabled && !d.verified;
  $('#as-delay').value = d.delay_s;
  $('#as-toggle-help').textContent = d.verified ? t('as.help_ok') : t('as.help_need');
  let alert = '';
  if (!d.verified && !d.enabled) alert = `<div class="alert info">${icon('info')}<div class="a-body"><b>${esc(t('as.need_t'))}</b><p>${esc(t('as.need'))}</p><div class="actions"><button class="btn sm" data-go="bridge">${esc(t('nav.bridge'))}</button></div></div></div>`;
  if (d.protection_fired) alert += `<div class="alert warn">${icon('alert')}<div class="a-body"><b>${esc(t('as.prot_t'))}</b><p>${esc(t('as.prot'))}</p></div></div>`;
  if (d.legacy_task) alert += `<div class="alert warn">${icon('alert')}<div class="a-body"><b>${esc(t('as.legacy_t'))}</b><p>${esc(t('as.legacy'))}</p></div></div>`;
  if (d.exists && !d.points_here) alert += `<div class="alert warn">${icon('alert')}<div class="a-body"><p>${esc(t('as.elsewhere'))}</p></div></div>`;
  $('#as-alert').innerHTML = alert;
  const row = (k, v) => `<dt>${esc(t('as.k.' + k))}</dt><dd>${v}</dd>`;
  $('#as-kv').innerHTML =
    row('status', d.enabled ? chip('ok', t('common.enabled')) : chip('off', t('common.disabled'))) +
    row('delay', esc(d.delay_s + ' s')) +
    row('task', esc(d.task_state) + (d.task_last_run ? ' · ' + esc(t('as.last_run', { at: d.task_last_run })) : '')) +
    row('last', esc(d.last_time ? d.last_time + ' — ' + d.last_result : t('as.never'))) +
    row('protection', esc(t('as.protection', { n: 3 })) + (d.failures ? ' · ' + esc(t('as.failures', { n: d.failures })) : '')) +
    row('validated', d.verified ? chip('ok', t('common.yes')) : chip('off', t('common.not_yet')));
}
async function loadStartup() {
  await call('autostart_status');
  every('as', 700, async () => {
    const r = await call('autostart_status');
    renderStartup(r);
    if (!r.busy) stop('as');
  });
}
async function toggleStartup() {
  const sw = $('#as-switch');
  const enable = sw.getAttribute('aria-checked') !== 'true';
  if (XH.ov && !XH.ov.admin) return needAdmin('startup');
  sw.disabled = true;
  let r;
  if (enable) {
    r = await call('autostart_enable', Number($('#as-delay').value) || 20, false);
    if (r.needs_secure) {
      const ok = await confirmDlg(t('as.secure_t'), `<p>${esc(r.message)}</p><p class="mono">${esc(r.folder)}</p><p>${esc(t('as.secure'))}</p>`, t('as.secure_ok'), 'warn', 'shield');
      if (!ok) { sw.disabled = false; return; }
      r = await call('autostart_enable', Number($('#as-delay').value) || 20, true);
    }
  } else r = await call('autostart_disable');
  result(r);
  sw.disabled = false;
  loadStartup();
}
PAGE_ENTER.startup = loadStartup;
PAGE_LEAVE.startup = () => stop('as');

// ------------------------------------------------------------------ tools: tabs
function tab(name) {
  $$('#tool-tabs button').forEach((b) => b.setAttribute('aria-selected', String(b.dataset.tab === name)));
  $$('.tab-panel').forEach((p) => p.classList.toggle('on', p.id === 'tp-' + name));
  XH.tab = name;
  stop('logs'); stop('mon'); stop('wave');
  if (name === 'logs') startLogs();
  if (name === 'monitor') startMonitor();
}
PAGE_ENTER.tools = () => tab(XH.tab || 'diag');
PAGE_LEAVE.tools = () => { stop('logs'); stop('mon'); stop('wave'); stop('diag'); };

// ---- diagnostics ----
function renderDiag(r) {
  $('#dg-run').disabled = !!r.busy;
  $('#dg-run span').textContent = r.busy ? t('dg.running') : t('dg.run');
  if (r.error) { $('#dg-summary').innerHTML = errorHtml(r.error); return; }
  const d = r.data;
  if (!d) return;
  const c = d.counts;
  $('#dg-summary').innerHTML = `<div class="alert ${c.error ? 'bad' : c.warning ? 'warn' : 'ok'}">${icon(c.error ? 'error' : c.warning ? 'alert' : 'check')}<div class="a-body"><b>${esc(t('dg.summary', { e: c.error, w: c.warning, o: c.ok }))}</b><p>${esc(t('dg.generated', { at: d.generated, s: d.duration_s }))}</p></div></div>`;
  const map = { ok: 'ok', error: 'bad', warning: 'warn', info: 'info' };
  $('#dg-groups').innerHTML = d.groups.map((g) => {
    const worst = g.items.some((i) => i.status === 'error') ? 'bad' : g.items.some((i) => i.status === 'warning') ? 'warn' : 'ok';
    return `<div class="card diag-group"><h4>${icon(STATUS_ICON[worst])}${esc(t('dg.g.' + g.name, null, g.name))}</h4>${g.items.map((i) => `<div class="diag-item"><span class="d-l">${esc(i.label)}</span><span class="d-v">${chip(map[i.status] || 'info', t('dgs.' + i.status))} ${esc(i.value)}</span></div>`).join('') || `<div class="muted small">—</div>`}</div>`;
  }).join('');
  $('#dg-raw-wrap').hidden = !d.raw;
  $('#dg-raw').textContent = d.raw || '';
}
async function runDiag() {
  await call('diagnostics_run');
  every('diag', 600, async () => {
    const r = await call('diagnostics_result');
    renderDiag(r);
    if (!r.busy) stop('diag');
  });
}

// ---- logs ----
let logEntries = [];
function logLevels() { return $$('#lg-levels button').filter((b) => b.getAttribute('aria-pressed') === 'true').map((b) => b.dataset.level); }
function renderLogs() {
  const lv = new Set(logLevels());
  const q = ($('#lg-search').value || '').toLowerCase();
  const view = $('#lg-view');
  const atBottom = view.scrollHeight - view.scrollTop - view.clientHeight < 40;
  const rows = logEntries.filter((e) => lv.has(e.level) && (!q || e.text.toLowerCase().includes(q) || (e.summary || '').toLowerCase().includes(q))).slice(-1500);
  XH.logShown = rows;
  view.innerHTML = rows.length ? rows.map((e, i) => `<div class="log-line ${e.level}"><span class="lv">${esc(t('lg.' + e.level))}</span><span class="lf" title="${esc(e.file)}">${esc(e.file)}</span><span class="lt">${esc(e.text)}${e.summary ? `<span class="ls">→ ${esc(e.summary)}</span>` : ''}</span><button class="lcopy" data-li="${i}" title="${esc(t('lg.copy_line'))}" aria-label="${esc(t('lg.copy_line'))}">${icon('copy')}</button></div>`).join('')
    : `<div class="empty">${esc(t('lg.empty'))}</div>`;
  if (atBottom) view.scrollTop = view.scrollHeight;
}
function logLineText(e) {
  return `[${String(e.level).toUpperCase()}] ${e.file} | ${e.text}` + (e.summary ? `\n    -> ${e.summary}` : '');
}
function shownLogText() {
  const rows = XH.logShown || [];
  const q = ($('#lg-search').value || '').trim();
  const head = `X-Haptic Bridge Toolkit ${(XH.info && XH.info.version) || ''} - logs copied ${new Date().toLocaleString()}\n` +
    `Levels: ${logLevels().join(', ')}${q ? ` | Search: "${q}"` : ''} | Lines: ${rows.length}\n` + '-'.repeat(60);
  return { rows, text: head + '\n' + rows.map(logLineText).join('\n') + '\n' };
}
async function pollLogs(reset) {
  const r = await call('logs_poll', !!reset);
  if (!r || !r.entries) return;
  logEntries = reset ? r.entries : logEntries.concat(r.entries);
  if (logEntries.length > 3000) logEntries = logEntries.slice(-3000);
  if (reset || r.entries.length) renderLogs();
}
function startLogs() {
  pollLogs(true);
  every('logs', 2000, async () => { if ($('#lg-live').checked) await pollLogs(false); });
}

// ---- live monitor (original panel chart) ----
const HIST = 240;
const hist = { t: [], l: [], r: [] };
let monCanvas, monCtx, lastSeq = -1;
function sizeMon() {
  monCanvas = $('#wave');
  const dpr = window.devicePixelRatio || 1;
  const w = monCanvas.clientWidth, h = monCanvas.clientHeight;
  if (!w || !h) return;
  monCanvas.width = Math.round(w * dpr); monCanvas.height = Math.round(h * dpr);
  monCtx = monCanvas.getContext('2d');
  monCtx.setTransform(dpr, 0, 0, dpr, 0, 0);
}
function drawMon() {
  if (!monCtx) sizeMon();
  if (!monCtx) return;
  const w = monCanvas.clientWidth, h = monCanvas.clientHeight;
  const cs = getComputedStyle(document.documentElement);
  monCtx.clearRect(0, 0, w, h);
  monCtx.strokeStyle = cs.getPropertyValue('--line');
  for (let i = 0; i <= 4; i++) { const y = Math.round(h - 6 - ((h - 12) * i) / 4) + 0.5; monCtx.beginPath(); monCtx.moveTo(0, y); monCtx.lineTo(w, y); monCtx.stroke(); }
  const peak = Math.max(0, ...hist.t, ...hist.l, ...hist.r);
  if (peak <= 0) {
    monCtx.fillStyle = cs.getPropertyValue('--dim');
    monCtx.font = '12px Segoe UI'; monCtx.textAlign = 'center';
    monCtx.fillText(t('mon.waiting'), w / 2, h / 2); monCtx.textAlign = 'left';
    return;
  }
  const curve = (a, col) => {
    if (a.length < 2) return;
    const step = w / (HIST - 1), x0 = w - (a.length - 1) * step;
    monCtx.beginPath(); monCtx.strokeStyle = col; monCtx.lineWidth = 1.6;
    a.forEach((v, i) => { const x = x0 + i * step, y = h - 6 - (v / 255) * (h - 12); i ? monCtx.lineTo(x, y) : monCtx.moveTo(x, y); });
    monCtx.stroke();
  };
  curve(hist.l, cs.getPropertyValue('--l-col')); curve(hist.r, cs.getPropertyValue('--r-col')); curve(hist.t, cs.getPropertyValue('--t-col'));
}
async function pollMon() {
  const s = await call('state');
  if (!s || s.seq === undefined) return;
  const [tv, lv, rv] = s.channels || [0, 0, 0];
  if (s.seq !== lastSeq) {
    lastSeq = s.seq;
    hist.t.push(tv); hist.l.push(lv); hist.r.push(rv);
    for (const k of ['t', 'l', 'r']) if (hist[k].length > HIST) hist[k].shift();
  }
  $('#v-t').textContent = tv; $('#v-l').textContent = lv; $('#v-r').textContent = rv;
  $('#v-w').textContent = (s.writes_per_s || 0).toFixed(1); $('#v-f').textContent = s.fails || 0; $('#v-ms').textContent = Number(s.avg_ms || 0).toFixed(2);
  const fill = $('#m-fill');
  fill.style.width = Math.min(100, ((s.writes_per_s || 0) / (s.budget_per_s || 12.5)) * 100) + '%';
  fill.classList.toggle('hi', (s.writes_per_s || 0) > (s.budget_per_s || 12.5) * 0.9);
  $('#k-w').textContent = (s.writes_per_s || 0).toFixed(1); $('#k-b').textContent = s.budget_per_s;
  $('#k-link').textContent = t('mon.hs.' + s.handshake);
  $('#trig-mode').outerHTML = `<span id="trig-mode">${chip(s.trig_mode === 'impact' ? 'warn' : 'off', t('mon.tm.' + s.trig_mode))}</span>`;
  $('#st-line').textContent = s.status_line || '—';
  const e = s.engine;
  $('#k-eng').textContent = e ? `${e.dev} · session ${e.sess} · HID ${e.hid ? 'on' : 'off'} · ${e.fps}/s · fail ${e.wf} · ${e.out}${e.err ? ' · ' + e.err : ''}` : t('mon.eng_na');
  const log = $('#mon-log');
  log.textContent = (s.log || []).join('\n');
  log.scrollTop = log.scrollHeight;
  drawMon();
}
async function pollWave() {
  const w = await call('engine_wave', 'audioIn,gripLeftOut,gripRightOut,gripOut');
  const cv = $('#wave-canvas'), ctx = cv.getContext('2d');
  const cs = getComputedStyle(document.documentElement);
  ctx.fillStyle = cs.getPropertyValue('--bg'); ctx.fillRect(0, 0, cv.width, cv.height);
  const lanes = [['audioIn', '#818CF8'], ['gripLeftOut', '#22D3EE'], ['gripRightOut', '#F59E0B'], ['gripOut', '#E2E8F0']];
  const chs = (w && w.channels) || {};
  const live = Object.keys(chs).length > 0;
  $('#wave-state').outerHTML = `<span id="wave-state">${chip(live ? 'ok' : 'off', live ? t('mon.live') : t('mon.off'))}</span>`;
  const lh = cv.height / lanes.length;
  lanes.forEach(([ch, col], i) => {
    const mid = lh * i + lh / 2, amp = lh * 0.42;
    ctx.fillStyle = cs.getPropertyValue('--dim'); ctx.font = '11px Segoe UI'; ctx.fillText(ch, 8, lh * i + 14);
    const v = chs[ch] && chs[ch].v;
    if (!v || v.length < 2) return;
    ctx.strokeStyle = col; ctx.lineWidth = 1.4; ctx.beginPath();
    v.forEach((x, j) => { const px = (j / (v.length - 1)) * cv.width, py = mid - Math.max(-1, Math.min(1, x)) * amp; j ? ctx.lineTo(px, py) : ctx.moveTo(px, py); });
    ctx.stroke();
  });
}
function startMonitor() {
  sizeMon();
  every('mon', 250, pollMon);
  every('wave', 500, pollWave);
}

// ------------------------------------------------------------------ settings
const NOTIF = ['controller_connected', 'controller_disconnected', 'bridge_started', 'bridge_stopped', 'bridge_error', 'restart_required'];
const BEHAV = ['close_to_tray', 'start_minimized', 'start_bridge_on_launch'];
function renderSettings(s) {
  XH.settings = s;
  $$('#st-theme button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === s.theme)));
  $$('#st-lang button').forEach((b) => b.setAttribute('aria-pressed', String(b.dataset.v === s.language)));
  const tg = (id, on, label, help) => `<div class="toggle"><div class="t-txt"><b>${esc(label)}</b>${help ? `<small>${esc(help)}</small>` : ''}</div><button class="sw" role="switch" aria-checked="${!!on}" data-set="${id}" aria-label="${esc(label)}"></button></div>`;
  $('#st-toggles').innerHTML = BEHAV.map((k) => tg(k, s[k], t('st.' + k), t('st.' + k + '_h'))).join('');
  $('#st-notif').innerHTML = NOTIF.map((k) => tg('n:' + k, s.notifications[k], t('st.n.' + k))).join('');
  const i = XH.info || {};
  $('#st-about').innerHTML = `<dt>${esc(t('st.version'))}</dt><dd>${esc(i.version)}</dd><dt>${esc(t('st.folder'))}</dt><dd class="mono">${esc(i.app_dir)}</dd><dt>${esc(t('st.edition'))}</dt><dd>${esc(i.installed ? t('st.installed') : t('st.portable'))}</dd>`;
}
document.addEventListener('click', async (e) => {
  const b = e.target.closest('[data-set]');
  if (!b) return;
  const on = b.getAttribute('aria-checked') !== 'true';
  b.setAttribute('aria-checked', String(on));
  const k = b.dataset.set;
  const r = await saveSetting(k.startsWith('n:') ? { notifications: { [k.slice(2)]: on } } : { [k]: on });
  if (!r.ok) { b.setAttribute('aria-checked', String(!on)); result(r); }
});
PAGE_ENTER.settings = async () => { renderSettings(await call('settings_get')); every('upd', 1000, pollUpdate); };
PAGE_LEAVE.settings = () => stop('upd');

// ------------------------------------------------------------------ updates
function renderUpdate(u) {
  const i = u.info || {};
  const s = XH.settings || {};
  const st = u.state;
  $('#up-toggle').innerHTML = `<div class="toggle"><div class="t-txt"><b>${esc(t('st.check_updates'))}</b><small>${esc(t('st.check_updates_h'))}</small></div><button class="sw" role="switch" aria-checked="${s.check_updates !== false}" data-set="check_updates" aria-label="${esc(t('st.check_updates'))}"></button></div>`;
  let ck = 'off', ct = t('up.not_checked');
  if (st === 'checking') { ck = 'accent'; ct = t('up.checking'); }
  else if (st === 'downloading') { ck = 'accent'; ct = t('up.downloading', { p: u.progress }); }
  else if (st === 'ready') { ck = 'accent'; ct = t('up.ready'); }
  else if (st === 'installing') { ck = 'accent'; ct = t('up.installing'); }
  else if (st === 'failed') { ck = 'bad'; ct = t('up.failed'); }
  else if (i.error) { ck = 'warn'; ct = t('up.check_failed'); }
  else if (i.available) { ck = 'ok'; ct = t('up.available', { v: i.latest }); }
  else if (i.latest && i.newer_local) { ck = 'ok'; ct = t('up.newer'); }
  else if (i.latest) { ck = 'ok'; ct = t('up.latest'); }
  $('#up-chip').outerHTML = `<span id="up-chip">${chip(ck, ct)}</span>`;
  $('#up-kv').innerHTML = `<dt>${esc(t('up.current'))}</dt><dd>${esc((XH.info || {}).version || '')}</dd><dt>${esc(t('up.latest_v'))}</dt><dd>${esc(i.latest || '—')}${i.checked_at ? ` <small class="muted">(${esc(t('up.checked_at', { at: i.checked_at }))})</small>` : ''}</dd>`;
  const busy = ['checking', 'downloading', 'installing'].includes(st);
  $('#up-bar').hidden = st !== 'downloading';
  $('#up-bar i').style.width = (u.progress || 0) + '%';
  $('#up-check').disabled = busy;
  $('#up-install').hidden = !(i.available && i.installed);
  $('#up-install').disabled = busy;
  let msg = '';
  if (st === 'failed' && u.error) msg = `<div class="alert bad" style="margin-top:10px">${icon('error')}<div class="a-body"><b>${esc(t('up.failed'))}</b><p class="mono">${esc(u.error)}</p></div></div>`;
  else if (i.error && st !== 'checking') msg = `<p class="note">${esc(t('up.check_failed_h'))} <span class="mono">${esc(i.error)}</span></p>`;
  else if (i.available && !i.installed) msg = `<p class="note">${esc(t('up.portable'))}</p>`;
  $('#up-msg').innerHTML = msg;
}
async function pollUpdate() { renderUpdate(await call('update_status')); }
async function updateInstall() {
  const ok = await dialog({ title: t('up.confirm_t'), body: `<p>${esc(t('up.confirm_b'))}</p>`, iconName: 'download',
    actions: [{ label: t('common.cancel'), value: false }, { label: t('up.install'), value: true, kind: 'primary' }] });
  if (!ok) return;
  const r = await call('update_download');
  if (!r.ok) return result(r);
  for (;;) {
    await new Promise((res) => setTimeout(res, 700));
    const u = await call('update_status');
    renderUpdate(u);
    if (u.state === 'ready') break;
    if (u.state !== 'downloading') return;
  }
  const r2 = await call('update_install');
  if (r2.ok) toast(t('up.installing'), 'info', 10000); else result(r2);
}
document.addEventListener('click', (e) => {
  if (e.target.closest('#up-check')) call('update_check').then(pollUpdate);
  else if (e.target.closest('#up-install')) updateInstall();
  else if (e.target.closest('#up-page')) call('update_open_page');
});

// ------------------------------------------------------------------ uninstall
let unComps = [];
function renderUninstallList(r) {
  if (r.error) { $('#un-list').innerHTML = errorHtml(r.error); return; }
  if (!r.data) { $('#un-list').innerHTML = `<div class="empty">${esc(t('common.loading'))}</div>`; return; }
  unComps = r.data;
  $('#un-list').innerHTML = unComps.map((c) => `<label class="check ${c.present ? '' : 'disabled'}"><input type="checkbox" data-comp="${c.id}" ${c.default && c.present ? 'checked' : ''} ${c.present ? '' : 'disabled'}>
    <div><b>${esc(t('un.c.' + c.id, null, c.name))} ${c.shared ? chip('warn', t('un.shared')) : ''} ${c.present ? '' : chip('off', t('un.not_present'))}</b><small>${esc(c.detail)}</small>
    ${c.warning ? `<div class="warn-txt">${icon('alert')}<span>${esc(c.warning)}</span></div>` : ''}</div></label>`).join('');
}
function renderUninstallJob(s) {
  const st = s.state || 'idle';
  $('#un-state').outerHTML = `<span id="un-state">${chip({ running: 'accent', done: 'ok', failed: 'bad', cancelled: 'warn' }[st] || 'off', t('job.' + st))}</span>`;
  $('#un-pct').textContent = (s.overall || 0) + '%';
  $('#un-bar i').style.width = (s.overall || 0) + '%';
  $('#un-bar').setAttribute('aria-valuenow', s.overall || 0);
  $('#un-steps').innerHTML = (s.steps || []).map((x, i) => `<li class="${x.status}"><span class="num">${x.status === 'done' ? '✓' : x.status === 'failed' ? '!' : i + 1}</span><div><div class="s-lbl">${esc(x.label)}</div><div class="s-st">${esc(t('step.' + x.status))}${x.detail ? ' — ' + esc(x.detail) : ''}</div></div></li>`).join('');
  $('#un-log').textContent = (s.log || []).join('\n');
  $('#un-start').disabled = st === 'running';
  let alert = '';
  if (st === 'failed' && s.error) alert = errorHtml(s.error);
  if (st === 'done') {
    const res = s.result || {};
    alert = `<div class="alert ok">${icon('check')}<div class="a-body"><b>${esc(t('un.done'))}</b><p>${esc(res.backup ? t('un.backup', { p: res.backup }) : '')} ${s.reboot_required ? esc(t('inst.reboot')) : ''}</p>
      <div class="actions">${res.app_uninstaller ? `<button class="btn sm danger" id="un-finish">${esc(t('un.finish'))}</button>` : ''}${s.reboot_required ? `<button class="btn sm warn" data-err-action="reboot">${esc(t('reboot.now'))}</button>` : ''}</div>
      ${res.portable_folder ? `<p class="note">${esc(t('un.portable', { p: res.portable_folder }))}</p>` : ''}</div></div>`;
  }
  $('#un-alert').innerHTML = alert;
  const fin = $('#un-finish');
  if (fin) fin.onclick = () => call('uninstall_finish');
}
async function loadUninstall() {
  every('uncomp', 700, async () => { const r = await call('uninstall_components'); renderUninstallList(r); if (!r.busy) stop('uncomp'); });
  const s = await call('uninstall_status');
  renderUninstallJob(s || {});
  if (s && s.state === 'running') every('unjob', 500, async () => { const x = await call('uninstall_status'); renderUninstallJob(x); if (x.state !== 'running') stop('unjob'); });
}
async function startUninstall() {
  const ids = $$('[data-comp]').filter((c) => c.checked).map((c) => c.dataset.comp);
  if (!ids.length) return toast(t('un.none'), 'warn');
  if (XH.ov && !XH.ov.admin) return needAdmin('uninstall');
  const names = ids.map((id) => { const c = unComps.find((x) => x.id === id) || {}; return `<li>${esc(t('un.c.' + id, null, c.name))}${c.shared ? ' — <b>' + esc(t('un.shared_warn')) + '</b>' : ''}</li>`; }).join('');
  const ok = await confirmDlg(t('un.confirm_t'), `<p>${esc(t('un.confirm'))}</p><ul>${names}</ul><p>${esc(t('un.confirm_backup'))}</p>`, t('un.start'), 'danger', 'trash');
  if (!ok) return;
  const r = await call('uninstall_start', ids);
  if (!result(r)) return;
  every('unjob', 500, async () => { const x = await call('uninstall_status'); renderUninstallJob(x); if (x.state !== 'running') stop('unjob'); });
}
PAGE_ENTER.uninstall = loadUninstall;
PAGE_LEAVE.uninstall = () => { stop('uncomp'); stop('unjob'); };

// ------------------------------------------------------------------ bindings
function bindAll() {
  bindNav();
  $('#ov-primary').addEventListener('click', primaryAction);
  $('#ov-mute').addEventListener('click', async () => { const m = !!$('#ov-mute').dataset.muted; result(await call('set_mute', !m)); pollOverview(); });
  $('#req-rescan').addEventListener('click', () => loadRequirements(true));
  $('#req-fixall').addEventListener('click', () => startInstall(null));
  document.addEventListener('click', (e) => { const f = e.target.closest('[data-fix]'); if (f) startInstall(null); });
  $('#inst-start').addEventListener('click', () => startInstall(null));
  $('#inst-cancel').addEventListener('click', async () => {
    if (!(await confirmDlg(t('inst.cancel_t'), `<p>${esc(t('inst.cancel_q'))}</p>`, t('inst.cancel_ok'), 'danger'))) return;
    const r = await call('install_cancel');
    toast(r.message, r.ok ? 'info' : 'warn');
  });
  $('#br-start').addEventListener('click', startBridge);
  $('#br-stop').addEventListener('click', stopBridge);
  $('#br-restart').addEventListener('click', async () => { const r = await call('bridge_restart'); toast(r.message, r.ok ? 'info' : 'warn'); });
  $('#br-works').addEventListener('click', async () => result(await call('confirm_working', true)));
  $('#br-notworks').addEventListener('click', async () => {
    await call('confirm_working', false);
    const v = await dialog({ title: t('br.help_t'), iconName: 'info', body: `<ul><li>${esc(t('br.help_1'))}</li><li>${esc(t('br.help_2'))}</li><li>${esc(t('br.help_3'))}</li><li>${esc(t('br.help_4'))}</li></ul>`,
      actions: [{ label: t('common.close'), value: false }, { label: t('dg.run'), kind: 'primary', value: true }] });
    if (v) { go('tools'); tab('diag'); runDiag(); }
  });
  $('#ct-rescan').addEventListener('click', scanControllers);
  $$('#hp-presets button').forEach((b) => b.addEventListener('click', async () => {
    if (b.dataset.preset === 'custom') { $$('#hp-presets button').forEach((x) => x.setAttribute('aria-pressed', String(x === b))); return; }
    const r = await call('haptics_preset', b.dataset.preset);
    if (result(r)) renderHaptics(Object.assign(hpView || {}, r.view));
  }));
  $('#hp-apply').addEventListener('click', async () => {
    const vals = {};
    $$('#hp-basic input').forEach((i) => { if (!i.disabled) vals[i.dataset.k] = Number(i.value); });
    const r = await call('haptics_apply', vals);
    if (result(r)) renderHaptics(Object.assign(hpView || {}, r.view));
  });
  $('#hp-reset').addEventListener('click', async () => {
    if (!(await confirmDlg(t('hp.reset_t'), `<p>${esc(t('hp.reset_q'))}</p>`, t('hp.reset')))) return;
    const r = await call('haptics_reset');
    if (result(r)) loadHaptics();
  });
  $('#hp-import').addEventListener('click', async () => { const r = await call('haptics_import'); if (r.message !== 'Cancelled' && result(r)) loadHaptics(); });
  $('#hp-export').addEventListener('click', async () => { const r = await call('haptics_export'); if (r.message !== 'Cancelled') result(r); });
  $('#hp-enabled').addEventListener('click', async () => {
    const on = $('#hp-enabled').getAttribute('aria-checked') !== 'true';
    $('#hp-enabled').setAttribute('aria-checked', String(on));
    result(await call('set_mute', !on));
  });
  $('#hp-slot').addEventListener('change', async () => {
    const v = Number($('#hp-slot').value);
    if (v < 0) return;
    if (result(await call('controller_select', v))) loadHaptics();
  });
  $$('#hp-backend button').forEach((b) => b.addEventListener('click', async () => {
    if (result(await call('set_backend', b.dataset.backend))) loadHaptics();
  }));
  $('#as-switch').addEventListener('click', toggleStartup);
  $('#as-refresh').addEventListener('click', loadStartup);
  $$('#tool-tabs button').forEach((b) => b.addEventListener('click', () => tab(b.dataset.tab)));
  $('#tool-tabs').addEventListener('keydown', (e) => {
    if (!['ArrowLeft', 'ArrowRight'].includes(e.key)) return;
    const tabs = $$('#tool-tabs button'); const i = tabs.indexOf(document.activeElement);
    const n = tabs[(i + (e.key === 'ArrowRight' ? 1 : -1) + tabs.length) % tabs.length]; n.focus(); tab(n.dataset.tab);
  });
  $('#dg-run').addEventListener('click', runDiag);
  $('#dg-copy').addEventListener('click', async () => result(await call('diagnostics_copy')));
  $('#dg-export').addEventListener('click', async () => { const r = await call('diagnostics_export'); if (r.message !== 'Cancelled') result(r); });
  $('#dg-folder').addEventListener('click', () => call('open_log_folder'));
  $('#dg-ghosts').addEventListener('click', async () => {
    const b = $('#dg-ghosts'); b.disabled = true;
    const r = await call('cleanup_ghost_devices');
    b.disabled = false;
    if (r && r.needs_admin) return needAdmin('tools');
    result(r);
  });
  $$('#lg-levels button').forEach((b) => b.addEventListener('click', () => { b.setAttribute('aria-pressed', String(b.getAttribute('aria-pressed') !== 'true')); renderLogs(); }));
  $('#lg-search').addEventListener('input', renderLogs);
  $('#ss-open').addEventListener('click', () => call('open_url', 'https://space_station.flydigi.com/'));
  $('#ct-mirror').addEventListener('click', async () => {
    const b = $('#ct-mirror');
    const on = b.getAttribute('aria-checked') !== 'true';
    b.disabled = true;
    const r = await call('mirror_set', on);
    b.disabled = false;
    if (result(r)) b.setAttribute('aria-checked', String(on));
  });
  $('#lg-copy').addEventListener('click', () => { const r = shownLogText(); if (!r.rows.length) return toast(t('lg.empty'), 'warn'); copyText(r.text, t('lg.copied_n', { n: r.rows.length })); });
  $('#lg-save').addEventListener('click', async () => {
    const r = shownLogText(); if (!r.rows.length) return toast(t('lg.empty'), 'warn');
    const stamp = new Date().toISOString().replace(/[-:]/g, '').replace('T', '-').slice(0, 15);
    const res = await call('save_text', r.text, `x-haptic-logs-${stamp}.txt`);
    if (res.message !== 'Cancelled') result(res);
  });
  $('#lg-view').addEventListener('click', (e) => {
    const b = e.target.closest('.lcopy'); if (!b) return;
    const row = (XH.logShown || [])[+b.dataset.li]; if (row) copyText(logLineText(row));
  });
  $('#lg-clear').addEventListener('click', async () => {
    if (!(await confirmDlg(t('lg.clear_t'), `<p>${esc(t('lg.clear_q'))}</p>`, t('lg.clear'), 'danger', 'trash'))) return;
    if (result(await call('logs_clear'))) pollLogs(true);
  });
  $$('[data-act]').forEach((b) => b.addEventListener('click', async () => { b.disabled = true; result(await call('action', b.dataset.act)); b.disabled = false; }));
  $$('#st-theme button').forEach((b) => b.addEventListener('click', async () => { applyTheme(b.dataset.v); await saveSetting({ theme: b.dataset.v }); renderSettings(XH.settings); }));
  $$('#st-lang button').forEach((b) => b.addEventListener('click', async () => {
    await saveSetting({ language: b.dataset.v }); applyLang(b.dataset.v); XH.advBuilt = false; renderSettings(XH.settings);
    if ($('#gp-wrap')) $('#gp-wrap').innerHTML = '';
    go(XH.page);
  }));
  $('#un-refresh').addEventListener('click', loadUninstall);
  $('#un-start').addEventListener('click', startUninstall);
  $('#btn-theme').addEventListener('click', async () => {
    const next = document.documentElement.dataset.theme === 'dark' ? 'light' : 'dark';
    applyTheme(next); await saveSetting({ theme: next });
  });
  // Minimize / close use the native Windows title bar: X hides to the tray (Settings > Window and tray).
  window.addEventListener('resize', () => { if (XH.tab === 'monitor') sizeMon(); });
  document.addEventListener('visibilitychange', () => { if (!document.hidden) { pollOverview(); if (PAGE_ENTER[XH.page] && XH.page !== 'overview') PAGE_ENTER[XH.page](); } });
  document.addEventListener('contextmenu', (e) => { if (!e.target.closest('input,pre,.log-view,.log-box')) e.preventDefault(); });
}
XH.onShown = () => { pollOverview(); };

// ------------------------------------------------------------------ boot
async function boot() {
  const info = await call('app_info');
  XH.info = info;
  XH.settings = info.settings;
  applyTheme(info.settings.theme);
  applyLang(info.settings.language);
  $('#foot-version').textContent = info.version;
  bindAll();
  go(info.page || 'overview');
  every('ov', 1000, pollOverview);
  (info.issues || []).forEach((m) => toast(m, 'warn', 8000));
}
let booted = false;
const bootOnce = () => { if (!booted && api()) { booted = true; boot(); } };
window.addEventListener('pywebviewready', bootOnce);
if (api()) bootOnce();
