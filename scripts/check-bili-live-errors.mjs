#!/usr/bin/env node
/**
 * 检查直播出错时界面有没有把详细原因摆出来。
 *
 * 出过的错：直播打不开时只有一句「直播播放失败」，接口返回的 code/message、
 * HTTP 状态、视频元素的 error code 全被吞掉。B 站直播失败/被举报/风控的情况
 * 很多，用户看不到原因就只能干瞪眼。
 *
 * 这里查三件事：
 *   1. 后端返回 error（带 code/message）时，弹窗状态栏原样显示它。
 *   2. <video> 触发 error 事件时，状态栏显示错误码名字与浏览器说明。
 *   3. video.play() 被拒时，状态栏显示 play 的错误说明。
 *
 * Run:  node scripts/check-bili-live-errors.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const appPath = path.join(root, 'src', 'gui', 'assets', 'app.js');

function makeElement() {
    const store = {
        dataset: {}, style: { setProperty() {}, removeProperty() {} },
        classList: { add() {}, remove() {}, toggle() {}, contains: () => false },
        addEventListener() {}, append() {},
        appendChild(c) { this.children.push(c); return c; },
        removeChild() {}, removeAttribute() {}, setAttribute() {},
        remove() {}, focus() {}, blur() {},
        getAttribute: () => null,
        querySelector: () => null, querySelectorAll: () => [],
        closest: () => null, scrollTo() {}, replaceChildren() {},
        textContent: '', innerHTML: '', hidden: false, disabled: false,
        children: [], tagName: 'SPAN', value: '', options: [],
    };
    return new Proxy(store, {
        get: (target, prop) => (prop in target ? target[prop] : undefined),
        set: (target, prop, value) => { target[prop] = value; return true; },
    });
}

const elementsById = new Map();
function getElementById(id) {
    if (!elementsById.has(id)) elementsById.set(id, makeElement());
    return elementsById.get(id);
}

const sandbox = {
    console,
    setTimeout, clearTimeout, setInterval, clearInterval,
    document: {
        getElementById,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (tag) => {
            const el = makeElement();
            el.tagName = String(tag || 'DIV').toUpperCase();
            return el;
        },
        createElementNS: (ns, tag) => {
            const el = makeElement();
            el.tagName = String(tag || 'svg').toUpperCase();
            el.namespaceURI = ns;
            return el;
        },
        createDocumentFragment: () => makeElement(),
        addEventListener() {},
        documentElement: {
            dataset: {}, style: { setProperty() {}, removeProperty() {} },
            setAttribute() {}, lang: '',
        },
        body: { classList: { add() {}, remove() {}, toggle() {} } },
    },
    window: {
        addEventListener() {},
        matchMedia: () => ({ matches: false, addEventListener() {}, addListener() {} }),
    },
    navigator: { onLine: true, language: 'zh-CN', userAgent: 'node' },
    localStorage: {
        getItem: () => null, setItem() {}, removeItem() {}, clear() {},
    },
    Image: class { constructor() { this.crossOrigin = null; } },
};

const failures = [];
function check(label, condition, detail) {
    const status = condition ? 'PASS' : 'FAIL';
    console.log(`[${status}] ${label}${detail ? ' -- ' + detail : ''}`);
    if (!condition) failures.push(label);
}

const harness = `
    globalThis.__done = (async () => {
        const results = {};
        function bridge(overrides) {
            return new Proxy(overrides, {
                get: (target, prop) => {
                    if (prop in target) return target[prop];
                    return () => Promise.resolve({success: false});
                },
            });
        }
        const status = document.getElementById('bili-live-status');
        const video = document.getElementById('bili-live-video');
        let videoHandlers = {};
        video.addEventListener = (type, fn) => { videoHandlers[type] = fn; };
        video.load = () => {};
        video.play = () => Promise.resolve();

        // 1) 后端拒绝：error 里的 code/message 要原样到状态栏。
        state.api = bridge({
            get_bilibili_live_room: () => Promise.resolve({
                success: false,
                error: '读取直播间信息失败：code=-400，message=房间不存在或已被封禁',
                detail: {code: -400, message: '房间不存在或已被封禁'},
            }),
        });
        await playBiliLive({room_id: 4110270, name: '测试直播间'});
        results.backendError = status.textContent;

        // 2) 播放器 error 事件：显示 code + 名字 + message。
        videoHandlers = {};
        video.play = () => Promise.resolve();
        state.api = bridge({
            get_bilibili_live_room: () => Promise.resolve({
                success: true,
                room: {title: '直播中'},
                streams: [{protocol: 'http_hls',
                           url: 'http://127.0.0.1/m/t/bl?u=http%3A%2F%2Fexample'}],
            }),
        });
        await playBiliLive({room_id: 4110271, name: '直播中'});
        results.streamUrl = video.src;
        video.error = {code: 4, message: 'no supported source'};
        if (videoHandlers.error) videoHandlers.error();
        results.videoError = status.textContent;

        // 3) play() 被拒：错误说明也要露出来。
        videoHandlers = {};
        video.play = () => Promise.reject(new Error('NotAllowedError: play blocked'));
        await playBiliLive({room_id: 4110272, name: '直播中'});
        await new Promise((resolve) => setTimeout(resolve, 0));
        results.playError = status.textContent;

        return results;
    })();
`;

vm.createContext(sandbox);
vm.runInContext(
    fs.readFileSync(appPath, 'utf8') + '\n' + harness,
    sandbox,
    { filename: 'app.js' },
);

let results;
try {
    results = await sandbox.__done;
} catch (err) {
    console.error('the harness threw:', err && err.message);
    console.error(err && err.stack);
    process.exit(1);
}

check('后端详细错误原样显示',
    results.backendError
        && results.backendError.includes('code=-400')
        && results.backendError.includes('房间不存在或已被封禁'),
    results.backendError);
check('播放器 error 显示 code/名字/message',
    typeof results.videoError === 'string'
        && results.videoError.includes('MEDIA_ERR_SRC_NOT_SUPPORTED')
        && results.videoError.includes('no supported source'),
    results.videoError);
check('video.play() 被拒显示原因',
    typeof results.playError === 'string'
        && results.playError.includes('NotAllowedError'),
    results.playError);

if (failures.length) {
    console.error(`\n${failures.length} check(s) failed: ${failures.join('; ')}`);
    process.exit(1);
}
console.log('\nall checks passed');
process.exit(0);
