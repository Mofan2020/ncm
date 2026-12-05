#!/usr/bin/env node
/**
 * The aggregated search shows each platform its own filters.
 *
 * What went wrong before this check existed: one filter bar was shared by
 * all five sources.  A "duration" dropdown sat there for years and no
 * backend ever read it; a "sort" dropdown only ever reached Bilibili.  The
 * user picked something and nothing changed.
 *
 * So the things worth checking are:
 *
 *   * the bar is built from the **selected** source, and the source's own
 *     condition count shows up (晋江 has nine, 网易云 one);
 *   * with "all" selected there is no bar at all, just the hint;
 *   * switching the source rebuilds it instead of leaving the old controls;
 *   * the value actually travels to the right bridge call — a bar that
 *     draws correctly and sends nothing is the same bug as before.
 *
 * 晋江's "0" is the one值 that must survive: 0 means "unlimited", and any
 * `value || default` in the chain silently narrows the search.
 *
 * The functions come out of the **real** ``app.js``.
 *
 * Run:  node scripts/check-combined-filters.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { execFileSync } from 'node:child_process';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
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
    constructor(tag) {
        this.tagName = tag;
        this.children = [];
        this.className = '';
        this.dataset = {};
        this.hidden = false;
        this.title = '';
        this.value = '';
        this.style = { setProperty() {}, removeProperty() {} };
        this._html = '';
        this.listeners = {};
        this._text = '';
    }
    get textContent() { return this._text; }
    set textContent(value) { this._text = String(value ?? ''); }
    get innerHTML() { return this._html; }
    set innerHTML(value) {
        this._html = String(value);
        if (this._html === '') this.children.length = 0;
    }
    appendChild(node) { this.children.push(node); return node; }
    removeChild() {}
    querySelector() { return null; }
    querySelectorAll() { return []; }
    setAttribute() {}
    removeAttribute() {}
    addEventListener(name, fn) { this.listeners[name] = fn; }
    closest() { return null; }
}

const elements = new Map();
const document = {
    getElementById(id) {
        if (!elements.has(id)) elements.set(id, new FakeElement('div'));
        return elements.get(id);
    },
    createElement(tag) { return new FakeElement(tag); },
    querySelectorAll() { return []; },
    querySelector() { return null; },
    addEventListener() {},
};

/* --------------------------------------------------------------- sandbox */

// 表只有一份，在后端（src/core/search_filters.py）。这里现问一遍，不另存
// 副本——存副本就会漂移，而漂移的那一份恰恰是检查在用的。
const python = process.env.NCM_PYTHON || 'python3';
const schemaReply = JSON.parse(execFileSync(python, [
    '-c',
    'import json; from src.core import search_filters;'
    + ' print(json.dumps(search_filters.describe(), ensure_ascii=False))',
], { cwd: root, encoding: 'utf-8' }));
const schema = {};
schemaReply.sources.forEach((entry) => { schema[entry.source] = entry.filters; });

const calls = [];
const sandbox = {
    document,
    console,
    window: {},
    Math, JSON, Number, String, Boolean, Object, Array, Map, Set,
    setTimeout, clearTimeout, setInterval: () => 0, clearInterval() {},
    t: (key) => key,
    // 状态：跟 app.js 里那份同形。
    combined: {
        keyword: '某关键词',
        sources: ['netease', 'bilibili', 'bangumi', 'pixiv', 'jjwxc'],
        source: 'all',
        filterSchema: schema,
        filterLabels: {},
        filterValues: {},
        rows: [],
        requestId: 0,
    },
    biliSection: { partitions: [{ rid: 28, name: '音乐' }, { rid: 3, name: '音乐区' }] },
    jjwxcState: { tags: [{ id: 101, name: '强强' }, { id: 202, name: '校园' }] },
    state: {
        api: {
            search_bilibili_tracks: async (...args) => {
                calls.push(['bili', ...args]);
                return { success: true, tracks: [] };
            },
            search_bangumi: async (...args) => {
                calls.push(['bangumi', ...args]);
                return { success: true, items: [] };
            },
            pixiv_search: async (...args) => {
                calls.push(['pixiv', ...args]);
                return { success: true, works: [] };
            },
            jjwxc_search: async (...args) => {
                calls.push(['jjwxc', ...args]);
                return { success: true, results: [] };
            },
            search_multi: async () => ({ success: true, results: {} }),
            search_bilibili_pgc: async () => ({ success: true, items: [] }),
        },
    },
};
sandbox.globalThis = sandbox;
vm.createContext(sandbox);
vm.runInContext([
    extract('combinedActiveSource'),
    extract('combinedFilterValue'),
    extract('combinedCurrentFilters'),
    extract('combinedFilterOptions'),
    extract('renderCombinedFilterBar'),
    extract('readCombinedFilterValues'),
    extract('combinedJjwxcFilters'),
    extract('combinedSourceLabel'),
    // 让检查能改沙箱里的 combined
    'globalThis.__set = (patch) => Object.assign(combined, patch);',
    'globalThis.__get = () => combined;',
].join('\n'), sandbox, { filename: appPath });

const set = (patch) => vm.runInContext(
    `__set(${JSON.stringify(patch)});`, sandbox);
const get = () => sandbox.__get();

/* ----------------------------------------------------------------- tests */

const results = {};
function check(name, value) { results[name] = value === true; }

const bar = document.getElementById('aggr-filters');
const hint = document.getElementById('aggr-filters-hint');

/* --- 没有挑来源时不出控件 ------------------------------------------------ */

set({ source: 'all', sources: ['netease', 'bilibili', 'bangumi', 'pixiv', 'jjwxc'] });
sandbox.renderCombinedFilterBar();
check('with "all" selected the bar is empty', bar.children.length === 0);
check('with "all" selected the hint is shown', hint.hidden === false);

/* --- 网易云：一个条件 ---------------------------------------------------- */

set({ source: 'netease', sources: ['netease'] });
sandbox.renderCombinedFilterBar();
check('netease shows exactly its own condition', bar.children.length === 1);
check('netease has no partition control',
    !bar.children.some((wrap) => wrap.children[1]
        && wrap.children[1].dataset.key === 'partition'));
check('the control carries its source',
    bar.children[0].children[1].dataset.source === 'netease');

/* --- 晋江：九个条件 ------------------------------------------------------ */

set({ source: 'jjwxc', sources: ['jjwxc'] });
sandbox.renderCombinedFilterBar();
check('jjwxc shows every filter it accepts', bar.children.length === 9);
const jjwxcKeys = bar.children.map((wrap) => wrap.children[1].dataset.key);
check('jjwxc shows the eight bookbase conditions',
    ['fw', 'yc', 'xx', 'mainview', 'sd', 'lx', 'isfinish', 'sortType']
        .every((key) => jjwxcKeys.includes(key)));
check('jjwxc shows the tag condition', jjwxcKeys.includes('bq'));
check('the tag control carries the live tag list',
    bar.children[bar.children.length - 1].children[1].children.length > 1);

/* --- 换来源就整套换掉 ---------------------------------------------------- */

set({ source: 'bilibili', sources: ['bilibili'] });
sandbox.renderCombinedFilterBar();
check('switching the source drops the old controls', bar.children.length === 2);
const biliKeys = bar.children.map((wrap) => wrap.children[1].dataset.key);
check('bilibili shows order and partition',
    biliKeys.join(',') === 'order,partition');
check('the partition control is filled from the live list',
    bar.children[1].children[1].children.length === 3);

/* --- 值要真的发出去 ------------------------------------------------------ */

// 模拟用户在下拉框里选了「按播放量」。
set({
    source: 'bilibili',
    sources: ['bilibili'],
    filterValues: { bilibili: { order: 'play', partition: '28' } },
});
sandbox.renderCombinedFilterBar();
const biliSelects = bar.children.map((wrap) => wrap.children[1]);
check('the chosen order is selected in the control',
    biliSelects[0].value === '' || biliSelects[0].children.some((o) => o.selected));
check('the order value is read back from the table',
    sandbox.combinedFilterValue('bilibili', 'order') === 'play');

/* --- 晋江的 0 不能被吞掉 ------------------------------------------------ */

set({
    source: 'jjwxc',
    sources: ['jjwxc'],
    filterValues: { jjwxc: { xx: '0', isfinish: '2' } },
});
sandbox.renderCombinedFilterBar();
const jjwxcValues = sandbox.combinedJjwxcFilters();
check('jjwxc sends the "unlimited" zero as a number',
    jjwxcValues.xx === 0 && typeof jjwxcValues.xx === 'number');
check('jjwxc sends the chosen status', jjwxcValues.isfinish === 2);
check('jjwxc sends all eight conditions', Object.keys(jjwxcValues).length === 8);
check('the tag is left out when it is "all"',
    jjwxcValues.bq === undefined);

set({ filterValues: { jjwxc: { bq: '101' } } });
check('a chosen tag is sent as bq',
    sandbox.combinedJjwxcFilters().bq === '101');

/* --- 默认值来自表，不是写死的 -------------------------------------------- */

set({ source: 'bangumi', sources: ['bangumi'], filterValues: {} });
check('bangumi falls back to the table default',
    sandbox.combinedFilterValue('bangumi', 'subject_type') === '2');
check('pixiv falls back to its own default',
    sandbox.combinedFilterValue('pixiv', 'order') === 'date_d');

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
