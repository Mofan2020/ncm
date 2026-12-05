#!/usr/bin/env node
/**
 * The inline reader has to remember where the reader stopped.
 *
 * Two things went wrong before this check existed:
 *
 *   * the progress was saved under the **novel id** instead of the chapter
 *     id, so every chapter's progress landed on a book called after the
 *     novel id and the real chapter never had one;
 *   * the text was drawn outside the scrolling box, so the ratio was read
 *     off the wrong element and always came out as zero.
 *
 * The functions come out of the **real** ``jjwxc.js``: a mock of the
 * reader would prove nothing about the reader.
 *
 * Run:  node scripts/check-jjwxc-page.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const appPath = path.join(root, 'src', 'gui', 'assets', 'app.js');
const app = fs.readFileSync(appPath, 'utf8');
// 源码可以指向另一份，好让这条检查能被「故意改坏」验一遍。
const pagePath = process.env.NCM_JJWXC_JS
    ? path.resolve(process.env.NCM_JJWXC_JS)
    : path.join(root, 'src', 'gui', 'assets', 'jjwxc.js');
const page = fs.readFileSync(pagePath, 'utf8');

/** Pull a function out of the source, braces balanced. */
function extract(source, name) {
    const asyncStart = source.indexOf(`async function ${name}(`);
    const plainStart = source.indexOf(`function ${name}(`);
    const start = asyncStart >= 0 ? asyncStart : plainStart;
    if (start < 0) throw new Error(`${name} is not in the file`);
    let depth = 0;
    let seen = false;
    for (let i = source.indexOf('{', start); i < source.length; i += 1) {
        const ch = source[i];
        if (ch === '{') { depth += 1; seen = true; }
        else if (ch === '}') {
            depth -= 1;
            if (seen && depth === 0) return source.slice(start, i + 1);
        }
    }
    throw new Error(`the end of ${name} was not found`);
}

/** Pull an object method out of the source, braces balanced. */
function extractMethod(source, name) {
    // 定义的形状是 ``name(args) {``——只写 ``name(`` 会先撞上调用点。
    const match = new RegExp(
        `(?:async\\s+)?${name}\\s*\\([^)]*\\)\\s*\\{`).exec(source);
    if (!match) throw new Error(`${name} is not in the file`);
    const start = match.index;
    let depth = 0;
    let seen = false;
    for (let i = source.indexOf('{', start); i < source.length; i += 1) {
        const ch = source[i];
        if (ch === '{') { depth += 1; seen = true; }
        else if (ch === '}') {
            depth -= 1;
            if (seen && depth === 0) return source.slice(start, i + 1);
        }
    }
    throw new Error(`the end of ${name} was not found`);
}

/* ------------------------------------------------------------------- DOM */

class FakeClassList {
    add() {} remove() {} toggle() {}
    contains() { return false; }
}

class FakeElement {
    constructor(tag) {
        this.tagName = tag;
        this.children = [];
        this.className = '';
        this.textContent = '';
        // 真 DOM 里 ``innerHTML = ''`` 会删光子节点；假元素只存字符串的话，
        // 重画之后 children 里还堆着上一次的节点，断言读到的永远是第一次
        // 画的那行——测试「通过」，读的是旧东西。
        this._html = '';
        this.style = { setProperty() {}, removeProperty() {} };
        this.dataset = {};
        this.hidden = false;
        this.value = '';
        this.checked = false;
        this.scrollTop = 0;
        this.scrollHeight = 1200;
        this.clientHeight = 400;
        this.classList = new FakeClassList();
        this.listeners = {};
    }
    get innerHTML() { return this._html; }
    set innerHTML(value) {
        this._html = String(value);
        if (this._html === '') this.children.length = 0;
    }
    appendChild(node) { this.children.push(node); return node; }
    removeChild(node) { this.children = this.children.filter((c) => c !== node); }
    querySelector() { return null; }
    querySelectorAll() { return []; }
    setAttribute() {}
    removeAttribute() {}
    addEventListener(name, fn) { this.listeners[name] = fn; }
    removeEventListener() {}
}

const elements = new Map();
const document = {
    getElementById(id) {
        if (!elements.has(id)) elements.set(id, new FakeElement('div'));
        return elements.get(id);
    },
    createElement(tag) { return new FakeElement(tag); },
    querySelector() { return null; },
    querySelectorAll() { return []; },
    addEventListener() {},
    removeEventListener() {},
};

const calls = [];
const intervals = [];
const cleared = [];
/** 假 t() 用的文案表（抄自 zh_cn.json 里这几条）。 */
const templates = {
    'jjwxc.download_status_pending': '排队中',
    'jjwxc.download_status_running': '正在下载第 {index} / {total} 章',
    'jjwxc.download_status_done': '下载完成，共 {count} 章（跳过 {skipped} 章 VIP）',
    'jjwxc.download_status_failed': '下载失败',
    'jjwxc.download_status_cancelled': '已停止',
    'jjwxc.download_queued': '已加入下载队列。',
    'jjwxc.download_cancelled': '下载已停止。',
};

/** jjwxc_download_queue 下次答什么。检查里会改它。 */
let queueReply = { tasks: [], pending: 0, running: 0, done: 0,
                   failed: 0, cancelled: 0 };
const sandbox = {
    document,
    console,
    window: {},
    Math, JSON, Number, String, Boolean, Object, Array,
    setTimeout, clearTimeout,
    // 轮询用的定时器：记下来，检查里要看它有没有被开起来、有没有停掉。
    setInterval: (fn, ms) => { intervals.push({ fn, ms }); return intervals.length; },
    clearInterval: (id) => { cleared.push(id); },
    // 真 t() 先查表再把 {index} 这类占位符换掉；这里照着做，才看得出
    // 进度文案到底带没带上「第几章」。表里的几条抄自 zh_cn.json。
    t: (key, params) => {
        let text = templates[key] !== undefined ? templates[key] : String(key);
        if (params) {
            for (const [name, value] of Object.entries(params)) {
                text = text.split('{' + name + '}').join(String(value));
            }
        }
        return text;
    },
    state: {
        api: {
            jjwxc_set_progress: async (...args) => {
                calls.push(['set_progress', ...args]);
                return { success: true };
            },
            jjwxc_record_reading: async () => ({ success: true }),
            jjwxc_download: async (...args) => {
                calls.push(['download', ...args]);
                return { success: true, id: 0, title: '某书' };
            },
            jjwxc_download_queue: async () => {
                calls.push(['queue']);
                return queueReply;
            },
            jjwxc_cancel_download_queue: async () => {
                calls.push(['cancel']);
                return { success: true, stopped: 1 };
            },
            jjwxc_clear_download_queue: async () => {
                calls.push(['clear']);
                return { success: true, removed: 1 };
            },
        },
        settings: {},
    },
    jjwxcState: {
        detail: { novel_id: '123', title: '某书', author: '某人', cover: 'c.jpg' },
        reading: { novelId: '123', chapterId: '45', title: '第一章', index: 1 },
        readerSettings: {},
    },
};
// 页面用的是 window.JjwxcReader。
sandbox.window.JjwxcReader = {
    readPercent: () => 0.42,
    applySettings() {},
    render() {},
};
vm.createContext(sandbox);
vm.runInContext(
    extract(page, 'jjwxcEl') + '\n'
    + extract(page, 'jjwxcApi') + '\n'
    + extract(page, 'jjwxcToast') + '\n'
    + page.replace(/^'use strict';/m, ''),
    sandbox, { filename: pagePath });
const JjwxcUI = sandbox.window.JjwxcUI;

// 页面自己声明了 jjwxcState（const，是上下文里的词法绑定，不是沙箱的属性），
// 所以要在这个上下文里改它。
function setPageState(patch) {
    const assignments = Object.entries(patch)
        .map(([key, value]) => `jjwxcState.${key} = ${JSON.stringify(value)};`)
        .join('\n');
    vm.runInContext(assignments, sandbox, { filename: pagePath });
}

/* ----------------------------------------------------------------- tests */

const results = {};
function check(name, value) {
    results[name] = value === true;
}

check('the page exposes its interface', typeof JjwxcUI === 'object');

/* --- the progress goes to the chapter, not to the novel -------------------- */

setPageState({
    detail: { novel_id: '123', title: '某书', author: '某人', cover: 'c.jpg' },
    reading: { novelId: '123', chapterId: '45', title: '第一章', index: 1 },
});
JjwxcUI.saveProgress();
const saved = calls.find((call) => call[0] === 'set_progress');
check('the progress is saved', !!saved);
check('the progress is saved under the novel id',
    saved && saved[1] === '123');
check('the progress is saved under the chapter id, not the novel id',
    saved && saved[2] === '45');
check('the progress carries the reading ratio',
    saved && Math.abs(saved[3] - 0.42) < 0.001);
check('the progress carries the book title',
    saved && saved[4] && saved[4].title === '某书');
check('the progress carries the chapter title',
    saved && saved[4] && saved[4].chapter_title === '第一章');

/* --- nothing is saved when no chapter is open ---------------------------- */

calls.length = 0;
setPageState({ reading: null });
JjwxcUI.saveProgress();
check('nothing is saved when no chapter is open',
    calls.length === 0);

/* --- the text goes into the scrolling box -------------------------------- */

const readerSource = extractMethod(page, 'readInline');
check('the text is drawn into the scrolling box',
    readerSource.includes('render(scroller || panel'));
check('the text is not drawn into the panel itself',
    !readerSource.includes('render(panel,'));

// The reader reads the ratio off the panel, which holds the scroller: the
// shared renderer looks for [data-jjwxc-scroller] inside the container.
check('the ratio is read off the panel that holds the scroller',
    readerSource.includes('applySettings(panel,'));

// The scroll handler has to exist, or the progress is never written while
// reading.
check('the reader binds the scroll handler',
    typeof JjwxcUI.bindReaderScroll === 'function');

/* --- the download is queued, not run inline ------------------------------ */

// 下载是后台线程在跑：点「下载」只排队，然后界面一秒问一次队列状态。
// 同步下的话，一本几十章的书会让界面空好几分钟，用户既看不到进度也停不掉。
calls.length = 0;
setPageState({ detail: { novel_id: '123', title: '某书', author: '某人' } });
const box = document.getElementById('jjwxc-download-queue');
const list = document.getElementById('jjwxc-download-list');
queueReply = {
    tasks: [{ id: 0, novel_id: '123', title: '某书', status: 'running',
              index: 3, total: 68, chapters: 0, skipped_vip: 0 }],
    pending: 0, running: 1, done: 0, failed: 0, cancelled: 0,
};
await JjwxcUI.download();
check('clicking download enqueues the book',
    calls.some((call) => call[0] === 'download' && call[1] === '123'));
check('the queue is read right after enqueuing',
    calls.some((call) => call[0] === 'queue'));
check('the queue panel is shown while a download runs', box.hidden === false);
check('the queue shows one row per book', list.children.length === 1);

// 没有那一行也照样往下走，让它报一条有名字的失败，而不是崩在 undefined 上。
const rowOf = (index) => (list.children[index] || { children: [] });
const statusOf = (index) => (rowOf(index).children[1] || { textContent: '',
                                                           className: '' });
const runningText = statusOf(0);
check('a running download says which chapter it is on',
    String(runningText.textContent).includes('3')
    && String(runningText.textContent).includes('68'));
check('a running download is marked running',
    String(runningText.className).includes('is-running'));

/* --- polling stops when nothing is left to do ---------------------------- */

intervals.length = 0;
cleared.length = 0;
// 上一次 refresh 已经起了一个轮询，先把它清掉，才能测「忙的时候会不会
// 再起一个」。
vm.runInContext('jjwxcState.downloadTimer = null;', sandbox, { filename: pagePath });
await JjwxcUI.refreshDownloadQueue();
check('a busy queue starts a poller', intervals.length === 1);
check('the poller runs once a second', intervals[0] && intervals[0].ms === 1000);

queueReply = {
    tasks: [{ id: 0, novel_id: '123', title: '某书', status: 'done',
              index: 68, total: 68, chapters: 23, skipped_vip: 45 }],
    pending: 0, running: 0, done: 1, failed: 0, cancelled: 0,
};
await JjwxcUI.refreshDownloadQueue();
check('an idle queue stops the poller', cleared.length >= 1);

const doneText = statusOf(0);
check('a finished download says how many chapters it wrote',
    String(doneText.textContent).includes('23'));
check('a finished download says how many VIP chapters were skipped',
    String(doneText.textContent).includes('45'));
check('a finished download is marked done',
    String(doneText.className).includes('is-done'));

/* --- cancelling and clearing -------------------------------------------- */

calls.length = 0;
await JjwxcUI.cancelDownloadQueue();
check('the stop button asks the backend to stop',
    calls.some((call) => call[0] === 'cancel'));

calls.length = 0;
await JjwxcUI.clearDownloadQueue();
check('clearing asks the backend to drop the finished tasks',
    calls.some((call) => call[0] === 'clear'));

/* --- an empty queue hides the panel ------------------------------------- */

queueReply = { tasks: [], pending: 0, running: 0, done: 0, failed: 0,
               cancelled: 0 };
await JjwxcUI.refreshDownloadQueue();
check('an empty queue hides the panel', box.hidden === true);
check('an empty queue drops the old rows', list.children.length === 0);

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
