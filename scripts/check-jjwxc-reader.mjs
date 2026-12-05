#!/usr/bin/env node
/**
 * The reader has to render a chapter, and a VIP chapter has to say so.
 *
 * The functions come out of the **real** ``jjwxc-reader.js``: a mock of
 * the reader would prove nothing about the reader.
 *
 * Run:  node scripts/check-jjwxc-reader.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const readerPath = path.join(root, 'src', 'gui', 'assets', 'jjwxc-reader.js');
const source = fs.readFileSync(readerPath, 'utf8');

/* ------------------------------------------------------------------- DOM */

class FakeClassList {
    add() {}
    remove() {}
    toggle() {}
    contains() { return false; }
}

class FakeElement {
    constructor(tag) {
        this.tagName = tag;
        this.children = [];
        this.className = '';
        this.textContent = '';
        this.style = { setProperty() {}, removeProperty() {} };
        this.dataset = {};
        this.classList = new FakeClassList();
        this.scrollTop = 0;
        this.scrollHeight = 1000;
        this.clientHeight = 400;
    }
    appendChild(node) { this.children.push(node); return node; }
    removeChild(node) { this.children = this.children.filter((c) => c !== node); }
    querySelector() { return null; }
    querySelectorAll() { return []; }
    setAttribute() {}
    removeAttribute() {}
    addEventListener() {}
}

const elements = new Map();
const document = {
    getElementById(id) {
        if (!elements.has(id)) elements.set(id, new FakeElement('div'));
        return elements.get(id);
    },
    createElement(tag) { return new FakeElement(tag); },
    addEventListener() {},
    removeEventListener() {},
};

/** Every text in the tree, joined — that is what the reader shows. */
function textOf(node) {
    if (node.textContent) return node.textContent;
    return node.children.map(textOf).join('\n');
}

const sandbox = {
    document,
    window: {},
    console,
    Math, JSON, Number, String, Boolean, Object, Array,
    setTimeout, clearTimeout, setInterval, clearInterval,
};
vm.createContext(sandbox);
vm.runInContext(source, sandbox, { filename: readerPath });
const reader = sandbox.window.JjwxcReader;

const results = {};
function check(name, value) {
    results[name] = value === true;
}

/* ------------------------------------------------------------------ tests */

check('the reader exposes what the page needs',
    typeof reader.render === 'function'
    && typeof reader.applySettings === 'function'
    && typeof reader.readPercent === 'function');

// --- a free chapter -------------------------------------------------------
const container = document.getElementById('jr-reader');
reader.render(container, {
    title: '难哄',
    chapter_title: '第一章',
    content: '第一段。\n\n第二段。\n\n第三段。',
    is_vip: false,
}, {});
const paragraphs = container.children[0].children;
check('a free chapter is drawn as paragraphs',
    paragraphs.length === 3 && paragraphs[0].textContent === '第一段。');
check('the chapter title is not repeated inside the text',
    !textOf(container).includes('第一章'));

// --- a VIP chapter --------------------------------------------------------
const vipContainer = document.getElementById('jr-reader-vip');
reader.render(vipContainer, {
    title: '难哄',
    chapter_title: '第十五章',
    content: '',
    is_vip: true,
}, { vipText: '这一章是 VIP 章节，不登录账号看不到内容。' });
check('a VIP chapter says it cannot be read',
    textOf(vipContainer).includes('VIP'));
check('a VIP chapter shows no text',
    vipContainer.children[0].children.length === 1);

// --- an empty chapter -----------------------------------------------------
const emptyContainer = document.getElementById('jr-reader-empty');
reader.render(emptyContainer, { content: '', is_vip: false },
    { emptyText: '这一章没有内容。' });
check('an empty chapter says so',
    textOf(emptyContainer).includes('没有内容'));

// --- the settings ---------------------------------------------------------
const styled = document.getElementById('jr-reader-styled');
const written = {};
styled.style.setProperty = (name, value) => { written[name] = value; };
reader.applySettings(styled, {
    reader_font_size: 22,
    reader_line_height: 2.1,
    reader_background: 'sepia',
    reader_font_family: 'Source Han Serif SC',
});
check('the font size becomes a CSS variable',
    written['--jjwxc-font-size'] === '22px');
check('the line height becomes a CSS variable',
    written['--jjwxc-line-height'] === '2.1');
check('the background becomes CSS variables',
    written['--jjwxc-bg'] === '#f2e8d5');
check('the font family becomes a CSS variable',
    written['--jjwxc-font-family'] === 'Source Han Serif SC');

const plain = document.getElementById('jr-reader-plain');
const plainWritten = {};
plain.style.setProperty = (name, value) => { plainWritten[name] = value; };
plain.style.removeProperty = (name) => { delete plainWritten[name]; };
reader.applySettings(plain, { reader_background: 'system' });
check('"follow the app" does not pin a colour',
    plainWritten['--jjwxc-bg'] === undefined
    && plainWritten['--jjwxc-fg'] === undefined);
// 标记要留着：「跟随应用」的深色规则选择器就是
// [data-jjwxc-background="system"]，把属性删掉它永远匹配不上。
check('"follow the app" leaves the marker the dark rule needs',
    plain.dataset.jjwxcBackground === 'system');

// --- the reading progress -------------------------------------------------
const scroller = document.getElementById('jr-scroller');
scroller.scrollHeight = 1200;
scroller.clientHeight = 400;
scroller.scrollTop = 400;
const readContainer = document.getElementById('jr-reader-progress');
readContainer.querySelector = () => scroller;
check('the reading progress is a ratio of the text',
    Math.abs(reader.readPercent(readContainer) - 0.5) < 0.001);
scroller.scrollTop = 0;
check('a chapter that has not been read is at zero',
    reader.readPercent(readContainer) === 0);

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
