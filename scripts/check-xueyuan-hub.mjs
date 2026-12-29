// 检查 Micro Xueyuan hub 的两件事：
// 1) 下载完成后的返回值里完整状态在 payload.state，不能拿外层包装去覆盖 S.state；
// 2) 离线 Markdown 使用和学园站点同一套 markdown-it + KaTeX + Mermaid。
import assert from 'node:assert/strict';
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { createRequire } from 'node:module';
import { fileURLToPath } from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const assets = path.join(root, 'src', 'gui', 'assets');
const source = fs.readFileSync(path.join(assets, 'xueyuan.js'), 'utf8');
const html = fs.readFileSync(path.join(assets, 'xueyuan.html'), 'utf8');

/** 按花括号配平取出顶层函数源码（跳过字符串与注释里的括号）。 */
function extractFunction(name) {
    const marker = `function ${name}(`;
    let start = source.indexOf(marker);
    assert.ok(start >= 0, `missing function ${name}`);
    if (source.slice(start - 6, start) === 'async ') start -= 6;
    const brace = source.indexOf('{', start);
    assert.ok(brace >= 0, `missing body for ${name}`);
    let depth = 0;
    let quote = '';
    let escaped = false;
    let lineComment = false;
    let blockComment = false;
    for (let i = brace; i < source.length; i += 1) {
        const ch = source[i];
        const next = source[i + 1];
        if (lineComment) {
            if (ch === '\n') lineComment = false;
            continue;
        }
        if (blockComment) {
            if (ch === '*' && next === '/') { blockComment = false; i += 1; }
            continue;
        }
        if (quote) {
            if (escaped) { escaped = false; continue; }
            if (ch === '\\') { escaped = true; continue; }
            if (ch === quote) quote = '';
            continue;
        }
        if (ch === '/' && next === '/') { lineComment = true; i += 1; continue; }
        if (ch === '/' && next === '*') { blockComment = true; i += 1; continue; }
        if (ch === "'" || ch === '"' || ch === '`') { quote = ch; continue; }
        if (ch === '{') depth += 1;
        else if (ch === '}') {
            depth -= 1;
            if (depth === 0) return source.slice(start, i + 1);
        }
    }
    throw new Error(`unbalanced function ${name}`);
}

async function checkDownloadHandlers() {
    const names = ['courseDownload', 'bankDownload', 'libraryDownload', 'pluginDownload'];
    for (const name of names) {
        const applied = [];
        const events = [];
        const state = { configured: true, logged_in: true, site_url: 'https://xueyuan.test' };
        const context = vm.createContext({
            S: { busy: {} },
            call: async () => ({ success: true, item: {}, state }),
            applyPayload: (payload) => applied.push(payload),
            reloadOffline: async () => { events.push('reload'); },
            toast: () => {},
            render: () => {},
            console,
        });
        const args = name === 'courseDownload' ? '"math-8"' : '"42"';
        const run = vm.runInContext(`${extractFunction(name)}\n${name}(${args})`, context);
        await run;
        assert.equal(applied.length, 1, `${name} should apply exactly one state`);
        assert.equal(applied[0].configured, true, `${name} applied the wrapper instead of payload.state`);
        assert.equal(applied[0].logged_in, true, `${name} lost logged_in`);
        assert.ok(events.includes('reload'), `${name} should reload the offline snapshot`);
    }
    // 删除课程同样只应用 payload.state
    const applied = [];
    const context = vm.createContext({
        S: { busy: {} },
        call: async () => ({ success: true, state: { configured: true, logged_in: true } }),
        applyPayload: (payload) => applied.push(payload),
        reloadOffline: async () => {},
        toast: () => {},
        render: () => {},
        console,
    });
    await vm.runInContext(`${extractFunction('courseRemove')}\ncourseRemove("math-8")`, context);
    assert.equal(applied.length, 1);
    assert.equal(applied[0].configured, true, 'courseRemove applied the wrapper instead of payload.state');
}

function checkMarkdown() {
    const require = createRequire(import.meta.url);
    const markdownit = require(path.join(assets, 'vendor', 'markdown-it.min.js'));
    const esc = (value) => String(value == null ? '' : value)
        .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;')
        .replace(/"/g, '&quot;').replace(/'/g, '&#39;');
    const context = vm.createContext({
        window: { markdownit },
        esc,
        console,
    });
    vm.runInContext(
        ['let mdRenderer = null;', 'let mermaidReady = null;',
            extractFunction('getMarkdownRenderer'), extractFunction('renderMarkdown'),
            extractFunction('renderMarkdownInline')].join('\n'),
        context,
    );
    const sample = [
        '行内公式 $x^2$',
        '',
        '<svg viewBox="0 0 10 10"><circle cx="5" cy="5" r="4"></circle></svg>',
        '',
        '$$',
        'E = mc^2',
        '$$',
        '',
        '```mermaid',
        'graph TD; A-->B;',
        '```',
        '',
        '| a | b |',
        '| --- | --- |',
        '| 1 | 2 |',
    ].join('\n');
    const out = context.renderMarkdown(sample);
    assert.ok(out.includes('<svg'), 'raw SVG should pass through markdown-it (html: true)');
    assert.ok(out.includes('$x^2$'), 'inline formula delimiters should survive markdown-it');
    assert.ok(out.includes('data-math-id="MATHBLOCK0ENDTOKEN"'), 'block formula holder missing');
    assert.ok(out.includes('$$E = mc^2$$'), 'block formula should be restored for KaTeX');
    assert.ok(out.includes('<pre class="mermaid">'), 'mermaid fence should become .mermaid block');
    assert.ok(out.includes('<table>'), 'markdown table should render');
    const inline = context.renderMarkdownInline('**粗体** 与 $x^2$');
    assert.ok(inline.includes('<strong>粗体</strong>'), 'inline option markdown should render');
    assert.ok(inline.includes('$x^2$'), 'inline option formula delimiters should survive');
    assert.ok(source.includes('enhanceMarkdown(content)'), 'enhanceMarkdown should run after each render');
    // 登录后直接进星空学园页面；离线专用代码由服务器下发并注入站点，不再用 iframe 壳
    assert.ok(!html.includes('id="xy-site-frame"'), 'hub shell should no longer embed the site');
    assert.ok(source.includes("call('portal_target')"), 'hub should ask the bridge where to go');
    assert.ok(source.includes('function openPortal'), 'hub should have a portal redirect');
    assert.ok(source.includes('data-act="open-portal"'), 'portal error should offer retry');
    assert.ok(source.includes('window.XueYuan ='), 'hub should expose refresh/openSite to the bridge');
    // KaTeX 的根号是内联 SVG；通用的 .md svg { height: auto } 会把根号压成一条线
    assert.ok(!html.includes('.md svg { max-width: 100%; height: auto; }'),
        'generic .md svg height override breaks KaTeX radicals');
    assert.ok(html.includes('.md .mermaid svg { max-width: 100%; height: auto; }'),
        'mermaid svg sizing should be scoped to .mermaid');

    // 页面加载同一套 vendor：markdown-it、KaTeX（含 auto-render）与 mermaid
    for (const ref of ['vendor/markdown-it.min.js', 'vendor/katex/katex.min.css',
        'vendor/katex/katex.min.js', 'vendor/katex/auto-render.min.js']) {
        assert.ok(html.includes(ref), `xueyuan.html missing ${ref}`);
    }
    assert.ok(source.includes('vendor/mermaid.min.js'), 'mermaid should be lazy-loaded');
    assert.ok(source.includes('window.renderMathInElement'), 'KaTeX auto-render should run');
    assert.ok(source.includes('window.mermaid.run'), 'mermaid.run should be called');
    for (const rel of ['markdown-it.min.js', 'mermaid.min.js', 'katex/katex.min.js',
        'katex/auto-render.min.js', 'katex/katex.min.css']) {
        const stat = fs.statSync(path.join(assets, 'vendor', rel));
        assert.ok(stat.size > 1000, `vendor/${rel} looks empty`);
    }
}

await checkDownloadHandlers();
checkMarkdown();
console.log('xueyuan hub checks passed');
