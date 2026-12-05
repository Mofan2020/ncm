#!/usr/bin/env node
/**
 * The update download progress has to arrive on the progress bar.
 *
 * The callback the backend pushes into is easy to mis-wire: it carries
 * ``{received, total, speed}``, and handing that to the *message* renderer
 * puts the string "[object Object]" into the status line and leaves the bar
 * at zero. That is exactly what shipped once.
 *
 * The functions come out of the **real** ``app.js``: a mock of the progress
 * bar would prove nothing about the progress bar.
 *
 * Run:  node scripts/check-update-progress.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
// 源码可以指向另一份，好让这条检查能被「故意改坏」验一遍。
const appPath = process.env.NCM_APP_JS
    ? path.resolve(process.env.NCM_APP_JS)
    : path.join(root, 'src', 'gui', 'assets', 'app.js');
const app = fs.readFileSync(appPath, 'utf8');

/** Pull a function out of the source, braces balanced. */
function extract(name) {
    const asyncStart = app.indexOf(`async function ${name}(`);
    const plainStart = app.indexOf(`function ${name}(`);
    const start = asyncStart >= 0 ? asyncStart : plainStart;
    if (start < 0) throw new Error(`${name} is not in app.js`);
    let depth = 0;
    let seen = false;
    for (let i = app.indexOf('{', start); i < app.length; i += 1) {
        const ch = app[i];
        if (ch === '{') { depth += 1; seen = true; }
        else if (ch === '}') {
            depth -= 1;
            if (seen && depth === 0) return app.slice(start, i + 1);
        }
    }
    throw new Error(`the end of ${name} was not found`);
}

/* ------------------------------------------------------------------- DOM */

class FakeElement {
    constructor(id) {
        this.id = id;
        this.hidden = false;
        this.disabled = false;
        // 真 DOM 的 textContent 赋值会把任何值**转成字符串**——所以
        // 把对象塞进去，用户看到的是 "[object Object]"。假 DOM 也得照做，
        // 不然这条检查测不到那个毛病。
        this._text = '';
        this.innerHTML = '';
        this.style = {};
        this.dataset = {};
        this.children = [];
        this.classList = { add() {}, remove() {}, toggle() {}, contains: () => false };
    }
    get textContent() { return this._text; }
    set textContent(value) { this._text = String(value ?? ''); }
    appendChild(node) { this.children.push(node); return node; }
    removeChild() {}
    querySelector() { return null; }
    querySelectorAll() { return []; }
    setAttribute() {}
    removeAttribute() {}
    addEventListener() {}
}

const elements = new Map();
const document = {
    getElementById(id) {
        if (!elements.has(id)) elements.set(id, new FakeElement(id));
        return elements.get(id);
    },
    createElement(tag) { return new FakeElement(tag); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
};

const sandbox = {
    document,
    console,
    window: {},
    Math, JSON, Number, String, Boolean, Object, Array,
    setTimeout, clearTimeout,
    // 更新面板的状态：正在下载，进度条应该亮着。
    appUpdate: {
        stage: 'downloading',
        busy: true,
        notes: 'release notes',
        assetUrl: 'https://example.test/x.zip',
    },
};
vm.createContext(sandbox);
vm.runInContext([
    extract('formatBytes'),
    extract('formatUpdateSpeed'),
    extract('renderUpdateProgress'),
    extract('renderAppUpdate'),
    extract('onAppUpdateProgress'),
    'globalThis.__onAppUpdateProgress = onAppUpdateProgress;',
    'globalThis.__renderUpdateProgress = renderUpdateProgress;',
].join('\n'), sandbox, { filename: appPath });

const onProgress = sandbox.__onAppUpdateProgress;
const renderProgress = sandbox.__renderUpdateProgress;

/* ----------------------------------------------------------------- tests */

const results = {};
function check(name, value) {
    results[name] = value === true;
}

// --- 一次正常的进度回调 ---------------------------------------------------
const bar = document.getElementById('update-progress');
const fill = document.getElementById('update-progress-bar');
const text = document.getElementById('update-progress-text');
const status = document.getElementById('update-status');
status.textContent = '正在下载更新';

onProgress({ received: 5 * 1024 * 1024, total: 10 * 1024 * 1024,
             speed: 1024 * 1024 });

check('the progress text is a string, not an object',
    typeof text.textContent === 'string');
check('the progress text is not "[object Object]"',
    !text.textContent.includes('[object Object]'));
check('the status line is not "[object Object]"',
    !status.textContent.includes('[object Object]'));
check('the progress text carries the percentage',
    text.textContent.includes('50%'));
check('the progress text carries how much has arrived',
    text.textContent.includes('5.0 MB'));
check('the progress text carries the speed',
    text.textContent.includes('1.0 MB/s'));
check('the bar is on screen', bar.hidden === false);
check('the bar is filled to half way',
    String(fill.style.width) === '50.0%');
check('the status line is not overwritten with the payload',
    status.textContent === '正在下载更新');
check('the stage is "downloading"', sandbox.appUpdate.stage === 'downloading');

// --- 服务端没给总长度：只知道下了多少 --------------------------------------
onProgress({ received: 2 * 1024 * 1024, total: 0, percent: 12.5 });
check('an unknown total still shows a percentage',
    text.textContent.includes('12.5%'));
check('an unknown total does not print "NaN"',
    !text.textContent.includes('NaN'));

// --- 清空 ----------------------------------------------------------------
renderProgress(null);
check('clearing hides the bar', bar.hidden === true);
check('clearing puts the bar back to zero', String(fill.style.width) === '0%');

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
