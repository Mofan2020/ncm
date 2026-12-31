#!/usr/bin/env node
/** 首页分区隐藏：表单回填、读取与首页卡片显隐的真函数检查。
 *
 * app.js 里的 HOME_HIDEABLE_SECTIONS 和三个函数从源码里取出来跑；
 * 假 DOM 只提供 querySelectorAll 与 dataset，不模拟别的。
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath} from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const appPath = process.env.NCM_APP_JS
    ? path.resolve(process.env.NCM_APP_JS)
    : path.join(root, 'src', 'gui', 'assets', 'app.js');
const app = fs.readFileSync(appPath, 'utf8');
const indexHtml = fs.readFileSync(path.join(root, 'src', 'gui', 'assets', 'index.html'), 'utf8');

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

const constMatch = app.match(/const HOME_HIDEABLE_SECTIONS = \[[\s\S]*?\];/);
if (!constMatch) throw new Error('HOME_HIDEABLE_SECTIONS is not in app.js');

const cards = [
    {dataset: {entry: 'netease'}, hidden: false},
    {dataset: {entry: 'bili'}, hidden: false},
    {dataset: {entry: 'youtube'}, hidden: false},
    {dataset: {entry: 'xueyuan'}, hidden: false},
    {dataset: {entry: 'bangumi'}, hidden: true},
    {dataset: {entry: 'settings'}, hidden: false},
];
const toggles = ['netease', 'bili', 'youtube', 'search', 'xueyuan'].map((key) => ({
    dataset: {homeSection: key}, checked: true,
}));
const document = {
    querySelectorAll(selector) {
        if (selector === '#home-grid .home-card[data-entry]') return cards;
        if (selector === '#home-section-toggles input[data-home-section]') return toggles;
        return [];
    },
};
const sandbox = {document, console};
vm.createContext(sandbox);
const code = [
    constMatch[0],
    extract('applyHiddenSectionsToForm'),
    extract('readHiddenSectionsFromForm'),
    extract('applyHomeSectionVisibility'),
].join('\n');
vm.runInContext(code, sandbox, {filename: appPath});

let failures = 0;
function check(name, ok, detail) {
    if (ok) console.log(`[PASS] ${name} -- ${detail ?? ''}`);
    else {
        failures += 1;
        console.error(`[FAIL] ${name} -- ${detail ?? ''}`);
    }
}

check('the settings form has a checkbox for every hideable home section',
    ['netease', 'local-video', 'bili', 'pixiv', 'youtube', 'ao3', 'jjwxc', 'search', 'xueyuan']
        .every((key) => indexHtml.includes(`data-home-section="${key}"`)));
check('the save path sends hidden_sections',
    app.includes('hidden_sections: readHiddenSectionsFromForm()'));
check('filling the form applies the saved hidden sections',
    app.includes('applyHiddenSectionsToForm(s.ui.hidden_sections')
    && app.includes('applyHomeSectionVisibility(s.ui.hidden_sections'));

sandbox.applyHiddenSectionsToForm(['youtube', 'bili']);
{
    const map = Object.fromEntries(toggles.map((t) => [t.dataset.homeSection, t.checked]));
    check('the form unchecks only the hidden sections',
        map.youtube === false && map.bili === false
        && map.netease === true && map.search === true && map.xueyuan === true,
        JSON.stringify(map));
}
toggles.find((t) => t.dataset.homeSection === 'netease').checked = false;
const read = sandbox.readHiddenSectionsFromForm();
check('saving reads back the unchecked sections',
    JSON.stringify(read) === JSON.stringify(['netease', 'bili', 'youtube']),
    JSON.stringify(read));
toggles.find((t) => t.dataset.homeSection === 'search').checked = false;
const readFiltered = sandbox.readHiddenSectionsFromForm();
check('readHiddenSectionsFromForm keeps only hideable keys',
    readFiltered.includes('netease') && readFiltered.includes('search')
    && !readFiltered.includes('settings'),
    JSON.stringify(readFiltered));

cards.find((c) => c.dataset.entry === 'bangumi').hidden = true;
sandbox.applyHomeSectionVisibility(['youtube', 'bili', 'xueyuan']);
{
    const map = Object.fromEntries(cards.map((c) => [c.dataset.entry, c.hidden]));
    check('the chosen sections are hidden from home',
        map.youtube === true && map.bili === true && map.xueyuan === true,
        JSON.stringify(map));
    check('other sections stay visible', map.netease === false, JSON.stringify(map));
    check('bangumi stays hidden and settings stays visible',
        map.bangumi === true && map.settings === false, JSON.stringify(map));
}
sandbox.applyHomeSectionVisibility([]);
check('clearing the list shows every hideable section again',
    cards.find((c) => c.dataset.entry === 'youtube').hidden === false
    && cards.find((c) => c.dataset.entry === 'bangumi').hidden === true,
    JSON.stringify(cards.map((c) => [c.dataset.entry, c.hidden])));

if (failures) {
    console.error(`\n${failures} home section check(s) failed.`);
    process.exit(1);
}
console.log('\nAll home section checks passed.');
