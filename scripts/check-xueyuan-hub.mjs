// Micro Xueyuan 守卫：
// 1) 客户端 hub 只保留连接/登录/跳转，旧版离线资料库页面不能再出现；
// 2) 在线先进学园站点，断网才回落本地专用代码，登录失效不能回落离线页；
// 3) 专用代码通过注入样式和脚本挂到学园页面。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const assets = path.join(root, 'src', 'gui', 'assets');
const html = fs.readFileSync(path.join(assets, 'xueyuan.html'), 'utf8');
const source = fs.readFileSync(path.join(assets, 'xueyuan.js'), 'utf8');
const bridge = fs.readFileSync(path.join(root, 'src', 'gui', 'xueyuan_bridge.py'), 'utf8');

// 旧版离线资料库页面必须从客户端 hub 里彻底消失
assert.ok(!html.includes('id="xy-nav"'), 'hub should not have the old offline sidebar');
assert.ok(!html.includes('id="xy-site-frame"'), 'hub should not embed an iframe');
assert.ok(!html.includes('vendor/markdown-it.min.js'), 'hub should not load markdown vendor');
assert.ok(!html.includes('vendor/katex/katex.min.css'), 'hub should not load katex vendor');
for (const oldView of ['viewOverview', 'viewCourses', 'viewBanks', 'viewReader', 'viewLibrary']) {
    assert.ok(!source.includes(`function ${oldView}`), `old offline view ${oldView} should be gone`);
}
for (const oldAct of ['course-download', 'bank-download', 'library-download', 'game-start-crossword', 'todo-add']) {
    assert.ok(!source.includes(`'${oldAct}'`), `old offline action ${oldAct} should be gone`);
}
assert.ok(!source.includes('离线资料库</h3>'), 'hub should not render the old offline library card');
assert.ok(!source.includes('离线专用代码'), 'hub UI must not show the internal bundle label');

// 只留下连接、登录和跳转
assert.ok(html.includes('id="xy-content"'), 'hub needs the content root');
assert.ok(html.includes('id="xy-status"'), 'hub needs the status pill');
assert.ok(html.includes('src="xueyuan.js"'), 'hub should load xueyuan.js');
assert.ok(source.includes('navigate_portal'), 'hub should ask the bridge to navigate');
assert.ok(source.includes('function openPortal'), 'hub should have a portal redirect');
assert.ok(source.includes('data-act="open-portal"'), 'portal failure should offer retry');
assert.ok(source.includes('withTimeout('), 'portal call should time out instead of hanging');
assert.ok(source.includes('login_with_secret'), 'hub should still support login strings');
assert.ok(source.includes('open_external_url'), 'hub should still open browser login');
assert.ok(source.includes('window.XueYuan'), 'hub should expose refresh/openSite to the bridge');

// 跳转顺序：在线优先，登录失效不回落离线页
const portalBody = bridge.slice(bridge.indexOf('def portal_target'), bridge.indexOf('def _load_window'));
const siteIndex = portalBody.indexOf('self.site_enter_url()');
const offlineIndex = portalBody.indexOf('self.offline_bundle_url()');
assert.ok(siteIndex >= 0 && offlineIndex > siteIndex, 'portal_target must try the online site before offline fallback');
assert.ok(portalBody.includes('if site.get("need_login")'), 'auth failure must not fall back to the offline page');

// 注入链路关键字
for (const needle of ['__skycOfflineInjected', 'skyc-offline-style', 'window.__skycOfflineVendorBase', '_inject_loop']) {
    assert.ok(bridge.includes(needle), `bridge missing injection marker ${needle}`);
}

console.log('xueyuan hub checks passed');
