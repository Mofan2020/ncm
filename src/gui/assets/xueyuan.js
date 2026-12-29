/* Micro Xueyuan hub —— 站点连接、登录、离线资料库与同步。 */
(function () {
  'use strict';

  const $ = (sel, root) => (root || document).querySelector(sel);
  const api = () => (window.pywebview && window.pywebview.api) || null;

  const OFFICIAL_HOST = ['xueyuan', 'skyc8266', 'uk'].join('.');

  const S = {
    state: null,
    offline: null,
    view: 'overview',
    modal: null,
    reader: null,      // {slug, course, chapters, lessonId}
    quiz: null,        // {bank, questions, result, startedAt}
    game: null,        // {kind, ...}
    noteDraft: null,   // {key, value}
    todoFilter: 'all',
    settingsDraft: null,
    loginTimer: null,
    busy: {},
    ready: false,
    siteLoaded: false,
    siteUrl: '',
    portalPending: false,
    portalError: '',
  };

  // ---- 小工具 -------------------------------------------------------------

  function esc(value) {
    return String(value == null ? '' : value)
      .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
      .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
  }

  let toastTimer = null;
  function toast(message, kind) {
    const el = $('#xy-toast');
    if (!el) return;
    el.textContent = String(message || '');
    el.style.background = kind === 'error' ? 'rgba(180, 40, 50, .92)' : 'rgba(20, 22, 28, .9)';
    el.classList.add('show');
    clearTimeout(toastTimer);
    toastTimer = setTimeout(() => el.classList.remove('show'), 2600);
  }

  async function call(method) {
    const a = api();
    if (!a || typeof a[method] !== 'function') throw new Error('界面接口还没准备好');
    const args = Array.prototype.slice.call(arguments, 1);
    return await a[method].apply(a, args);
  }

  function splitLines(text) {
    return String(text || '').split(/\r?\n/);
  }

  function formatTime(value) {
    if (!value) return '—';
    const d = new Date(value);
    if (Number.isNaN(d.getTime())) return String(value);
    const pad = (n) => String(n).padStart(2, '0');
    return d.getFullYear() + '-' + pad(d.getMonth() + 1) + '-' + pad(d.getDate()) + ' ' + pad(d.getHours()) + ':' + pad(d.getMinutes());
  }

  function formatBytes(n) {
    const num = Number(n) || 0;
    if (num < 1024) return num + ' B';
    if (num < 1024 * 1024) return (num / 1024).toFixed(1) + ' KB';
    return (num / 1024 / 1024).toFixed(1) + ' MB';
  }

  function hostOf(url) {
    try { return new URL(url).host; } catch (e) { return url || ''; }
  }

  // ---- 数据 -----------------------------------------------------------------

  function applyPayload(payload) {
    if (!payload) return;
    if (payload.success === false) {
      if (payload.error) toast(payload.error, 'error');
      return;
    }
    S.state = payload;
    if (payload.offline) S.offline = payload.offline;
  }

  async function refresh() {
    try {
      const payload = await call('get_offline_state');
      applyPayload(payload);
      render();
    } catch (err) {
      toast(err && err.message ? err.message : String(err), 'error');
    }
  }

  async function refreshOverview() {
    if (S.busy.overview) return;
    S.busy.overview = true;
    try {
      const payload = await call('refresh_overview');
      applyPayload(payload);
      if (payload.success) toast('目录已更新', 'ok');
      render();
    } catch (err) {
      toast(err && err.message ? err.message : String(err), 'error');
    } finally {
      S.busy.overview = false;
    }
  }

  async function syncNow() {
    if (S.busy.sync) return;
    S.busy.sync = true;
    render();
    try {
      const payload = await call('sync_now');
      applyPayload(payload);
      if (payload.success) {
        const r = payload.result || {};
        if (r.failed) toast('同步完成，' + r.failed + ' 项没传上去', 'error');
        else toast(r.sent ? '同步完成，上传了 ' + r.ok + ' 项' : '没有待同步的操作', 'ok');
      }
      render();
    } catch (err) {
      toast(err && err.message ? err.message : String(err), 'error');
    } finally {
      S.busy.sync = false;
      render();
    }
  }

  // ---- 导航 -----------------------------------------------------------------

  function navItems() {
    const state = S.state || {};
    const logged = !!state.logged_in;
    const items = [];
    if (!state.configured) {
      items.push({ view: 'setup', label: '连接设置', icon: '◎' });
      return { groups: [{ title: '开始', items }], foot: [] };
    }
    if (!logged) {
      items.push({ view: 'login', label: '登录学院', icon: '→' });
      items.push({ view: 'setup', label: '站点设置', icon: '◎' });
      return { groups: [{ title: '开始', items }], foot: [] };
    }
    items.push({ view: 'overview', label: '概览', icon: '⌂' });
    const offline = S.offline || {};
    const dl = offline.downloaded || {};
    const pending = (S.state && S.state.pending) || 0;
    return {
      groups: [
        { title: '学院', items: [{ view: 'site', label: '进入学院', icon: '↗' }, { view: 'overview', label: '概览', icon: '⌂' }] },
        {
          title: '离线资料库',
          items: [
            { view: 'courses', label: '课程', icon: '▤', badge: (dl.courses || []).length },
            { view: 'banks', label: '题库', icon: '✓', badge: (dl.banks || []).length },
            { view: 'library', label: '资料', icon: '◫', badge: (dl.library || []).length },
            { view: 'plugins', label: '插件', icon: '✦', badge: (dl.plugins || []).length },
            { view: 'game', label: '游戏', icon: '◈' },
            { view: 'notes', label: '笔记', icon: '✎', badge: (offline.notes || []).length },
            { view: 'todos', label: '待办', icon: '☑', badge: ((offline.todos || {}).items || []).length },
            { view: 'checkin', label: '打卡', icon: '◉' },
          ],
        },
        { title: '同步', items: [{ view: 'sync', label: '同步队列', icon: '⇅', badge: pending || '' }] },
      ],
      foot: ['settings', 'logout'],
    };
  }

  function renderSidebar() {
    const nav = $('#xy-nav');
    const foot = $('#xy-foot');
    const state = S.state || {};
    const label = $('#xy-site-label');
    if (label) label.textContent = state.site_url ? hostOf(state.site_url) : '星空学园';
    const model = navItems();
    let html = '';
    for (const group of model.groups) {
      html += '<div class="group-title">' + esc(group.title) + '</div>';
      for (const item of group.items) {
        const active = item.view && item.view === S.view ? ' active' : '';
        const badge = item.badge ? '<span class="badge">' + esc(item.badge) + '</span>' : '';
        const data = item.view ? 'data-act="nav" data-view="' + esc(item.view) + '"' : 'data-act="' + esc(item.action) + '"';
        html += '<button type="button" class="' + active.trim() + '" ' + data + '><span>' + item.icon + '</span><span>' + esc(item.label) + '</span>' + badge + '</button>';
      }
    }
    nav.innerHTML = html;
    let footHtml = '';
    if (model.foot.includes('settings')) {
      footHtml += '<button type="button" data-act="open-settings">设置</button>';
    }
    if (model.foot.includes('logout')) {
      footHtml += '<button type="button" data-act="logout">退出登录</button>';
    }
    foot.innerHTML = footHtml;
  }

  const TITLES = {
    setup: '连接设置', login: '登录学院', site: '星空学园', portal: '打开星空学园', overview: '概览', courses: '课程', banks: '题库',
    library: '资料', plugins: '插件', game: '游戏', notes: '笔记', todos: '待办',
    checkin: '打卡', sync: '同步队列',
  };

  function renderTopbar() {
    const state = S.state || {};
    const title = $('#xy-title');
    title.textContent = TITLES[S.view] || 'Micro Xueyuan';
    const actions = $('#xy-top-actions');
    let html = '';
    if (state.logged_in) {
      html += '<button type="button" class="btn secondary small" data-act="refresh-overview"' + (S.busy.overview ? ' disabled' : '') + '>' + (S.busy.overview ? '刷新中…' : '刷新目录') + '</button>';
      html += '<button type="button" class="btn" data-act="open-site">进入学院</button>';
    }
    actions.innerHTML = html;
  }

  // ---- 视图：连接设置 -------------------------------------------------------

  function viewSetup() {
    const state = S.state || {};
    const url = state.site_url || '';
    return `
      <section class="card">
        <h3>连接星空学园</h3>
        <p>指定要连接的学园站点。地址带不带协议都可以，但要写完整域名。默认官方主站是
          <strong>${esc(OFFICIAL_HOST)}</strong>，点下面的按钮可以直接用它。</p>
        <div class="field">
          <label for="xy-url">站点地址</label>
          <input class="input" id="xy-url" value="${esc(url)}" placeholder="${esc(OFFICIAL_HOST)}" autocomplete="off" spellcheck="false">
        </div>
        <div class="field">
          <label class="check">
            <input type="checkbox" id="xy-ignore-ssl" ${state.ignore_ssl ? 'checked' : ''}>
            <span>忽略 SSL 证书问题（危险）<br><span class="tiny muted">只在连接使用自签名证书的测试站点时勾选；正常站点不要勾。</span></span>
          </label>
        </div>
        <div class="row">
          <button type="button" class="btn" data-act="setup-save">保存并继续</button>
          <button type="button" class="btn secondary" data-act="setup-test">测试连接</button>
          <button type="button" class="btn secondary" data-act="setup-official">使用官方主站</button>
        </div>
        <p class="tiny muted" style="margin-top:10px" id="xy-setup-result"></p>
      </section>`;
  }

  async function setupSave() {
    const url = ($('#xy-url') || {}).value || '';
    const ignoreSsl = !!($('#xy-ignore-ssl') || {}).checked;
    try {
      const payload = await call('set_site', url, ignoreSsl);
      if (payload.success === false) { toast(payload.error || '保存失败', 'error'); return; }
      applyPayload(payload);
      toast('站点已保存', 'ok');
      S.view = S.state.logged_in ? 'overview' : 'login';
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function setupTest() {
    const url = ($('#xy-url') || {}).value || '';
    const ignoreSsl = !!($('#xy-ignore-ssl') || {}).checked;
    const out = $('#xy-setup-result');
    if (out) out.textContent = '正在测试…';
    try {
      const res = await call('test_site', url, ignoreSsl);
      if (out) out.textContent = res.success ? res.message : (res.error || '连接失败');
      toast(res.success ? res.message : (res.error || '连接失败'), res.success ? 'ok' : 'error');
    } catch (err) { if (out) out.textContent = err.message || String(err); }
  }

  async function setupOfficial() {
    try {
      const state = S.state || {};
      const payload = await call('set_site', state.official_url || ('https://' + OFFICIAL_HOST), !!state.ignore_ssl);
      if (payload.success === false) { toast(payload.error || '保存失败', 'error'); return; }
      applyPayload(payload);
      toast('已设为官方主站', 'ok');
      S.view = 'login';
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- 视图：登录 -----------------------------------------------------------

  function viewLogin() {
    const state = S.state || {};
    return `
      <section class="card">
        <h3>登录 ${esc(hostOf(state.site_url))}</h3>
        <p>SkyCMedia 不保存你的账号密码。请在浏览器里验证身份，验证通过后网页会生成一个一次性登录码，
          再通过 <code>skycmedia://</code> 链接把登录状态交给客户端。登录状态一般保持 60 天，除非被踢下线或主动退出。</p>
        <div class="row" style="margin-bottom:14px">
          <button type="button" class="btn big" data-act="open-browser-login">在浏览器里打开登录页</button>
          <button type="button" class="btn secondary" data-act="paste-login">我已经拿到登录串</button>
        </div>
        <div class="field">
          <label for="xy-secret-input">或者粘贴登录串（以 xysky1. 开头的一串）</label>
          <div class="row">
            <input class="input grow" id="xy-secret-input" placeholder="xysky1.… 或 skycmedia://…" autocomplete="off" spellcheck="false" style="font-family:ui-monospace,Menlo,monospace;font-size:12px">
            <button type="button" class="btn" data-act="paste-login">登录</button>
          </div>
        </div>
        <p class="tiny muted">浏览器登录页会直接打开账号的「登录 SkyCMedia」页面；登录成功后点页面上的「打开 SkyCMedia」，
          浏览器会请求启动客户端。如果浏览器没有请求，也可以在页面上复制登录串粘贴到上面。</p>
        <div class="row" style="margin-top:14px">
          <button type="button" class="btn secondary small" data-act="open-setup">站点不是这个？更改站点</button>
        </div>
      </section>`;
  }

  async function openBrowserLogin() {
    const state = S.state || {};
    if (!state.site_url) { S.view = 'setup'; render(); return; }
    const url = state.site_url + '/account/skycmedia';
    try {
      const ok = await call('open_external_url', url);
      if (!ok) toast('没有打开浏览器，请手动访问：' + url, 'error');
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function pasteLogin() {
    const input = $('#xy-secret-input');
    const text = (input && input.value) || '';
    if (!text.trim()) { toast('先粘贴登录串', 'error'); return; }
    try {
      const payload = await call('login_with_secret', text.trim());
      if (payload.success === false) { toast(payload.error || '登录失败', 'error'); return; }
      applyPayload(payload);
      toast('登录成功', 'ok');
      await refresh();
      await openPortal();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  function startLoginPolling() {
    stopLoginPolling();
    S.loginTimer = setInterval(async () => {
      if (S.view !== 'login' || !S.ready) return;
      try {
        const state = await call('get_state');
        if (state && state.logged_in) {
          stopLoginPolling();
          applyPayload(state);
          await refresh();
          toast('登录成功', 'ok');
          await openPortal();
        }
      } catch (err) { /* 轮询失败就等下一轮 */ }
    }, 3000);
  }

  function stopLoginPolling() {
    if (S.loginTimer) { clearInterval(S.loginTimer); S.loginTimer = null; }
  }

  // ---- 视图：概览 -----------------------------------------------------------

  function viewOverview() {
    const state = S.state || {};
    const offline = S.offline || {};
    const dl = offline.downloaded || {};
    const user = state.user || {};
    const summary = state.summary || {};
    const name = user.nickname || user.username || '已登录';
    const initial = String(name).slice(0, 1).toUpperCase();
    const stats = [
      ['courses', '课程', (dl.courses || []).length],
      ['banks', '题库', (dl.banks || []).length],
      ['library', '资料', (dl.library || []).length],
      ['plugins', '插件', (dl.plugins || []).length],
      ['notes', '笔记', (offline.notes || []).length],
      ['todos', '待办', ((offline.todos || {}).items || []).length],
      ['sync', '待同步', state.pending || 0],
    ];
    return `
      <section class="card">
        <div class="row-between" style="align-items:flex-start">
          <div class="row">
            <div style="width:44px;height:44px;border-radius:50%;background:var(--accent);color:var(--accent-ink);display:flex;align-items:center;justify-content:center;font-weight:700;font-size:18px">${esc(initial)}</div>
            <div>
              <div style="font-weight:700;font-size:15px">${esc(name)}</div>
              <div class="tiny muted">${esc(hostOf(state.site_url))} · ${esc(user.username || '')}</div>
            </div>
          </div>
          <div class="row">
            <span class="pill ok">已登录</span>
            <span class="pill">${esc(state.token_expires_at ? '有效期至 ' + formatTime(state.token_expires_at) : '长期')}</span>
          </div>
        </div>
        <div class="row" style="margin-top:14px">
          <button type="button" class="btn big" data-act="open-site">进入学院</button>
          <button type="button" class="btn secondary" data-act="refresh-login">刷新登录状态</button>
        </div>
      </section>

      <section class="card">
        <div class="row-between">
          <h3>离线资料库</h3>
          <div class="row">
            <button type="button" class="btn secondary small" data-act="refresh-overview"${S.busy.overview ? ' disabled' : ''}>${S.busy.overview ? '刷新中…' : '刷新目录'}</button>
            <button type="button" class="btn small" data-act="sync-now"${S.busy.sync ? ' disabled' : ''}>${S.busy.sync ? '同步中…' : '立即同步'}</button>
          </div>
        </div>
        <div class="stats" style="margin-top:12px">
          ${stats.map(([view, label, num]) => `<div class="stat" data-act="nav" data-view="${view}"><div class="num">${esc(num)}</div><div class="label">${esc(label)}</div></div>`).join('')}
        </div>
        <p class="tiny muted" style="margin:12px 0 0">
          上次同步：${esc(offline.last_sync_at ? formatTime(offline.last_sync_at) : '还没有同步过')}
          ${offline.last_sync_error ? ' · <span style="color:var(--danger)">' + esc(offline.last_sync_error) + '</span>' : ''}
          · 上次刷新目录：${esc(offline.updated_at ? formatTime(offline.updated_at) : '从未')}
        </p>
      </section>`;
  }

  async function refreshLogin() {
    try {
      const payload = await call('refresh_login');
      if (payload.success === false) {
        toast(payload.error || '登录状态已失效', 'error');
        if (payload.need_login) { resetSiteFrame(); S.view = 'login'; }
      } else {
        applyPayload(payload);
        toast('登录状态有效', 'ok');
      }
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- Markdown 渲染（与星空学园站点同一套：markdown-it + KaTeX + Mermaid） ----

  let mdRenderer = null;
  let mermaidReady = null;

  function getMarkdownRenderer() {
    if (mdRenderer) return mdRenderer;
    if (!window.markdownit) return null;
    const md = window.markdownit({
      html: true,
      linkify: true,
      breaks: true,
      typographer: false,
    });
    // 代码块里标 mermaid：交给页面加载后统一跑 mermaid.run()
    const defaultFence = md.renderer.rules.fence && md.renderer.rules.fence.bind(md.renderer.rules);
    md.renderer.rules.fence = function (tokens, idx, options, env, self) {
      const token = tokens[idx];
      if (token.info.trim() === 'mermaid') {
        return '<pre class="mermaid">' + md.utils.escapeHtml(token.content) + '</pre>';
      }
      return defaultFence ? defaultFence(tokens, idx, options, env, self) : self.renderToken(tokens, idx, options);
    };
    mdRenderer = md;
    return md;
  }

  function renderMarkdown(md) {
    const source0 = String(md == null ? '' : md);
    const engine = getMarkdownRenderer();
    if (!engine) return '<pre>' + esc(source0) + '</pre>';
    // 块级公式先摘出来，否则 breaks:true 会把公式里的换行变成 <br>，KaTeX 匹配不上。
    const mathBlocks = [];
    const source = source0.replace(/\$\$([\s\S]+?)\$\$/g, function (match, formula) {
      const id = 'MATHBLOCK' + mathBlocks.length + 'ENDTOKEN';
      mathBlocks.push({ id: id, formula: String(formula).trim() });
      return '\n\n<div class="math-block" data-math-id="' + id + '"></div>\n\n';
    });
    let html = engine.render(source);
    for (const block of mathBlocks) {
      const holder = '<div class="math-block" data-math-id="' + block.id + '">$$' + block.formula + '$$</div>';
      // 用函数返回替换文本：字符串替换会把 $$ 当成特殊记号，结果只剩单个 $
      html = html.replace(
        new RegExp('<div class="math-block" data-math-id="' + block.id + '"></div>'),
        function () { return holder; }
      );
    }
    return html;
  }

  function renderMarkdownInline(md) {
    const source = String(md == null ? '' : md);
    const engine = getMarkdownRenderer();
    if (!engine) return esc(source);
    return engine.renderInline(source);
  }

  function loadScriptOnce(src) {
    return new Promise(function (resolve, reject) {
      const existing = document.querySelector('script[src="' + src + '"]');
      if (existing) {
        if (existing.dataset && existing.dataset.loaded === '1') { resolve(); return; }
        existing.addEventListener('load', function () { resolve(); }, { once: true });
        existing.addEventListener('error', function () { reject(new Error('加载失败：' + src)); }, { once: true });
        return;
      }
      const script = document.createElement('script');
      script.src = src;
      script.async = false;
      script.addEventListener('load', function () {
        if (script.dataset) script.dataset.loaded = '1';
        resolve();
      }, { once: true });
      script.addEventListener('error', function () { reject(new Error('加载失败：' + src)); }, { once: true });
      document.head.appendChild(script);
    });
  }

  function ensureMermaid() {
    if (window.mermaid) return Promise.resolve();
    if (mermaidReady) return mermaidReady;
    mermaidReady = loadScriptOnce('vendor/mermaid.min.js').then(function () {
      if (window.mermaid) {
        const dark = !!(window.matchMedia && window.matchMedia('(prefers-color-scheme: dark)').matches);
        window.mermaid.initialize({
          startOnLoad: false,
          theme: dark ? 'dark' : 'default',
          securityLevel: 'loose',
          fontFamily: '-apple-system, "PingFang SC", sans-serif',
        });
      }
    });
    return mermaidReady;
  }

  function enhanceMarkdown(root) {
    if (!root) return;
    // 图片包一层链接，点击可放大
    root.querySelectorAll('.md img').forEach(function (img) {
      if (img.closest && img.closest('a')) return;
      const link = document.createElement('a');
      link.href = img.src;
      link.target = '_blank';
      link.rel = 'noopener noreferrer';
      if (img.parentNode) img.parentNode.insertBefore(link, img);
      link.appendChild(img);
    });
    // 外链新窗口打开
    root.querySelectorAll('.md a[href^="http"]').forEach(function (a) {
      a.target = '_blank';
      a.rel = 'noopener noreferrer';
    });
    // 表格加横向滚动
    root.querySelectorAll('.md table').forEach(function (table) {
      if (table.parentNode && table.parentNode.classList && table.parentNode.classList.contains('table-scroll')) return;
      const wrapper = document.createElement('div');
      wrapper.className = 'table-scroll';
      wrapper.style.overflowX = 'auto';
      if (table.parentNode) table.parentNode.insertBefore(wrapper, table);
      wrapper.appendChild(table);
    });
    // 公式：与站点相同的 KaTeX 配置
    if (window.renderMathInElement) {
      try {
        window.renderMathInElement(root, {
          delimiters: [
            { left: '$$', right: '$$', display: true },
            { left: '\[', right: '\]', display: true },
            { left: '$', right: '$', display: false },
            { left: '\(', right: '\)', display: false },
          ],
          throwOnError: false,
          ignoredTags: ['script', 'noscript', 'style', 'textarea', 'pre', 'code'],
          ignoredClasses: ['mermaid'],
        });
      } catch (err) {
        console.warn('KaTeX 渲染失败', err);
      }
    }
    const mermaidNodes = root.querySelectorAll('.mermaid:not([data-processed])');
    if (mermaidNodes.length) {
      ensureMermaid().then(function () {
        if (window.mermaid) return window.mermaid.run({ nodes: mermaidNodes });
      }).catch(function (err) {
        console.warn('Mermaid 渲染失败', err);
        mermaidNodes.forEach(function (node) {
          node.textContent = '图表渲染失败：' + (err && err.message ? err.message : '');
        });
      });
    }
  }

  // ---- 视图：课程 -----------------------------------------------------------

  function viewCourses() {
    const offline = S.offline || {};
    const dl = (offline.downloaded || {}).courses || [];
    const catalog = (offline.catalog || {}).courses || [];
    const dlMap = {};
    dl.forEach((c) => { dlMap[c.slug] = c; });
    const progress = offline.progress || {};
    const downloadedHtml = dl.length ? dl.map((c) => `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(c.title)}</div>
          <div class="desc">${esc(c.subject || '')} · ${esc(c.lesson_count || 0)} 个课时 · 下载于 ${esc(formatTime(c.downloaded_at))}</div>
        </div>
        <button type="button" class="btn small" data-act="course-open" data-slug="${esc(c.slug)}">继续学习</button>
        <button type="button" class="btn secondary small" data-act="course-remove" data-slug="${esc(c.slug)}">删除</button>
      </div>`).join('') : '<div class="empty">还没有下载课程。下面刷新目录后可以把课程下载到本地，离线也能看。</div>';
    const catalogHtml = catalog.length ? catalog.map((c) => {
      const has = !!dlMap[c.slug];
      return `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(c.title)} ${has ? '<span class="pill ok">已下载</span>' : ''}</div>
          <div class="desc">${esc(c.subject || '')} · ${esc(c.summary || c.description || '')}</div>
        </div>
        <button type="button" class="btn small ${has ? 'secondary' : ''}" data-act="course-download" data-slug="${esc(c.slug)}">${has ? '重新下载' : '下载'}</button>
      </div>`;
    }).join('') : '<div class="empty">目录里还没有课程，点右上角「刷新目录」。</div>';
    return `
      <section class="card">
        <h3>已下载的课程</h3>
        <p class="small">离线阅读课程正文，学习进度会记在本地，联网后自动上传。</p>
        <div class="list">${downloadedHtml}</div>
      </section>
      <section class="card">
        <h3>站点上的课程</h3>
        <div class="list">${catalogHtml}</div>
      </section>`;
  }

  async function courseDownload(slug) {
    if (S.busy['course:' + slug]) return;
    S.busy['course:' + slug] = true;
    toast('正在下载课程…', 'ok');
    try {
      const payload = await call('download', 'course', slug);
      if (payload.success === false) { toast(payload.error || '下载失败', 'error'); return; }
      // download 返回 {success, item, state}，state 才是完整站点状态；直接
      // applyPayload(payload) 会把 configured/logged_in 一起冲掉，界面被踢回连接设置。
      if (payload.state) applyPayload(payload.state);
      await reloadOffline();
      toast('课程已下载', 'ok');
    } catch (err) { toast(err.message || String(err), 'error'); }
    finally { delete S.busy['course:' + slug]; render(); }
  }

  async function courseRemove(slug) {
    try {
      const payload = await call('remove_download', 'course', slug);
      if (payload.state) applyPayload(payload.state);
      await reloadOffline();
      toast('已从本地删除', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function courseOpen(slug) {
    try {
      const payload = await call('get_course', slug);
      if (payload.success === false) { toast(payload.error || '打不开课程', 'error'); return; }
      S.reader = { slug: slug, course: payload.course || {}, chapters: payload.chapters || [], lessonId: null };
      S.view = 'reader';
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  function findLesson(reader, lessonId) {
    for (const chapter of reader.chapters || []) {
      for (const lesson of chapter.lessons || []) {
        if (String(lesson.id) === String(lessonId)) return { chapter: chapter, lesson: lesson };
      }
    }
    return null;
  }

  function viewReader() {
    const reader = S.reader || { chapters: [] };
    const progress = (S.offline || {}).progress || {};
    let selected = null;
    if (reader.lessonId != null) selected = findLesson(reader, reader.lessonId);
    if (!selected) {
      for (const chapter of reader.chapters || []) {
        const lesson = (chapter.lessons || [])[0];
        if (lesson) { selected = { chapter: chapter, lesson: lesson }; reader.lessonId = lesson.id; break; }
      }
    }
    const chaptersHtml = (reader.chapters || []).map((chapter) => {
      const lessons = (chapter.lessons || []).map((lesson) => {
        const p = progress[String(lesson.id)];
        const done = p && p.status === 'completed';
        const current = selected && String(selected.lesson.id) === String(lesson.id);
        return `<button type="button" class="${current ? 'active' : ''}" data-act="lesson-select" data-id="${esc(lesson.id)}">${esc(lesson.title || '未命名课时')}${done ? '<span class="badge-done">✓</span>' : ''}</button>`;
      }).join('');
      return `<div class="tiny muted" style="margin:8px 0 2px">${esc(chapter.title || '')}</div>${lessons}`;
    }).join('');
    let lessonHtml = '<div class="empty">这门课程还没有课时。</div>';
    if (selected) {
      const lesson = selected.lesson;
      const p = progress[String(lesson.id)] || {};
      lessonHtml = `
        <div class="row-between" style="margin-bottom:8px">
          <div class="tiny muted">${esc(selected.chapter.title || '')}</div>
          <div class="row">
            <span class="pill ${p.status === 'completed' ? 'ok' : ''}">${p.status === 'completed' ? '已学完' : (p.progress_pct ? '已读 ' + p.progress_pct + '%' : '未开始')}</span>
            <button type="button" class="btn small" data-act="lesson-complete" data-id="${esc(lesson.id)}">${p.status === 'completed' ? '再次记录完成' : '标记完成'}</button>
          </div>
        </div>
        <div class="md">${renderMarkdown(lesson.content_md || '')}</div>`;
    }
    return `
      <div class="row" style="margin-bottom:12px">
        <button type="button" class="btn secondary small" data-act="reader-back">← 返回课程</button>
        <div class="grow"><strong>${esc(reader.course.title || reader.slug)}</strong></div>
      </div>
      <div class="reader">
        <div class="chapters card" style="padding:10px">${chaptersHtml || '<div class="empty">没有章节</div>'}</div>
        <div class="lesson card">${lessonHtml}</div>
      </div>`;
  }

  async function lessonSelect(id) {
    if (!S.reader) return;
    S.reader.lessonId = id;
    render();
    try {
      const existing = ((S.offline || {}).progress || {})[String(id)] || {};
      if (!existing.status) {
        const payload = await call('save_progress', Number(id), 'reading', 10, 0, 0);
        if (payload.success) { S.state = payload.state || S.state; await reloadOffline(); }
      }
    } catch (err) { /* 进度记录失败不挡阅读 */ }
  }

  async function lessonComplete(id) {
    try {
      const payload = await call('save_progress', Number(id), 'completed', 100, 0, 30);
      if (payload.success === false) { toast(payload.error || '记录失败', 'error'); return; }
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      toast('已标记完成', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function reloadOffline() {
    try {
      const payload = await call('get_offline_state');
      applyPayload(payload);
    } catch (err) { /* 忽略 */ }
  }

  // ---- 视图：题库 -----------------------------------------------------------

  function viewBanks() {
    const offline = S.offline || {};
    const dl = (offline.downloaded || {}).banks || [];
    const catalog = (offline.catalog || {}).banks || [];
    const dlMap = {};
    dl.forEach((b) => { dlMap[String(b.id)] = b; });
    const dlHtml = dl.length ? dl.map((b) => `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(b.title)}</div>
          <div class="desc">${esc(b.subject || '')} · ${esc(b.question_count || 0)} 题 · 下载于 ${esc(formatTime(b.downloaded_at))}</div>
        </div>
        <button type="button" class="btn small" data-act="bank-open" data-id="${esc(b.id)}">开始练习</button>
        <button type="button" class="btn secondary small" data-act="bank-remove" data-id="${esc(b.id)}">删除</button>
      </div>`).join('') : '<div class="empty">还没有下载题库。两位数以内的题可以离线做，交卷后本地判分，联网后自动记录。</div>';
    const catalogHtml = catalog.length ? catalog.map((b) => {
      const has = !!dlMap[String(b.id)];
      return `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(b.title)} ${has ? '<span class="pill ok">已下载</span>' : ''}</div>
          <div class="desc">${esc(b.subject || '')} · ${esc(b.question_count || 0)} 题 · ${esc(b.description || '')}</div>
        </div>
        <button type="button" class="btn small ${has ? 'secondary' : ''}" data-act="bank-download" data-id="${esc(b.id)}">${has ? '重新下载' : '下载'}</button>
      </div>`;
    }).join('') : '<div class="empty">目录里还没有题库，点右上角「刷新目录」。</div>';
    const history = (offline.practice_history || []).slice().reverse().slice(0, 5);
    const historyHtml = history.length ? history.map((h) => `
      <div class="item">
        <div class="grow"><div class="title">${esc(h.correct_count)} / ${esc(h.question_count)} 题正确</div>
        <div class="desc">${esc(formatTime(h.at))} · ${esc(h.duration_sec)} 秒${h.synced ? ' · 已上传' : ' · 待上传'}</div></div>
        <span class="pill ${h.synced ? 'ok' : 'warn'}">${h.synced ? '已同步' : '本地'}</span>
      </div>`).join('') : '';
    return `
      <section class="card">
        <h3>已下载的题库</h3>
        <p class="small">离线做题，提交后本地判分并显示讲解。</p>
        <div class="list">${dlHtml}</div>
      </section>
      <section class="card">
        <h3>站点上的题库</h3>
        <div class="list">${catalogHtml}</div>
      </section>
      ${historyHtml ? '<section class="card"><h3>最近练习</h3><div class="list">' + historyHtml + '</div></section>' : ''}`;
  }

  async function bankDownload(id) {
    try {
      const payload = await call('download', 'bank', id);
      if (payload.success === false) { toast(payload.error || '下载失败', 'error'); return; }
      if (payload.state) applyPayload(payload.state);
      toast('题库已下载', 'ok');
    } catch (err) { toast(err.message || String(err), 'error'); }
    finally { await reloadOffline(); render(); }
  }

  async function bankRemove(id) {
    try {
      const payload = await call('remove_download', 'bank', id);
      if (payload.success === false) { toast(payload.error || '删除失败', 'error'); return; }
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      toast('已删除', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function bankOpen(id) {
    try {
      const payload = await call('get_bank', id);
      if (payload.success === false) { toast(payload.error || '打不开题库', 'error'); return; }
      S.quiz = { bank: payload.bank || {}, questions: payload.questions || [], result: null, startedAt: Date.now() };
      S.view = 'quiz';
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  function questionInputHtml(q, namePrefix) {
    const qid = esc(q.id);
    const type = String(q.type || '');
    if (type === 'single' || type === 'multiple') {
      const inputType = type === 'multiple' ? 'checkbox' : 'radio';
      return (q.options || []).map((opt) => `
        <label class="option-row">
          <input type="${inputType}" name="${namePrefix}-${qid}" value="${esc(opt.label)}">
          <span><strong>${esc(opt.label)}.</strong> <span class="md md-inline">${renderMarkdownInline(opt.content_md || '')}</span></span>
        </label>`).join('');
    }
    if (type === 'judge') {
      return `
        <label class="option-row"><input type="radio" name="${namePrefix}-${qid}" value="true"><span>正确</span></label>
        <label class="option-row"><input type="radio" name="${namePrefix}-${qid}" value="false"><span>错误</span></label>`;
    }
    if (type === 'fill') {
      const blanks = q.blanks || [];
      if (!blanks.length) return `<input class="input" data-blank="${qid}-0" placeholder="填写答案">`;
      return blanks.map((b, i) => `<div class="field"><label>第 ${i + 1} 空</label><input class="input" data-blank="${qid}-${esc(b.index != null ? b.index : i)}" placeholder="填写答案"></div>`).join('');
    }
    return `<textarea class="input" data-text="${qid}" placeholder="写下你的答案（主观题不自动判分）"></textarea>`;
  }

  function viewQuiz() {
    const quiz = S.quiz || { questions: [] };
    if (quiz.result) {
      const r = quiz.result;
      const total = Number(r.total_score) || 0;
      const max = Number(r.max_score) || 0;
      const html = (quiz.questions || []).map((q, index) => {
        const res = (r.results || {})[String(q.id)] || {};
        const options = (q.options || []).map((opt) => {
          const isCorrect = (res.correct_options || []).indexOf(String(opt.label)) >= 0;
          const isChosen = [].concat(res.user_answer || []).map(String).indexOf(String(opt.label)) >= 0;
          const cls = isCorrect ? ' correct' : (isChosen ? ' wrong' : '');
          return `<div class="option-row${cls}"><span><strong>${esc(opt.label)}.</strong> <span class="md md-inline">${renderMarkdownInline(opt.content_md || '')}</span>${isCorrect ? ' ✓' : ''}${isChosen && !isCorrect ? ' ✗' : ''}</span></div>`;
        }).join('');
        const correct = res.correct === true ? '<span class="pill ok">正确</span>' : (res.correct === false ? '<span class="pill" style="color:var(--danger)">错误</span>' : '<span class="pill">主观题</span>');
        const detail = res.detail || {};
        const blankHtml = (detail.blank_results || []).map((b) => `<div class="tiny muted">第 ${b.index + 1} 空：你的答案 ${esc(b.correct ? '正确' : '不对')}，参考答案 ${esc(b.expected)}</div>`).join('');
        return `
          <section class="card question-card">
            <div class="row-between"><div class="title" style="font-weight:600">第 ${index + 1} 题</div>${correct}</div>
            <div class="md" style="margin:8px 0">${renderMarkdown(q.content_md || '')}</div>
            ${options}${blankHtml}
            ${q.analysis_md ? '<details style="margin-top:8px"><summary class="small muted" style="cursor:pointer">查看讲解</summary><div class="md" style="margin-top:6px">' + renderMarkdown(q.analysis_md) + '</div></details>' : ''}
          </section>`;
      }).join('');
      return `
        <div class="row" style="margin-bottom:12px">
          <button type="button" class="btn secondary small" data-act="quiz-back">← 返回题库</button>
          <div class="grow"><strong>${esc(quiz.bank.title || '练习')}</strong></div>
        </div>
        <section class="card">
          <h3>练习结果</h3>
          <div class="stats" style="margin:10px 0">
            <div class="stat"><div class="num">${esc(r.correct_count)} / ${esc(r.question_count)}</div><div class="label">答对题数</div></div>
            <div class="stat"><div class="num">${esc(total)} / ${esc(max)}</div><div class="label">得分</div></div>
            <div class="stat"><div class="num">${esc(r.duration_sec)} 秒</div><div class="label">用时</div></div>
          </div>
          <p class="tiny muted">这次练习已经记在本地，联网后会自动上传到学院。</p>
        </section>
        ${html}`;
    }
    const cards = (quiz.questions || []).map((q, index) => `
      <section class="card question-card" data-question="${esc(q.id)}">
        <div class="row-between">
          <div style="font-weight:600">第 ${index + 1} 题 <span class="pill">${esc(q.type === 'single' ? '单选' : q.type === 'multiple' ? '多选' : q.type === 'judge' ? '判断' : q.type === 'fill' ? '填空' : '主观')}</span></div>
          <div class="tiny muted">${esc(q.score ? q.score + ' 分' : '')}</div>
        </div>
        <div class="md" style="margin:8px 0">${renderMarkdown(q.content_md || '')}</div>
        ${questionInputHtml(q, 'q')}
      </section>`).join('');
    return `
      <div class="row" style="margin-bottom:12px">
        <button type="button" class="btn secondary small" data-act="quiz-back">← 返回题库</button>
        <div class="grow"><strong>${esc(quiz.bank.title || '练习')}</strong></div>
        <span class="tiny muted">共 ${(quiz.questions || []).length} 题</span>
      </div>
      ${cards || '<div class="card"><div class="empty">这个题库还没有题目。</div></div>'}
      <div class="row" style="margin-top:4px">
        <button type="button" class="btn big" data-act="quiz-submit">交卷</button>
        <span class="tiny muted">交卷后在本地判分并记录；需要联网时自动上传。</span>
      </div>`;
  }

  function collectAnswers() {
    const quiz = S.quiz || { questions: [] };
    const answers = {};
    for (const q of quiz.questions || []) {
      const qid = String(q.id);
      const type = String(q.type || '');
      if (type === 'single' || type === 'multiple' || type === 'judge') {
        const checks = document.querySelectorAll('input[name="q-' + qid + '"]:checked');
        const values = Array.prototype.map.call(checks, (c) => c.value);
        if (type === 'multiple') answers[qid] = values;
        else if (values.length) answers[qid] = values[0];
      } else if (type === 'fill') {
        const obj = {};
        document.querySelectorAll('[data-blank^="' + qid + '-"]').forEach((input) => {
          const index = input.getAttribute('data-blank').slice(qid.length + 1);
          obj[index] = input.value;
        });
        answers[qid] = obj;
      } else {
        const area = document.querySelector('[data-text="' + qid + '"]');
        if (area) answers[qid] = area.value;
      }
    }
    return answers;
  }

  async function quizSubmit() {
    if (!S.quiz) return;
    const quiz = S.quiz;
    const ids = (quiz.questions || []).map((q) => Number(q.id));
    const answers = collectAnswers();
    const seconds = Math.max(1, Math.round((Date.now() - (quiz.startedAt || Date.now())) / 1000));
    try {
      const payload = await call('submit_practice', ids, answers, seconds);
      if (payload.success === false) { toast(payload.error || '提交失败', 'error'); return; }
      quiz.result = payload.result;
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      toast('交卷完成', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- 视图：资料 -----------------------------------------------------------

  function viewLibrary() {
    const offline = S.offline || {};
    const dl = (offline.downloaded || {}).library || [];
    const catalog = (offline.catalog || {}).library || [];
    const dlMap = {};
    dl.forEach((item) => { dlMap[String(item.id)] = item; });
    const dlHtml = dl.length ? dl.map((item) => `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(item.title)}</div>
          <div class="desc">${esc(item.filename)} · ${esc(formatBytes(item.size_bytes))} · ${esc(formatTime(item.downloaded_at))}</div>
        </div>
        <button type="button" class="btn small" data-act="library-open" data-id="${esc(item.id)}">打开</button>
        <button type="button" class="btn secondary small" data-act="library-remove" data-id="${esc(item.id)}">删除</button>
      </div>`).join('') : '<div class="empty">还没有下载资料。下载后可以用系统默认程序离线打开。</div>';
    const catalogHtml = catalog.length ? catalog.map((item) => {
      const has = !!dlMap[String(item.id)];
      return `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(item.title)} ${has ? '<span class="pill ok">已下载</span>' : ''}</div>
          <div class="desc">${esc(item.kind || '')} · ${esc(formatBytes(item.size_bytes))} · ${esc(item.description || '')}</div>
        </div>
        <button type="button" class="btn small ${has ? 'secondary' : ''}" data-act="library-download" data-id="${esc(item.id)}">${has ? '重新下载' : '下载'}</button>
      </div>`;
    }).join('') : '<div class="empty">目录里还没有可下载的资料，点右上角「刷新目录」。</div>';
    return `
      <section class="card">
        <h3>已下载的资料</h3>
        <div class="list">${dlHtml}</div>
      </section>
      <section class="card">
        <h3>站点上的资料</h3>
        <div class="list">${catalogHtml}</div>
      </section>`;
  }

  async function libraryDownload(id) {
    toast('正在下载资料…', 'ok');
    try {
      const payload = await call('download', 'library', id);
      if (payload.success === false) { toast(payload.error || '下载失败', 'error'); return; }
      if (payload.state) applyPayload(payload.state);
      toast('资料已下载', 'ok');
    } catch (err) { toast(err.message || String(err), 'error'); }
    finally { await reloadOffline(); render(); }
  }

  async function libraryRemove(id) {
    try {
      const payload = await call('remove_download', 'library', id);
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      toast('已删除', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function libraryOpen(id) {
    try {
      const payload = await call('open_library_item', id);
      if (payload.success === false) toast(payload.error || '打不开', 'error');
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- 视图：插件 -----------------------------------------------------------

  function viewPlugins() {
    const offline = S.offline || {};
    const dl = (offline.downloaded || {}).plugins || [];
    const catalog = (offline.catalog || {}).plugins || [];
    const dlMap = {};
    dl.forEach((p) => { dlMap[String(p.id)] = p; });
    const dlHtml = dl.length ? dl.map((p) => {
      const pages = p.pages || [];
      const pageButtons = pages.map((pg) => `<button type="button" class="btn small" data-act="plugin-open" data-plugin="${esc(p.id)}" data-page="${esc(pg.name)}">离线打开 · ${esc(pg.name)}</button>`).join(' ');
      return `
      <div class="item" style="align-items:flex-start">
        <div class="grow">
          <div class="title">${esc(p.name)} <span class="pill">${esc(p.version || '')}</span></div>
          <div class="desc">${esc(p.description || '')}<br>下载于 ${esc(formatTime(p.downloaded_at))}</div>
          <div class="row" style="margin-top:6px">${pageButtons || '<span class="tiny muted">没有可离线打开的页面</span>'}</div>
        </div>
        <button type="button" class="btn secondary small" data-act="plugin-remove" data-id="${esc(p.id)}">删除</button>
      </div>`;
    }).join('') : '<div class="empty">还没有下载插件。几何画板、物理实验室这类插件下载后可以离线打开；依赖站点登录的功能在离线时会自动改用本地数据。</div>';
    const catalogHtml = catalog.length ? catalog.map((p) => {
      const has = !!dlMap[String(p.id)];
      return `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(p.name)} ${has ? '<span class="pill ok">已下载</span>' : ''} <span class="pill">${esc(p.version || '')}</span></div>
          <div class="desc">${esc(p.description || '')}</div>
        </div>
        <button type="button" class="btn small ${has ? 'secondary' : ''}" data-act="plugin-download" data-id="${esc(p.id)}">${has ? '重新下载' : '下载'}</button>
      </div>`;
    }).join('') : '<div class="empty">站点上还没有可用插件，点右上角「刷新目录」。</div>';
    return `
      <section class="card">
        <h3>已下载的插件</h3>
        <p class="small">离线打开时会使用本地缓存的插件文件；几何画板的画板保存在本地，其他依赖站点的功能需要联网时才能用。</p>
        <div class="list">${dlHtml}</div>
      </section>
      <section class="card">
        <h3>站点上的插件</h3>
        <div class="list">${catalogHtml}</div>
      </section>`;
  }

  async function pluginDownload(id) {
    toast('正在下载插件…', 'ok');
    try {
      const payload = await call('download', 'plugin', id);
      if (payload.success === false) { toast(payload.error || '下载失败', 'error'); return; }
      if (payload.state) applyPayload(payload.state);
      toast('插件已下载', 'ok');
    } catch (err) { toast(err.message || String(err), 'error'); }
    finally { await reloadOffline(); render(); }
  }

  async function pluginRemove(id) {
    try {
      const payload = await call('remove_download', 'plugin', id);
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      toast('已删除', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function pluginOpen(id, page) {
    try {
      const payload = await call('open_plugin_window', id, page || '');
      if (payload.success === false) toast(payload.error || '打不开插件', 'error');
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- 视图：游戏 -----------------------------------------------------------

  function viewGame() {
    const offline = S.offline || {};
    const game = offline.game || {};
    const words = game.words || [];
    const pairs = game.pairs || [];
    if (S.game && S.game.kind === 'crossword') return viewCrossword();
    if (S.game && S.game.kind === 'match') return viewMatch();
    const history = (offline.game_history || []).slice().reverse().slice(0, 6);
    const historyHtml = history.length ? history.map((h) => `
      <div class="item">
        <div class="grow"><div class="title">${esc(h.game === 'crossword' ? '填字游戏' : '单词连线')} · ${esc(h.score)} 分</div>
        <div class="desc">${esc(formatTime(h.at))} · ${esc(h.duration_sec)} 秒</div></div>
      </div>`).join('') : '';
    return `
      <section class="card">
        <h3>离线游戏</h3>
        <p class="small">用下载到本地的词汇玩，成绩记在本地，联网后自动上传。</p>
        <div class="split-2">
          <div class="card" style="box-shadow:none;background:var(--chip);border-color:transparent">
            <h3>填字游戏</h3>
            <p class="small">${words.length ? '本地有 ' + words.length + ' 个词条，随机抽一部分组成填字盘。' : '还没有词条，先联网刷新目录。'}</p>
            <button type="button" class="btn" data-act="game-start-crossword" ${words.length < 3 ? 'disabled' : ''}>开始填字</button>
          </div>
          <div class="card" style="box-shadow:none;background:var(--chip);border-color:transparent">
            <h3>单词连线</h3>
            <p class="small">${pairs.length ? '本地有 ' + pairs.length + ' 对词条，随机抽几对连线。' : '还没有词条，先联网刷新目录。'}</p>
            <button type="button" class="btn" data-act="game-start-match" ${pairs.length < 3 ? 'disabled' : ''}>开始连线</button>
          </div>
        </div>
      </section>
      ${historyHtml ? '<section class="card"><h3>最近成绩</h3><div class="list">' + historyHtml + '</div></section>' : ''}`;
  }

  function shuffle(list) {
    const arr = list.slice();
    for (let i = arr.length - 1; i > 0; i -= 1) {
      const j = Math.floor(Math.random() * (i + 1));
      const t = arr[i]; arr[i] = arr[j]; arr[j] = t;
    }
    return arr;
  }

  function buildCrossword(words, size) {
    const pool = shuffle(words.filter((w) => /^[a-zA-Z]{3,}$/.test(String(w.word || '')))).slice(0, 40);
    const cells = {}; // "r,c" -> letter
    const placed = [];
    const numbered = new Set();
    function key(r, c) { return r + ',' + c; }
    function fits(word, r, c, dir) {
      let crossings = 0;
      for (let i = 0; i < word.length; i += 1) {
        const rr = r + (dir === 'down' ? i : 0);
        const cc = c + (dir === 'across' ? i : 0);
        if (rr < 0 || cc < 0 || rr >= size || cc >= size) return false;
        const existing = cells[key(rr, cc)];
        if (existing) {
          if (existing !== word[i]) return false;
          crossings += 1;
        } else {
          if (dir === 'across') {
            if (cells[key(rr - 1, cc)] || cells[key(rr + 1, cc)]) return false;
          } else {
            if (cells[key(rr, cc - 1)] || cells[key(rr, cc + 1)]) return false;
          }
        }
      }
      if (!crossings) return false;
      const before = dir === 'across' ? [r, c - 1] : [r - 1, c];
      const after = dir === 'across' ? [r, c + word.length] : [r + word.length, c];
      if (cells[key(before[0], before[1])] || cells[key(after[0], after[1])]) return false;
      return true;
    }
    function place(entry, r, c, dir) {
      const word = String(entry.word).toUpperCase();
      for (let i = 0; i < word.length; i += 1) {
        const rr = r + (dir === 'down' ? i : 0);
        const cc = c + (dir === 'across' ? i : 0);
        cells[key(rr, cc)] = word[i];
      }
      const startKey = key(r, c);
      let number = null;
      if (!numbered.has(startKey)) { numbered.add(startKey); number = numbered.size; }
      placed.push({ word: word, clue: entry.clue || '', r: r, c: c, dir: dir, number: number });
    }
    if (!pool.length) return null;
    const first = pool[0];
    if (first.word.length > size) return null;
    const startC = Math.max(0, Math.floor((size - first.word.length) / 2));
    place(first, Math.floor(size / 2), startC, 'across');
    for (let idx = 1; idx < pool.length && placed.length < 12; idx += 1) {
      const entry = pool[idx];
      const word = String(entry.word).toUpperCase();
      if (word.length > size) continue;
      let done = false;
      for (let i = 0; i < word.length && !done; i += 1) {
        for (let target = 0; target < placed.length && !done; target += 1) {
          const p = placed[target];
          for (let j = 0; j < p.word.length && !done; j += 1) {
            if (p.word[j] !== word[i]) continue;
            const pr = p.r + (p.dir === 'down' ? j : 0);
            const pc = p.c + (p.dir === 'across' ? j : 0);
            const dir = p.dir === 'across' ? 'down' : 'across';
            const r = pr - (dir === 'down' ? i : 0);
            const c = pc - (dir === 'across' ? i : 0);
            if (fits(word, r, c, dir)) { place(entry, r, c, dir); done = true; }
          }
        }
      }
    }
    // 重新编号：按起点位置从上到下、从左到右
    const starts = [];
    placed.forEach((p) => { if (!starts.some((s) => s.r === p.r && s.c === p.c)) starts.push({ r: p.r, c: p.c }); });
    starts.sort((a, b) => (a.r - b.r) || (a.c - b.c));
    const numberMap = {};
    starts.forEach((s, i) => { numberMap[key(s.r, s.c)] = i + 1; });
    const rows = [];
    const cols = [];
    placed.forEach((p) => {
      p.number = numberMap[key(p.r, p.c)] || null;
      rows.push(p.r + (p.dir === 'down' ? p.word.length - 1 : 0));
      cols.push(p.c + (p.dir === 'across' ? p.word.length - 1 : 0));
    });
    const minR = Math.min.apply(null, placed.map((p) => p.r));
    const minC = Math.min.apply(null, placed.map((p) => p.c));
    const maxR = Math.max.apply(null, rows);
    const maxC = Math.max.apply(null, cols);
    const cellMap = {};
    placed.forEach((p) => {
      for (let i = 0; i < p.word.length; i += 1) {
        const rr = p.r + (p.dir === 'down' ? i : 0) - minR;
        const cc = p.c + (p.dir === 'across' ? i : 0) - minC;
        cellMap[key(rr, cc)] = { letter: p.word[i], number: (i === 0 ? p.number : null) };
      }
    });
    return {
      rows: maxR - minR + 1,
      cols: maxC - minC + 1,
      cells: cellMap,
      placed: placed.map((p) => {
        const cellsList = [];
        for (let i = 0; i < p.word.length; i += 1) {
          cellsList.push(key(p.r + (p.dir === 'down' ? i : 0) - minR, p.c + (p.dir === 'across' ? i : 0) - minC));
        }
        return { word: p.word, clue: p.clue, dir: p.dir, number: p.number, cells: cellsList };
      }),
    };
  }

  function startCrossword() {
    const game = ((S.offline || {}).game || {});
    const puzzle = buildCrossword(game.words || [], Number(game.size) || 15);
    if (!puzzle) { toast('词条不够，组不出填字盘', 'error'); return; }
    S.game = { kind: 'crossword', puzzle: puzzle, startedAt: Date.now(), submitted: false, checked: null, score: 0 };
    render();
  }

  function viewCrossword() {
    const g = S.game;
    const puzzle = g.puzzle;
    let grid = '';
    for (let r = 0; r < puzzle.rows; r += 1) {
      for (let c = 0; c < puzzle.cols; c += 1) {
        const cell = puzzle.cells[r + ',' + c];
        if (!cell) {
          grid += '<div class="cw-cell"></div>';
        } else {
          const num = cell.number ? '<span class="cw-num">' + cell.number + '</span>' : '';
          grid += `<div class="cw-cell">${num}<input maxlength="1" data-cw="${r},${c}" autocomplete="off" spellcheck="false"></div>`;
        }
      }
    }
    const across = puzzle.placed.filter((p) => p.dir === 'across').map((p) => `<li>${esc(p.clue || '')}（${p.word.length}）</li>`).join('');
    const down = puzzle.placed.filter((p) => p.dir === 'down').map((p) => `<li>${esc(p.clue || '')}（${p.word.length}）</li>`).join('');
    const status = g.checked ? `<div class="banner ${g.score === puzzle.placed.length ? 'ok' : 'warn'}">答对了 ${g.score} / ${puzzle.placed.length} 个词${g.submitted ? '，成绩已记录' : ''}</div>` : '';
    return `
      <div class="row" style="margin-bottom:12px">
        <button type="button" class="btn secondary small" data-act="game-back">← 返回游戏</button>
        <div class="grow"><strong>填字游戏</strong></div>
        ${g.checked ? '' : '<button type="button" class="btn" data-act="game-check-crossword">检查并记录</button>'}
        <button type="button" class="btn secondary" data-act="game-start-crossword">换一局</button>
      </div>
      ${status}
      <div class="crossword-wrap">
        <div class="cw-grid" style="grid-template-columns: repeat(${puzzle.cols}, 34px)">${grid}</div>
        <div class="cw-clues">
          <h4>横向</h4><ol>${across}</ol>
          <h4>纵向</h4><ol>${down}</ol>
        </div>
      </div>`;
  }

  async function checkCrossword() {
    const g = S.game;
    if (!g || g.kind !== 'crossword' || !g.puzzle) return;
    const cells = g.puzzle.cells;
    let score = 0;
    const expected = {};
    g.puzzle.placed.forEach((p) => {
      let ok = true;
      p.cells.forEach((key) => {
        const input = document.querySelector('[data-cw="' + key + '"]');
        const value = (input && input.value || '').trim().toUpperCase();
        expected[key] = cells[key].letter;
        if (value !== cells[key].letter) ok = false;
      });
      if (ok) score += 1;
    });
    Object.keys(expected).forEach((key) => {
      const input = document.querySelector('[data-cw="' + key + '"]');
      if (!input) return;
      const value = (input.value || '').trim().toUpperCase();
      input.style.borderColor = value === expected[key] ? 'var(--ok)' : (value ? 'var(--danger)' : '');
      input.style.color = value === expected[key] ? 'var(--ok)' : (value ? 'var(--danger)' : '');
    });
    g.score = score;
    g.checked = true;
    if (!g.submitted) {
      g.submitted = true;
      const seconds = Math.max(1, Math.round((Date.now() - (g.startedAt || Date.now())) / 1000));
      try {
        const payload = await call('submit_game', 'crossword', score, seconds, { total: g.puzzle.placed.length });
        if (payload.success && payload.state) S.state = payload.state;
        await reloadOffline();
      } catch (err) { toast(err.message || String(err), 'error'); }
    }
    toast('答对了 ' + score + ' / ' + g.puzzle.placed.length + ' 个词', 'ok');
    render();
  }

  function startMatch() {
    const pairs = shuffle(((S.offline || {}).game || {}).pairs || []).slice(0, 6);
    if (pairs.length < 2) { toast('词条不够', 'error'); return; }
    const left = pairs.map((p, i) => ({ id: i, word: p.word }));
    const right = shuffle(pairs.map((p, i) => ({ id: i, translation: p.translation })));
    S.game = { kind: 'match', left: left, right: right, selected: null, done: {}, tries: 0, startedAt: Date.now(), submitted: false };
    render();
  }

  function viewMatch() {
    const g = S.game;
    const sel = g.selected || null;
    const doneCount = Object.keys(g.done).length;
    const leftHtml = g.left.map((p) => {
      const cls = g.done[p.id] ? ' done' : (sel && sel.side === 'left' && sel.id === String(p.id) ? ' selected' : '');
      return `<div class="match-item${cls}" data-act="match-pick" data-side="left" data-id="${p.id}">${esc(p.word)}</div>`;
    }).join('');
    const rightHtml = g.right.map((p) => {
      const cls = g.done[p.id] ? ' done' : (sel && sel.side === 'right' && sel.id === String(p.id) ? ' selected' : '');
      return `<div class="match-item${cls}" data-act="match-pick" data-side="right" data-id="${p.id}">${esc(p.translation)}</div>`;
    }).join('');
    return `
      <div class="row" style="margin-bottom:12px">
        <button type="button" class="btn secondary small" data-act="game-back">← 返回游戏</button>
        <div class="grow"><strong>单词连线</strong></div>
        <span class="pill">${doneCount} / ${g.left.length}</span>
        <button type="button" class="btn secondary" data-act="game-start-match">换一局</button>
      </div>
      <div class="match-cols">
        <div class="match-col">${leftHtml}</div>
        <div class="match-col">${rightHtml}</div>
      </div>
      <p class="tiny muted" style="margin-top:12px">先点左边的单词，再点右边对应的中文意思。</p>`;
  }

  function matchPick(side, id) {
    const g = S.game;
    if (!g || g.kind !== 'match') return;
    const picked = String(id);
    if (picked in g.done) return;
    const current = g.selected;
    if (!current || current.side === side) {
      g.selected = (current && current.side === side && current.id === picked) ? null : { side: side, id: picked };
      render();
      return;
    }
    g.tries += 1;
    const matched = current.id === picked;
    g.selected = null;
    if (matched) {
      g.done[picked] = true;
      if (Object.keys(g.done).length === g.left.length && !g.submitted) {
        g.submitted = true;
        const seconds = Math.max(1, Math.round((Date.now() - (g.startedAt || Date.now())) / 1000));
        const score = Math.max(1, g.left.length * 10 - Math.max(0, g.tries - g.left.length) * 2);
        call('submit_game', 'word_match', score, seconds, { pairs: g.left.length, tries: g.tries })
          .then((payload) => { if (payload.success) { if (payload.state) S.state = payload.state; reloadOffline(); } })
          .catch(() => {});
        toast('全部连对了！', 'ok');
      }
      render();
    } else {
      render();
      const el = document.querySelector('.match-item[data-id="' + picked + '"]');
      if (el) { el.classList.add('wrong'); setTimeout(() => el.classList.remove('wrong'), 360); }
    }
  }

  // ---- 视图：笔记 -----------------------------------------------------------

  function noteText(value) {
    if (typeof value === 'string') return value;
    if (value && typeof value === 'object' && typeof value.text === 'string') return value.text;
    try { return JSON.stringify(value, null, 2); } catch (e) { return String(value); }
  }

  function viewNotes() {
    const notes = (S.offline || {}).notes || [];
    const draft = S.noteDraft;
    const editor = draft ? `
      <section class="card">
        <h3>${draft.key ? '编辑笔记' : '新建笔记'}</h3>
        <div class="field">
          <label for="xy-note-key">笔记名字</label>
          <input class="input" id="xy-note-key" value="${esc(draft.key || '')}" ${draft.key ? 'readonly' : ''} placeholder="例如：数学错题整理" autocomplete="off">
        </div>
        <div class="field">
          <label for="xy-note-value">正文</label>
          <textarea class="input" id="xy-note-value" style="min-height:220px">${esc(draft.value || '')}</textarea>
        </div>
        <div class="row">
          <button type="button" class="btn" data-act="note-save">保存</button>
          <button type="button" class="btn secondary" data-act="note-cancel">取消</button>
        </div>
      </section>` : '';
    const list = notes.length ? notes.map((note) => `
      <div class="item" style="align-items:flex-start">
        <div class="grow">
          <div class="title">${esc(note.key)}</div>
          <div class="desc" style="white-space:pre-wrap;max-height:76px;overflow:hidden">${esc(noteText(note.value).slice(0, 220))}</div>
          <div class="tiny muted" style="margin-top:3px">${esc(formatTime(note.updated_at))}</div>
        </div>
        <button type="button" class="btn small" data-act="note-edit" data-key="${esc(note.key)}">编辑</button>
      </div>`).join('') : '<div class="empty">还没有笔记。离线新写的笔记会在联网后自动上传。</div>';
    return `
      ${editor}
      <section class="card">
        <div class="row-between">
          <h3>笔记</h3>
          <button type="button" class="btn small" data-act="note-new">新建笔记</button>
        </div>
        <div class="list" style="margin-top:10px">${list}</div>
      </section>`;
  }

  function noteNew() {
    S.noteDraft = { key: '', value: '' };
    if (S.view !== 'notes') { S.view = 'notes'; }
    render();
  }

  function noteEdit(key) {
    const note = ((S.offline || {}).notes || []).find((n) => String(n.key) === String(key));
    if (!note) return;
    S.noteDraft = { key: String(note.key), value: noteText(note.value) };
    render();
  }

  async function noteSave() {
    const keyEl = $('#xy-note-key');
    const valueEl = $('#xy-note-value');
    const key = (keyEl && keyEl.value || '').trim();
    const value = valueEl ? valueEl.value : '';
    if (!key) { toast('给笔记起个名字', 'error'); return; }
    try {
      const payload = await call('save_note', key, value);
      if (payload.success === false) { toast(payload.error || '保存失败', 'error'); return; }
      if (payload.state) S.state = payload.state;
      S.noteDraft = null;
      await reloadOffline();
      toast('已保存', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- 视图：待办 -----------------------------------------------------------

  function viewTodos() {
    const todos = (S.offline || {}).todos || { lists: [], items: [] };
    const lists = todos.lists || [];
    const items = todos.items || [];
    const filter = S.todoFilter || 'all';
    const filtered = items.filter((it) => filter === 'all' ? true : (it.list_id == null && filter === 'none' ? true : String(it.list_id) === String(filter)));
    const listButtons = ['all'].concat(lists.map((l) => String(l.id))).map((id) => {
      const name = id === 'all' ? '全部' : ((lists.find((l) => String(l.id) === id) || {}).name || '清单');
      return `<button type="button" class="${filter === id ? 'active' : ''}" data-act="todo-filter" data-list="${esc(id)}">${esc(name)}</button>`;
    }).join('');
    const itemsHtml = filtered.length ? filtered.map((it) => `
      <div class="todo-item ${it.is_done ? 'done' : ''}">
        <input type="checkbox" ${it.is_done ? 'checked' : ''} data-change="todo-toggle" data-id="${esc(it.id)}">
        <div class="grow">
          <div class="title" style="font-weight:600">${esc(it.title)}</div>
          ${it.notes ? '<div class="tiny muted">' + esc(it.notes) + '</div>' : ''}
          <div class="tiny muted">${it.due_at ? '截止 ' + esc(formatTime(it.due_at)) : '无截止时间'}${it.priority > 0 ? ' · 优先级 ' + esc(it.priority) : ''}</div>
        </div>
        <button type="button" class="btn secondary small" data-act="todo-delete" data-id="${esc(it.id)}">删除</button>
      </div>`).join('') : '<div class="empty">这里还没有待办。离线添加的待办会在联网后自动上传。</div>';
    return `
      <section class="card">
        <h3>添加待办</h3>
        <div class="row">
          <input class="input grow" id="xy-todo-title" placeholder="要做什么…" autocomplete="off">
          <select class="input" id="xy-todo-list" style="width:auto;min-width:120px">
            <option value="">无清单</option>
            ${lists.map((l) => `<option value="${esc(l.id)}">${esc(l.name)}</option>`).join('')}
          </select>
          <button type="button" class="btn" data-act="todo-add">添加</button>
        </div>
        <div class="row" style="margin-top:10px">
          <input class="input grow" id="xy-todo-list-name" placeholder="新建清单（比如：作业）" autocomplete="off">
          <button type="button" class="btn secondary" data-act="todo-list-add">新建清单</button>
        </div>
      </section>
      <section class="card">
        <div class="tabs">${listButtons}</div>
        <div class="list">${itemsHtml}</div>
      </section>`;
  }

  async function todoAdd() {
    const titleEl = $('#xy-todo-title');
    const listEl = $('#xy-todo-list');
    const title = (titleEl && titleEl.value || '').trim();
    if (!title) { toast('先写待办内容', 'error'); return; }
    const listId = listEl && listEl.value ? listEl.value : null;
    try {
      const payload = await call('todo_create', { title: title, list_id: listId, priority: 0, notes: '', due_at: null });
      if (payload.success === false) { toast(payload.error || '添加失败', 'error'); return; }
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function todoListAdd() {
    const nameEl = $('#xy-todo-list-name');
    const name = (nameEl && nameEl.value || '').trim();
    if (!name) { toast('给清单起个名字', 'error'); return; }
    try {
      const payload = await call('todo_list_create', name, 'blue');
      if (payload.success === false) { toast(payload.error || '创建失败', 'error'); return; }
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function todoToggle(id, checked) {
    try {
      const payload = await call('todo_toggle', id, checked);
      if (payload.success === false) { toast(payload.error || '更新失败', 'error'); return; }
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function todoDelete(id) {
    try {
      const payload = await call('todo_delete', id);
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- 视图：打卡 -----------------------------------------------------------

  function viewCheckin() {
    const checkin = (S.offline || {}).checkin || {};
    const checked = !!checkin.checked_in;
    return `
      <section class="card">
        <h3>每日打卡</h3>
        <p class="small">离线打卡会先记在本地，联网后自动同步到学院。</p>
        <div class="row" style="margin-top:16px;align-items:center">
          <button type="button" class="checkin-big ${checked ? 'done' : ''}" data-act="checkin-do" ${checked ? 'disabled' : ''}>
            <span>${checked ? '今日已打卡' : '今日打卡'}</span>
            <small>${esc(String(checkin.streak || 0))} 天连续</small>
          </button>
          <div class="col">
            <div class="small">累计打卡 <strong>${esc(checkin.total_days || 0)}</strong> 天</div>
            <div class="tiny muted">连续 ${esc(checkin.streak || 0)} 天</div>
          </div>
        </div>
      </section>`;
  }

  async function doCheckin() {
    try {
      const payload = await call('checkin');
      if (payload.success === false) { toast(payload.error || '打卡失败', 'error'); return; }
      if (payload.state) S.state = payload.state;
      await reloadOffline();
      toast(payload.already ? '今天已经打过卡了' : '打卡成功', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  // ---- 视图：同步队列 -------------------------------------------------------

  const OP_LABELS = {
    progress: '学习进度', user_data: '笔记', todo_create: '新建待办', todo_update: '修改待办',
    todo_toggle: '完成/取消待办', todo_delete: '删除待办', todo_list_create: '新建清单',
    todo_list_update: '修改清单', todo_list_delete: '删除清单', checkin: '打卡',
    practice: '练习记录', game_result: '游戏成绩',
  };

  function viewSync() {
    const offline = S.offline || {};
    const queue = offline.queue || [];
    const queueHtml = queue.length ? queue.map((op) => `
      <div class="item">
        <div class="grow">
          <div class="title">${esc(OP_LABELS[op.type] || op.type)}</div>
          <div class="desc">${esc(formatTime(op.created_at))}${op.error ? ' · <span style="color:var(--danger)">' + esc(op.error) + '</span>' : ''}</div>
        </div>
        <span class="pill ${op.error ? 'warn' : ''}">${op.error ? '失败待重试' : '等待上传'}</span>
      </div>`).join('') : '<div class="empty">没有待同步的操作。离线做的笔记、待办、练习、游戏成绩和进度都会排在这里。</div>';
    return `
      <section class="card">
        <div class="row-between">
          <h3>同步队列</h3>
          <button type="button" class="btn" data-act="sync-now"${S.busy.sync ? ' disabled' : ''}>${S.busy.sync ? '同步中…' : '立即同步'}</button>
        </div>
        <p class="small">联网后客户端每分钟会自动尝试上传，也可以点这里手动同步。</p>
        <p class="tiny muted" style="margin:0 0 12px">
          上次同步：${esc(offline.last_sync_at ? formatTime(offline.last_sync_at) : '还没有同步过')}
          ${offline.last_sync_error ? ' · <span style="color:var(--danger)">' + esc(offline.last_sync_error) + '</span>' : ''}
        </p>
        <div class="list">${queueHtml}</div>
      </section>`;
  }

  // ---- 设置弹窗 -------------------------------------------------------------

  function openSettings() {
    const settingsView = window.pywebview && window.pywebview.platform;
    // 设置弹窗复用连接设置里的字段：站点、SSL、测试与保存。
    S.settingsDraft = null;
    S.modal = 'settings';
    renderModal();
  }

  function renderModal() {
    const root = $('#xy-modal-root');
    if (!root) return;
    if (S.modal !== 'settings') { root.innerHTML = ''; return; }
    const state = S.state || {};
    root.innerHTML = `
      <div class="modal-mask" data-act="close-modal">
        <div class="modal" data-modal-body>
          <h3>设置</h3>
          <div class="field">
            <label for="xy-settings-url">站点地址</label>
            <input class="input" id="xy-settings-url" value="${esc(state.site_url || '')}" placeholder="${esc(OFFICIAL_HOST)}" autocomplete="off" spellcheck="false">
          </div>
          <div class="field">
            <label class="check">
              <input type="checkbox" id="xy-settings-ssl" ${state.ignore_ssl ? 'checked' : ''}>
              <span>忽略 SSL 证书问题（危险）<br><span class="tiny muted">只在自签名证书的测试站点使用。</span></span>
            </label>
          </div>
          <div class="row" style="margin-bottom:12px">
            <button type="button" class="btn secondary small" data-act="settings-test">测试连接</button>
            <button type="button" class="btn secondary small" data-act="settings-official">填入官方主站</button>
          </div>
          <p class="tiny muted" id="xy-settings-result" style="margin-bottom:12px"></p>
          <div class="row-between">
            <button type="button" class="btn secondary" data-act="close-modal">取消</button>
            <div class="row">
              ${state.logged_in ? '<button type="button" class="btn danger" data-act="logout">退出登录</button>' : ''}
              <button type="button" class="btn" data-act="settings-save">保存</button>
            </div>
          </div>
        </div>
      </div>`;
  }

  async function settingsSave() {
    const url = ($('#xy-settings-url') || {}).value || '';
    const ignoreSsl = !!($('#xy-settings-ssl') || {}).checked;
    try {
      const payload = await call('set_site', url, ignoreSsl);
      if (payload.success === false) { toast(payload.error || '保存失败', 'error'); return; }
      applyPayload(payload);
      resetSiteFrame();
      S.modal = null;
      toast('设置已保存', 'ok');
      await reloadOffline();
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  async function settingsTest() {
    const url = ($('#xy-settings-url') || {}).value || '';
    const ignoreSsl = !!($('#xy-settings-ssl') || {}).checked;
    const out = $('#xy-settings-result');
    if (out) out.textContent = '正在测试…';
    try {
      const res = await call('test_site', url, ignoreSsl);
      if (out) out.textContent = res.success ? res.message : (res.error || '连接失败');
    } catch (err) { if (out) out.textContent = err.message || String(err); }
  }

  // ---- 渲染入口 -------------------------------------------------------------

  function setSiteVisible(visible) {
    const content = $('#xy-content');
    const host = $('#xy-site-host');
    const main = $('.main');
    if (content) content.hidden = !!visible;
    if (host) host.hidden = !visible;
    if (main) main.classList.toggle('site-mode', !!visible);
  }

  function resetSiteFrame() {
    const frame = $('#xy-site-frame');
    S.siteLoaded = false;
    S.siteUrl = '';
    if (frame) frame.src = 'about:blank';
  }

  function renderContent() {
    const content = $('#xy-content');
    const state = S.state || {};
    if (!S.ready || !state) {
      setSiteVisible(false);
      content.innerHTML = '<div class="empty">正在加载…</div>';
      return;
    }
    if (!state.configured) {
      if (S.view !== 'setup') S.view = 'setup';
      setSiteVisible(false);
      content.innerHTML = viewSetup();
      return;
    }
    if (!state.logged_in) {
      if (S.siteLoaded) resetSiteFrame();
      if (S.view !== 'login' && S.view !== 'setup') S.view = 'login';
      setSiteVisible(false);
      content.innerHTML = S.view === 'setup' ? viewSetup() : viewLogin();
      if (S.view === 'login') startLoginPolling(); else stopLoginPolling();
      return;
    }
    stopLoginPolling();
    if (S.view === 'setup') S.view = 'overview';
    if (S.view === 'portal') {
      setSiteVisible(false);
      const detail = S.portalError
        ? '<p class="small" style="color:var(--danger)">' + esc(S.portalError) + '</p>'
        : '<p class="small muted">正在请求星空学园登录地址；离线时会打开本地保存的离线专用代码。</p>';
      content.innerHTML = `<section class="card">
        <h3>${S.portalPending ? '正在打开星空学园…' : '打不开星空学园'}</h3>
        ${detail}
        <div class="row" style="margin-top:12px">
          <button type="button" class="btn" data-act="open-portal"${S.portalPending ? ' disabled' : ''}>重试</button>
          <button type="button" class="btn secondary" data-act="open-setup">站点设置</button>
        </div>
      </section>`;
      return;
    }
    if (S.view === 'site') {
      setSiteVisible(true);
      return;
    }
    setSiteVisible(false);
    switch (S.view) {
      case 'overview': content.innerHTML = viewOverview(); break;
      case 'courses': content.innerHTML = viewCourses(); break;
      case 'reader': content.innerHTML = viewReader(); break;
      case 'banks': content.innerHTML = viewBanks(); break;
      case 'quiz': content.innerHTML = viewQuiz(); break;
      case 'library': content.innerHTML = viewLibrary(); break;
      case 'plugins': content.innerHTML = viewPlugins(); break;
      case 'game': content.innerHTML = viewGame(); break;
      case 'notes': content.innerHTML = viewNotes(); break;
      case 'todos': content.innerHTML = viewTodos(); break;
      case 'checkin': content.innerHTML = viewCheckin(); break;
      case 'sync': content.innerHTML = viewSync(); break;
      default: S.view = 'overview'; content.innerHTML = viewOverview();
    }
    enhanceMarkdown(content);
  }

  function render() {
    if (!S.ready) return;
    const shell = $('#app');
    if (shell) shell.classList.toggle('portal-mode', S.view === 'portal' || S.view === 'site');
    renderSidebar();
    renderTopbar();
    renderContent();
    renderModal();
  }

  // ---- 事件 -----------------------------------------------------------------

  async function openPortal() {
    S.view = 'portal';
    S.portalPending = true;
    S.portalError = '';
    render();
    try {
      const payload = await call('portal_target');
      if (payload && payload.success && payload.url) {
        window.location.href = payload.url;
        return;
      }
      S.portalPending = false;
      if (payload && payload.need_login) {
        await refresh();
        S.view = 'login';
        render();
        return;
      }
      if (payload && payload.need_setup) {
        S.view = 'setup';
        render();
        return;
      }
      S.portalError = (payload && payload.error) || '无法打开星空学园';
    } catch (err) {
      S.portalPending = false;
      S.portalError = err && err.message ? err.message : String(err);
    }
    render();
  }

  async function openSite(force) {
    const frame = $('#xy-site-frame');
    if (!frame) return;
    if (!force && S.siteLoaded && S.siteUrl) {
      S.view = 'site';
      render();
      return;
    }
    try {
      const payload = await call('site_enter_url');
      if (!payload || payload.success === false) {
        const failed = payload || {};
        if (failed.need_login) {
          S.view = 'login';
          await refresh();
        } else {
          toast(failed.error || '打不开学院', 'error');
          if (S.view === 'site') S.view = 'overview';
        }
        render();
        return;
      }
      if (!S.state || !S.state.logged_in) await refresh();
      S.siteUrl = payload.url;
      S.siteLoaded = true;
      frame.src = payload.url;
      S.view = 'site';
      render();
    } catch (err) {
      toast(err.message || String(err), 'error');
      if (S.view === 'site' && !S.siteLoaded) { S.view = 'overview'; render(); }
    }
  }

  async function logout() {
    try {
      const payload = await call('logout');
      if (payload.success !== false) applyPayload(payload);
      resetSiteFrame();
      S.modal = null;
      S.view = S.state && S.state.configured ? 'login' : 'setup';
      S.reader = null; S.quiz = null; S.game = null;
      await reloadOffline();
      toast('已退出登录', 'ok');
      render();
    } catch (err) { toast(err.message || String(err), 'error'); }
  }

  const ACTIONS = {
    'nav': (d) => {
      if (d.view === 'site') {
        // 已经站在学院页时再点一次 = 刷新站点页面；从离线库切过去就复用已加载的页面
        if (S.view === 'site') { openSite(true); return; }
        S.view = 'site';
        render();
        if (!S.siteLoaded) openSite(false);
        return;
      }
      S.view = d.view;
      if (d.view !== 'notes') S.noteDraft = null;
      render();
    },
    'open-site': openPortal,
    'open-portal': openPortal,
    'refresh-overview': refreshOverview,
    'sync-now': syncNow,
    'setup-save': setupSave,
    'setup-test': setupTest,
    'setup-official': setupOfficial,
    'open-browser-login': openBrowserLogin,
    'paste-login': pasteLogin,
    'open-setup': () => { S.view = 'setup'; render(); },
    'refresh-login': refreshLogin,
    'course-open': (d) => courseOpen(d.slug),
    'course-download': (d) => courseDownload(d.slug),
    'course-remove': (d) => courseRemove(d.slug),
    'lesson-select': (d) => lessonSelect(d.id),
    'lesson-complete': (d) => lessonComplete(d.id),
    'reader-back': () => { S.reader = null; S.view = 'courses'; render(); },
    'bank-open': (d) => bankOpen(d.id),
    'bank-download': (d) => bankDownload(d.id),
    'bank-remove': (d) => bankRemove(d.id),
    'quiz-submit': quizSubmit,
    'quiz-back': async () => { S.quiz = null; S.view = 'banks'; await reloadOffline(); render(); },
    'library-download': (d) => libraryDownload(d.id),
    'library-remove': (d) => libraryRemove(d.id),
    'library-open': (d) => libraryOpen(d.id),
    'plugin-download': (d) => pluginDownload(d.id),
    'plugin-remove': (d) => pluginRemove(d.id),
    'plugin-open': (d) => pluginOpen(d.plugin, d.page),
    'game-start-crossword': startCrossword,
    'game-check-crossword': checkCrossword,
    'game-start-match': startMatch,
    'game-back': () => { S.game = null; render(); },
    'match-pick': (d) => matchPick(d.side, d.id),
    'note-new': noteNew,
    'note-edit': (d) => noteEdit(d.key),
    'note-save': noteSave,
    'note-cancel': () => { S.noteDraft = null; render(); },
    'todo-add': todoAdd,
    'todo-list-add': todoListAdd,
    'todo-delete': (d) => todoDelete(d.id),
    'todo-filter': (d) => { S.todoFilter = d.list; render(); },
    'checkin-do': doCheckin,
    'open-settings': openSettings,
    'close-modal': () => { S.modal = null; renderModal(); },
    'settings-save': settingsSave,
    'settings-test': settingsTest,
    'settings-official': () => {
      const input = $('#xy-settings-url');
      if (input) input.value = (S.state && S.state.official_url) || ('https://' + OFFICIAL_HOST);
    },
    'logout': logout,
  };

  document.addEventListener('click', (event) => {
    const target = event.target.closest('[data-act]');
    if (!target) return;
    const act = target.getAttribute('data-act');
    if (act === 'close-modal' && !target.hasAttribute('data-modal-body') && event.target.closest('[data-modal-body]')) return;
    const handler = ACTIONS[act];
    if (!handler) return;
    event.preventDefault();
    const data = {};
    for (const attr of Array.from(target.attributes)) {
      if (attr.name.indexOf('data-') === 0) data[attr.name.slice(5).replace(/-([a-z])/g, (m, c) => c.toUpperCase())] = attr.value;
    }
    try {
      const result = handler(data);
      if (result && typeof result.catch === 'function') result.catch((err) => toast(err.message || String(err), 'error'));
    } catch (err) { toast(err.message || String(err), 'error'); }
  });

  document.addEventListener('change', (event) => {
    const target = event.target;
    if (!target || !target.getAttribute) return;
    if (target.getAttribute('data-change') === 'todo-toggle') {
      todoToggle(target.getAttribute('data-id'), target.checked);
    }
  });

  // 回车提交：待办
  document.addEventListener('keydown', (event) => {
    if (event.key !== 'Enter') return;
    const target = event.target;
    if (!target || !target.id) return;
    if (target.id === 'xy-todo-title') { event.preventDefault(); todoAdd(); }
    if (target.id === 'xy-note-key') { event.preventDefault(); }
    if (target.id === 'xy-secret-input') { event.preventDefault(); pasteLogin(); }
  });

  window.XueYuan = { refresh: refresh };

  // ---- 启动 ----------------------------------------------------------------

  function waitForApi() {
    return new Promise((resolve) => {
      const check = () => {
        if (api() && typeof window.pywebview.api.get_state === 'function') resolve();
        else setTimeout(check, 60);
      };
      check();
    });
  }

  async function boot() {
    await waitForApi();
    try {
      const payload = await call('get_offline_state');
      S.ready = true;
      applyPayload(payload);
      const state = S.state || {};
      if (!state.configured) S.view = 'setup';
      else if (!state.logged_in) S.view = 'login';
      else S.view = 'portal';
      render();
      if (state.logged_in) {
        openPortal();
      }
    } catch (err) {
      S.ready = true;
      render();
      toast(err.message || String(err), 'error');
    }
  }

  // 主窗口、深链接登录后由桥接脚本调这里刷新状态或切到学院页
  window.XueYuan = {
    refresh: async function () { await refresh(); },
    openSite: function () { return openPortal(); },
    portal: function () { return openPortal(); },
  };

  if (document.readyState === 'loading') document.addEventListener('DOMContentLoaded', boot);
  else boot();
})();
