#!/usr/bin/env node
/**
 * The reader window's own two buttons: the background one and the close one.
 *
 * Both shipped dead:
 *
 *   * the background was written onto `#jr-reader` while the colour is
 *     painted by `.jr-root` — CSS variables only inherit downwards, so the
 *     variable never reached the element that draws the background;
 *   * the close button relied on `window.close()`, which does nothing in a
 *     pywebview window (that API only closes a browser popup that has an
 *     opener). The window is created by the backend, so the backend has to
 *     close it.
 *
 * The code comes out of the **real** ``jjwxc-reader-window.js``.
 *
 * Run:  node scripts/check-jjwxc-reader-window.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
// 源码可以指向另一份，好让这条检查能被「故意改坏」验一遍。
const sourcePath = process.env.NCM_READER_JS
    ? path.resolve(process.env.NCM_READER_JS)
    : path.join(root, 'src', 'gui', 'assets', 'jjwxc-reader-window.js');
const source = fs.readFileSync(sourcePath, 'utf8');

/* ------------------------------------------------------------------- DOM */

class FakeElement {
    constructor(id) {
        this.id = id;
        this.hidden = false;
        this.textContent = '';
        this.innerHTML = '';
        this.children = [];
        this.style = { setProperty() {}, removeProperty() {} };
        this.dataset = {};
        this.listeners = {};
        this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
    }
    appendChild(node) { this.children.push(node); return node; }
    removeChild() {}
    querySelector() { return null; }
    querySelectorAll() { return []; }
    setAttribute() {}
    removeAttribute() {}
    addEventListener(name, handler) { this.listeners[name] = handler; }
}

const elements = new Map();
const document = {
    readyState: 'complete',
    getElementById(id) {
        if (!elements.has(id)) elements.set(id, new FakeElement(id));
        return elements.get(id);
    },
    createElement(tag) { return new FakeElement(tag); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
};

/* ------------------------------------------------------------------- API */

const calls = [];
const api = {
    get_settings: async () => ({ jjwxc: { reader_background: 'light', reader_font_size: 18 } }),
    get_translations: async () => ({ 'common.close': 'Close', 'jjwxc.reader_theme': 'Background' }),
    jjwxc_detail: async () => ({ title: '某书', author: '某人', chapters: [
        { chapter_id: '45', index: 1, title: '第一章', is_vip: false },
    ] }),
    jjwxc_progress: async () => ({ progress: null }),
    jjwxc_chapter: async () => ({ chapter_id: '45', title: '第一章', content: '正文。', is_vip: false }),
    jjwxc_record_reading: async () => ({ success: true }),
    jjwxc_set_progress: async () => ({ progress: null }),
    update_settings: async (category, values) => {
        calls.push(['update_settings', category, values]);
        return { success: true };
    },
    jjwxc_close_reader: async (token) => {
        calls.push(['jjwxc_close_reader', token]);
        return { success: true, closed: true };
    },
};

/* ------------------------------------------------------- the reader module */

const appliedSettings = [];
const sandbox = {
    document,
    console,
    window: {
        location: { search: '?novel=123&chapter=45&w=tok123' },
        pywebview: { api },
        close() { calls.push(['window.close']); },
        JjwxcReader: {
            applySettings(container, settings) {
                appliedSettings.push({ container, settings });
            },
            render(container, payload) {
                calls.push(['render', container.id, payload]);
            },
            readPercent: () => 0,
            scrollToPercent() {},
        },
    },
    Math, JSON, Number, String, Boolean, Object, Array,
    setTimeout: (fn) => { fn(); return 0; },
    clearTimeout() {},
    setInterval: () => 0,
    clearInterval() {},
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext(source, sandbox, { filename: sourcePath });

/* ----------------------------------------------------------------- tests */

const results = {};
function check(name, value) {
    results[name] = value === true;
}

// boot() 是异步的：等它跑完（假定时器是同步的，这里再让出一次）。
await new Promise((resolve) => setTimeout(resolve, 0));
await new Promise((resolve) => setTimeout(resolve, 0));

const closeBtn = document.getElementById('jr-close');
const themeBtn = document.getElementById('jr-theme');
const fontUp = document.getElementById('jr-font-up');

check('the window booted and bound its buttons',
    !!(closeBtn.listeners.click && themeBtn.listeners.click));

/* --- 背景按钮 ------------------------------------------------------------ */

appliedSettings.length = 0;
const beforeBackground = (calls.filter((c) => c[0] === 'update_settings').length);
themeBtn.listeners.click();

const themeApply = appliedSettings[appliedSettings.length - 1];
check('the background button applies the settings', !!themeApply);
check('the background is written onto the root element, not the text box',
    themeApply && themeApply.container.id === 'jr-root');
check('the background actually changed',
    themeApply && themeApply.settings.reader_background === 'dark');
const themeSaves = calls.filter((c) => c[0] === 'update_settings')
    .slice(beforeBackground);
check('the new background is saved',
    themeSaves.length === 1
    && themeSaves[0][1] === 'jjwxc'
    && themeSaves[0][2].reader_background === 'dark');

/* --- 字号按钮（同一个落点）---------------------------------------------- */

appliedSettings.length = 0;
fontUp.listeners.click();
const fontApply = appliedSettings[appliedSettings.length - 1];
check('the font size is written onto the root element too',
    fontApply && fontApply.container.id === 'jr-root');
check('the font size went up',
    fontApply && fontApply.settings.reader_font_size === 19);

/* --- 关闭按钮 ------------------------------------------------------------ */

calls.length = 0;
closeBtn.listeners.click();
await new Promise((resolve) => setTimeout(resolve, 0));
await new Promise((resolve) => setTimeout(resolve, 0));

const closeCall = calls.find((c) => c[0] === 'jjwxc_close_reader');
check('the close button asks the backend to close the window', !!closeCall);
check('the close request carries the window token',
    closeCall && closeCall[1] === 'tok123');
check('the close button does not rely on window.close() alone',
    calls.some((c) => c[0] === 'jjwxc_close_reader'));

/* ----------------------------------------------------------------- report */

let failed = 0;
for (const [name, ok] of Object.entries(results)) {
    console.log(`${ok ? '[PASS]' : '[FAIL]'} ${name}`);
    if (!ok) failed += 1;
}
if (failed) {
    console.error(`\n${failed} check(s) failed`);
    process.exit(1);
}
console.log('\nall checks passed');
