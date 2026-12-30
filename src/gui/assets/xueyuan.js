/* Micro Xueyuan 连接页：只负责站点设置、登录和跳到星空学园。
 * 离线资料库、课程、题库等界面全部由学园下发的离线专用代码提供，
 * 客户端里不再保留旧版资料库页面。 */
(function () {
  'use strict';

  const $ = (sel) => document.querySelector(sel);
  const api = () => (window.pywebview && window.pywebview.api) || null;
  const OFFICIAL_HOST = ['xueyuan', 'skyc8266', 'uk'].join('.');

  const S = {
    state: null,
    view: 'portal',
    ready: false,
    busy: false,
    error: '',
    setupStatus: '',
    setupStatusKind: '',
    setupDraftUrl: null,
    setupDraftSsl: null,
    loginStatus: '',
    loginStatusKind: '',
    timer: null,
    booted: false,
  };

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  function hostOf(url) {
    try { return new URL(url).host; } catch (err) { return url || ''; }
  }

  let toastTimer = null;
  function toast(message, kind) {
    const el = $('#xy-toast');
    if (!el) return;
    el.textContent = String(message || '');
    el.style.background = kind === 'error' ? 'rgba(180, 40, 50, .92)' : 'rgba(20, 22, 28, .92)';
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2800);
  }

  async function call(method) {
    const a = api();
    if (!a || typeof a[method] !== 'function') throw new Error('界面接口还没准备好');
    const args = Array.prototype.slice.call(arguments, 1);
    return await a[method].apply(a, args);
  }

  function withTimeout(promise, ms, message) {
    let timer = null;
    const timeout = new Promise((_, reject) => {
      timer = setTimeout(() => reject(new Error(message)), ms);
    });
    return Promise.race([promise, timeout]).finally(() => clearTimeout(timer));
  }

  function waitForApi() {
    return new Promise((resolve) => {
      const check = () => {
        const a = api();
        if (a && typeof a.get_offline_state === 'function') resolve();
        else setTimeout(check, 60);
      };
      check();
    });
  }

  // ---- 渲染 -----------------------------------------------------------------

  function renderStatus() {
    const state = S.state || {};
    const el = $('#xy-status');
    const label = $('#xy-site-label');
    if (label) label.textContent = state.site_url ? hostOf(state.site_url) : '星空学园';
    if (!el) return;
    el.className = 'pill';
    if (!state.configured) { el.textContent = '未配置'; return; }
    if (!state.logged_in) { el.textContent = '未登录'; return; }
    el.textContent = '已登录';
    el.classList.add('ok');
  }

  function viewSetup() {
    const state = S.state || {};
    const url = S.setupDraftUrl != null ? S.setupDraftUrl : (state.site_url || ('https://' + OFFICIAL_HOST));
    const ignoreSsl = S.setupDraftSsl != null ? S.setupDraftSsl : !!state.ignore_ssl;
    const status = S.setupStatus
      ? '<div class="status' + (S.setupStatusKind === 'error' ? ' error' : '') + '">' + esc(S.setupStatus) + '</div>'
      : '';
    return `
      <h2>连接星空学园</h2>
      <p class="small">填写你的星空学园站点地址。官方主站是 <code>${esc(OFFICIAL_HOST)}</code>。</p>
      <div class="field">
        <label for="xy-url">站点地址</label>
        <input class="input" id="xy-url" value="${esc(url)}" placeholder="https://${esc(OFFICIAL_HOST)}" autocomplete="off" spellcheck="false">
      </div>
      <div class="field">
        <label class="check"><input type="checkbox" id="xy-ignore-ssl"${ignoreSsl ? ' checked' : ''}> 忽略 SSL 证书问题（自签名站点才需要）</label>
      </div>
      <div class="row">
        <button type="button" class="btn" data-act="setup-save">保存并继续</button>
        <button type="button" class="btn secondary" data-act="setup-test">测试连接</button>
        <button type="button" class="btn secondary" data-act="setup-official">使用官方主站</button>
      </div>
      ${status}`;
  }

  function viewLogin() {
    const state = S.state || {};
    const status = S.loginStatus
      ? '<div class="status' + (S.loginStatusKind === 'error' ? ' error' : '') + '">' + esc(S.loginStatus) + '</div>'
      : '';
    return `
      <h2>登录 ${esc(hostOf(state.site_url))}</h2>
      <p class="small">SkyCMedia 不保存你的账号密码。在浏览器里验证身份后，网页会生成一次性登录码，也可以通过登录串把登录状态交给客户端。</p>
      <div class="row" style="margin-bottom:14px">
        <button type="button" class="btn" data-act="open-browser-login">在浏览器里打开登录页</button>
        <button type="button" class="btn secondary" data-act="open-setup">更改站点</button>
      </div>
      <div class="field">
        <label for="xy-secret-input">或者粘贴登录串（以 xysky1. 开头的一串）</label>
        <input class="input mono" id="xy-secret-input" placeholder="xysky1.… 或 skycmedia://…" autocomplete="off" spellcheck="false">
      </div>
      <div class="row">
        <button type="button" class="btn" data-act="paste-login">用登录串登录</button>
      </div>
      <p class="small" style="margin-top:14px">登录成功后会自动打开星空学园；浏览器里点「打开 SkyCMedia」时也会通过 <code>skycmedia://</code> 把登录状态送过来。</p>
      ${status}`;
  }

  function viewPortal() {
    const state = S.state || {};
    if (S.error) {
      return `
        <h2>打不开星空学园</h2>
        <p class="small" style="color:var(--danger)">${esc(S.error)}</p>
        <div class="row">
          <button type="button" class="btn" data-act="open-portal">重试</button>
          <button type="button" class="btn secondary" data-act="open-setup">站点设置</button>
        </div>`;
    }
    return `
      <div class="spinner" aria-hidden="true"></div>
      <h2>正在打开星空学园…</h2>
      <p class="small">正在获取登录地址${state.bundle_installed ? '；断网时会改用本地离线专用代码' : ''}。</p>`;
  }

  function render() {
    if (!S.ready) return;
    renderStatus();
    const content = $('#xy-content');
    if (!content) return;
    if (S.view === 'setup') content.innerHTML = viewSetup();
    else if (S.view === 'login') content.innerHTML = viewLogin();
    else content.innerHTML = viewPortal();
    if (S.view === 'login') startPolling();
    else stopPolling();
  }

  // ---- 状态 -----------------------------------------------------------------

  async function loadState() {
    const payload = await call('get_offline_state');
    if (payload && payload.success !== false) S.state = payload;
    return S.state;
  }

  function applyState(payload) {
    if (!payload || payload.success === false) return;
    S.state = Object.assign({}, S.state || {}, payload);
  }

  // ---- 打开学园 -------------------------------------------------------------

  async function openPortal() {
    if (S.busy) return;
    const state = S.state || {};
    if (!state.configured) { S.view = 'setup'; render(); return; }
    if (!state.logged_in) { S.view = 'login'; render(); return; }
    S.view = 'portal';
    S.busy = true;
    S.error = '';
    render();
    try {
      const payload = await withTimeout(call('navigate_portal'), 45000, '打开星空学园超时，请检查网络后重试');
      if (payload && payload.success && payload.url) {
        // 桥接会直接用窗口加载地址；没有桥接窗口时才由页面自己跳
        if (!payload.navigating) window.location.replace(payload.url);
        return;
      }
      S.busy = false;
      if (payload && payload.need_login) {
        S.state = Object.assign({}, S.state || {}, { logged_in: false });
        S.view = 'login';
        render();
        return;
      }
      if (payload && payload.need_setup) {
        S.view = 'setup';
        render();
        return;
      }
      S.error = (payload && payload.error) || '无法打开星空学园';
    } catch (err) {
      S.busy = false;
      S.error = err && err.message ? err.message : String(err);
    }
    render();
  }

  async function refreshState() {
    try {
      await loadState();
    } catch (err) { /* keep the current view */ }
    const state = S.state || {};
    if (!state.logged_in) {
      S.busy = false;
      S.view = state.configured ? 'login' : 'setup';
    }
    render();
  }

  // ---- 设置 -----------------------------------------------------------------

  async function setupSave() {
    const url = ($('#xy-url') || {}).value || '';
    const ignoreSsl = !!($('#xy-ignore-ssl') || {}).checked;
    if (!url.trim()) { S.setupStatus = '先填写站点地址'; S.setupStatusKind = 'error'; render(); return; }
    S.setupDraftUrl = url; S.setupDraftSsl = ignoreSsl;
    S.setupStatus = '正在保存…'; S.setupStatusKind = ''; render();
    try {
      const payload = await call('set_site', url.trim(), ignoreSsl);
      if (payload && payload.success === false) {
        S.setupStatus = payload.error || '保存失败'; S.setupStatusKind = 'error'; render(); return;
      }
      applyState(payload);
      S.setupDraftUrl = null; S.setupDraftSsl = null;
      S.setupStatus = '站点已保存'; S.setupStatusKind = '';
      toast('站点已保存', 'ok');
      if (S.state && S.state.logged_in) { S.busy = false; openPortal(); return; }
      S.view = 'login';
      S.loginStatus = ''; S.loginStatusKind = '';
      render();
    } catch (err) {
      S.setupStatus = err && err.message ? err.message : String(err);
      S.setupStatusKind = 'error'; render();
    }
  }

  async function setupTest() {
    const url = ($('#xy-url') || {}).value || '';
    const ignoreSsl = !!($('#xy-ignore-ssl') || {}).checked;
    S.setupDraftUrl = url; S.setupDraftSsl = ignoreSsl;
    S.setupStatus = '正在测试…'; S.setupStatusKind = ''; render();
    try {
      const res = await call('test_site', url.trim(), ignoreSsl);
      if (res && res.success) { S.setupStatus = res.message || '连接成功'; S.setupStatusKind = ''; }
      else { S.setupStatus = (res && res.error) || '连接失败'; S.setupStatusKind = 'error'; }
    } catch (err) {
      S.setupStatus = err && err.message ? err.message : String(err);
      S.setupStatusKind = 'error';
    }
    render();
  }

  async function setupOfficial() {
    const state = S.state || {};
    const url = state.official_url || ('https://' + OFFICIAL_HOST);
    S.setupDraftUrl = url;
    const input = $('#xy-url');
    if (input) input.value = url;
    const ignoreSsl = !!($('#xy-ignore-ssl') || {}).checked;
    try {
      const payload = await call('set_site', url, ignoreSsl);
      if (payload && payload.success === false) {
        S.setupStatus = payload.error || '保存失败'; S.setupStatusKind = 'error'; render(); return;
      }
      applyState(payload);
      toast('已设为官方主站', 'ok');
      if (S.state && S.state.logged_in) { S.busy = false; openPortal(); return; }
      S.view = 'login';
      render();
    } catch (err) {
      S.setupStatus = err && err.message ? err.message : String(err);
      S.setupStatusKind = 'error'; render();
    }
  }

  // ---- 登录 -----------------------------------------------------------------

  async function openBrowserLogin() {
    const state = S.state || {};
    if (!state.site_url) { S.view = 'setup'; render(); return; }
    const url = state.site_url.replace(/\/$/, '') + '/account/skycmedia';
    try {
      const ok = await call('open_external_url', url);
      if (!ok) { S.loginStatus = '没有打开浏览器，请手动访问：' + url; S.loginStatusKind = 'error'; render(); }
    } catch (err) {
      S.loginStatus = err && err.message ? err.message : String(err);
      S.loginStatusKind = 'error'; render();
    }
  }

  async function pasteLogin() {
    const input = $('#xy-secret-input');
    const text = (input && input.value) || '';
    if (!text.trim()) { S.loginStatus = '先粘贴登录串'; S.loginStatusKind = 'error'; render(); return; }
    S.loginStatus = '正在登录…'; S.loginStatusKind = ''; render();
    try {
      const payload = await call('login_with_secret', text.trim());
      if (payload && payload.success === false) {
        S.loginStatus = payload.error || '登录失败'; S.loginStatusKind = 'error'; render(); return;
      }
      applyState(payload);
      stopPolling();
      toast('登录成功', 'ok');
      S.busy = false;
      openPortal();
    } catch (err) {
      S.loginStatus = err && err.message ? err.message : String(err);
      S.loginStatusKind = 'error'; render();
    }
  }

  function startPolling() {
    if (S.timer) return;
    S.timer = setInterval(async () => {
      if (S.view !== 'login') return;
      try {
        const state = await call('get_state');
        if (!state) return;
        applyState(state);
        if (state.logged_in) {
          stopPolling();
          toast('登录成功', 'ok');
          S.busy = false;
          openPortal();
        }
      } catch (err) { /* 等下一轮 */ }
    }, 3000);
  }

  function stopPolling() {
    if (S.timer) { clearInterval(S.timer); S.timer = null; }
  }

  // ---- 交互 -----------------------------------------------------------------

  const ACTIONS = {
    'setup-save': setupSave,
    'setup-test': setupTest,
    'setup-official': setupOfficial,
    'open-browser-login': openBrowserLogin,
    'paste-login': pasteLogin,
    'open-setup': () => {
      S.setupStatus = ''; S.setupStatusKind = '';
      S.view = 'setup';
      render();
    },
    'open-portal': () => { S.busy = false; openPortal(); },
  };

  document.addEventListener('click', (event) => {
    const target = event.target.closest('[data-act]');
    if (!target) return;
    const handler = ACTIONS[target.getAttribute('data-act')];
    if (!handler) return;
    event.preventDefault();
    try {
      const result = handler();
      if (result && typeof result.catch === 'function') {
        result.catch((err) => toast(err && err.message ? err.message : String(err), 'error'));
      }
    } catch (err) {
      toast(err && err.message ? err.message : String(err), 'error');
    }
  });

  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    const id = event.target && event.target.id;
    if (id === 'xy-url') { event.preventDefault(); setupSave(); }
    if (id === 'xy-secret-input') { event.preventDefault(); pasteLogin(); }
  });

  // ---- 启动 -----------------------------------------------------------------

  async function boot() {
    await waitForApi();
    try {
      await loadState();
    } catch (err) {
      S.error = err && err.message ? err.message : String(err);
    }
    S.ready = true;
    const state = S.state || {};
    if (!state.configured) { S.view = 'setup'; render(); return; }
    if (!state.logged_in) { S.view = 'login'; render(); return; }
    render();
    openPortal();
  }

  // 桥接脚本在深链接登录、专用代码更新、登录失效时调用这里
  window.XueYuan = {
    refresh: refreshState,
    openSite: function () { return openPortal(); },
    portal: function () { return openPortal(); },
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
