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
const pagePath = path.join(root, 'src', 'gui', 'assets', 'jjwxc.js');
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
        this.innerHTML = '';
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
const sandbox = {
    document,
    console,
    window: {},
    Math, JSON, Number, String, Boolean, Object, Array,
    setTimeout, clearTimeout,
    t: (key) => key,
    state: {
        api: {
            jjwxc_set_progress: async (...args) => {
                calls.push(['set_progress', ...args]);
                return { success: true };
            },
            jjwxc_record_reading: async () => ({ success: true }),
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
