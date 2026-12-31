/* YouTube 页前端的无头检查。用 Node 的 vm 跑真 youtube.js + 一个最小 DOM。
 *
 * 不碰网络：state.api 全是假的，只验证接线和状态流转。
 * 重点：进入页面不发搜索请求；搜索结果展示标题/封面/作者/时长；
 * 点卡片或下载按钮走 youtube_download（不播放）；支持直接输入链接；
 * yt-dlp 状态与独立更新；收藏、导出导入；页面上没有播放器和评论入口。
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {fileURLToPath} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const youtubePath = path.join(root, 'src', 'gui', 'assets', 'youtube.js');
const indexHtml = fs.readFileSync(path.join(root, 'src', 'gui', 'assets', 'index.html'), 'utf8');
const source = fs.readFileSync(youtubePath, 'utf8');

let failures = 0;
function check(name, ok, detail) {
    if (ok) {
        console.log(`[PASS] ${name} -- ${detail ?? ''}`);
    } else {
        failures += 1;
        console.error(`[FAIL] ${name} -- ${detail ?? ''}`);
    }
}

class FakeElement {
    constructor(tag = 'div') {
        this.tagName = String(tag).toUpperCase();
        this.children = [];
        this.parentNode = null;
        this.listeners = {};
        this.attrs = {};
        this.dataset = {};
        this.classList = {
            _set: new Set(),
            toggle: (name, force) => {
                const on = force === undefined ? !this.classList._set.has(name) : !!force;
                if (on) this.classList._set.add(name);
                else this.classList._set.delete(name);
                return on;
            },
            add: (name) => this.classList._set.add(name),
            remove: (name) => this.classList._set.delete(name),
            contains: (name) => this.classList._set.has(name),
            toString: () => Array.from(this.classList._set).join(' '),
        };
        this.className = '';
        this.textContent = '';
        this._innerHTML = '';
        this.hidden = false;
        this.disabled = false;
        this.value = '';
        this.src = '';
        this.alt = '';
        this.loading = '';
        this.type = '';
        this.style = {};
    }
    set innerHTML(value) {
        this._innerHTML = String(value);
        if (!this._innerHTML) this.children = [];
    }
    get innerHTML() { return this._innerHTML; }
    appendChild(child) {
        if (child.parentNode) {
            child.parentNode.children = child.parentNode.children.filter((c) => c !== child);
        }
        child.parentNode = this;
        this.children.push(child);
        return child;
    }
    remove() {
        if (!this.parentNode) return;
        this.parentNode.children = this.parentNode.children.filter((c) => c !== this);
        this.parentNode = null;
    }
    addEventListener(type, fn) {
        (this.listeners[type] = this.listeners[type] || []).push(fn);
    }
    dispatch(type, event = {}) {
        event.target = event.target || this;
        let stopped = false;
        event.stopPropagation = () => { stopped = true; };
        event.preventDefault = event.preventDefault || (() => {});
        let node = this;
        while (node) {
            event.currentTarget = node;
            for (const fn of node.listeners[type] || []) fn(event);
            if (stopped) break;
            node = node.parentNode;
        }
    }
    click() { this.dispatch('click'); }
    setAttribute(name, value) { this.attrs[name] = String(value); }
    getAttribute(name) { return this.attrs[name] ?? null; }
    removeAttribute(name) { delete this.attrs[name]; if (name === 'src') this.src = ''; }
    closest(selector) {
        if (selector.startsWith('[') && selector.endsWith(']')) {
            const key = selector.slice(1, -1);
            if (key.startsWith('data-')) {
                const prop = camel(key.slice(5));
                if (this.dataset[prop] !== undefined) return this;
            }
            if (this.attrs[key] !== undefined) return this;
        }
        return this.parentNode ? this.parentNode.closest(selector) : null;
    }
    focus() {}
    load() {}
    play() { return Promise.resolve(); }
    pause() {}
}
function camel(text) {
    return text.replace(/-([a-z])/g, (_, ch) => ch.toUpperCase());
}
function findByClass(node, className) {
    const found = [];
    const visit = (current) => {
        if (String(current.className || '').split(/\s+/).includes(className)) found.push(current);
        (current.children || []).forEach(visit);
    };
    visit(node);
    return found;
}
function findTag(node, tagName) {
    const found = [];
    const visit = (current) => {
        if (String(current.tagName || '').toUpperCase() === tagName.toUpperCase()) found.push(current);
        (current.children || []).forEach(visit);
    };
    visit(node);
    return found;
}

const ids = {};
function el(id, tag = 'div') {
    if (!ids[id]) ids[id] = new FakeElement(tag);
    return ids[id];
}
for (const [id, tag] of [
    ['youtube-results', 'div'], ['youtube-search-state', 'div'],
    ['youtube-search-input', 'input'], ['youtube-url-input', 'input'],
    ['btn-youtube-search', 'button'], ['btn-youtube-more', 'button'],
    ['btn-youtube-url-download', 'button'], ['youtube-tabs', 'div'],
    ['youtube-seg-search', 'div'], ['youtube-seg-favorites', 'div'],
    ['youtube-favorites', 'div'], ['youtube-favorites-state', 'div'],
    ['youtube-ytdlp-status', 'span'], ['btn-youtube-ytdlp-update', 'button'],
    ['btn-youtube-export', 'button'], ['btn-youtube-import', 'button'],
    ['btn-youtube-back', 'button'], ['youtube-title', 'h1'],
    ['btn-youtube-download-cancel', 'button'], ['youtube-download-row', 'div'],
    ['youtube-download-fill', 'div'], ['youtube-download-status', 'div'],
]) {
    el(id, tag);
}
const searchTab = new FakeElement('button');
searchTab.dataset.youtubeTab = 'search';
const favTab = new FakeElement('button');
favTab.dataset.youtubeTab = 'favorites';
el('youtube-tabs').appendChild(searchTab);
el('youtube-tabs').appendChild(favTab);

const document = {
    getElementById: (id) => ids[id] || null,
    createElement: (tag) => new FakeElement(tag),
    querySelectorAll: (selector) => {
        if (selector === '#youtube-tabs [data-youtube-tab]') {
            return el('youtube-tabs').children.filter((node) => node.dataset.youtubeTab !== undefined);
        }
        return [];
    },
    addEventListener: () => {},
};

const calls = {
    search: [], favorite: [], export: 0, import: 0,
    download: [], cancel: [], ytdlpStatus: 0, ytdlpUpdate: 0,
};
let ytdlpState = {success: true, active: 'bundled', version: '2026.12.12', bundled_version: '2026.12.12'};
const state = {
    api: {
        youtube_search: async (word, page) => {
            calls.search.push([word, page]);
            return {
                success: true, has_more: true,
                results: [{
                    id: 'dQw4w9WgXcQ', title: 'Never Gonna Give You Up',
                    author: 'Rick Astley', duration: 213,
                    views_text: '1.2M views',
                    thumbnail: 'https://i.ytimg.com/vi/x/hqdefault.jpg',
                    favorite: false,
                }],
            };
        },
        youtube_set_favorite: async (id, favorite, meta) => {
            calls.favorite.push([id, favorite, meta]);
            return {success: true, favorite, count: favorite ? 1 : 0};
        },
        youtube_favorites: async () => ({
            success: true, count: 1,
            items: [{id: 'fav1', title: 'Saved video', author: 'Author',
                duration: 10, thumbnail: 'https://i.ytimg.com/vi/fav/hqdefault.jpg',
                favorite: true}],
        }),
        youtube_export_favorites: async () => {
            calls.export += 1;
            return {success: true, count: 1};
        },
        youtube_import_favorites: async () => {
            calls.import += 1;
            return {success: true, added: 1, count: 2};
        },
        youtube_download: async (id, quality, meta, url) => {
            calls.download.push([id, quality, meta, url]);
            sandbox.YouTubeUI.onDownloadProgress({
                status: 'downloading', progress: 40, downloaded: 40, total: 100,
                title: meta && meta.title, video_id: id || url,
            });
            sandbox.YouTubeUI.onDownloadProgress({
                status: 'completed', progress: 100, title: meta && meta.title,
                video_id: id || url,
            });
            return {success: true, path: '/tmp/out.mp4'};
        },
        youtube_cancel_download: async (id) => {
            calls.cancel.push(id);
            return {success: true, cancelled: true};
        },
        youtube_ytdlp_status: async () => {
            calls.ytdlpStatus += 1;
            return {...ytdlpState};
        },
        youtube_ytdlp_update: async () => {
            calls.ytdlpUpdate += 1;
            sandbox.YouTubeUI.onYtdlpProgress({status: 'checking'});
            sandbox.YouTubeUI.onYtdlpProgress({status: 'downloading', progress: 50});
            ytdlpState = {
                success: true, active: 'managed', version: '2026.12.30',
                bundled_version: '2026.12.12',
            };
            return {success: true, up_to_date: false, version: '2026.12.30', active: 'managed'};
        },
    },
};
const toasts = [];
const templates = {
    'youtube.ytdlp_status_bundled': 'yt-dlp {version}（内置）',
    'youtube.ytdlp_status_managed': 'yt-dlp {version}（独立更新）',
    'youtube.ytdlp_checking': '正在检查 yt-dlp 更新…',
    'youtube.ytdlp_downloading': '正在下载 yt-dlp… {progress}%',
    'youtube.ytdlp_updated': 'yt-dlp 已更新到 {version}',
    'youtube.ytdlp_up_to_date': 'yt-dlp 已是最新版本 {version}',
    'youtube.url_required': '请先输入视频链接',
    'youtube.download_done': '下载完成',
};
function translate(key, params) {
    const template = templates[key];
    if (!template) return key;
    if (!params) return template;
    return template.replace(/\{(\w+)\}/g, (_, name) => String(params[name] ?? ''));
}
const sandbox = {
    document, state,
    t: translate,
    showToast: (type, msg) => toasts.push([type, msg]),
    formatPlayCount: (n) => String(n),
    fmtTime: (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`,
    backToHome: () => {},
    console,
    setTimeout, clearTimeout,
};
sandbox.window = sandbox;
const context = vm.createContext(sandbox);
vm.runInContext(source, context, {filename: 'youtube.js'});

function tick() {
    return new Promise((resolve) => setTimeout(resolve, 0));
}

(async () => {
    const ui = context.YouTubeUI;
    check('YouTube UI exists', !!ui);
    check('no player or comment modal exists in the page', !indexHtml.includes('youtube-player-modal')
        && !indexHtml.includes('youtube-video') && !indexHtml.includes('youtube-comments'));
    check('no playback bridge calls remain in youtube.js', !source.includes('youtube_video')
        && !source.includes('youtube_comments') && !source.includes('ytOpenVideo'));
    check('no comment input or like button exists in the YouTube page',
        !Object.keys(ids).some((id) => /comment-input|comment-send|like/i.test(id)));

    ui.init();
    ui.enter();
    await tick();
    check('entering never searches YouTube on its own', calls.search.length === 0,
        JSON.stringify(calls.search));
    check('yt-dlp status is loaded and shown as bundled',
        calls.ytdlpStatus >= 1 && el('youtube-ytdlp-status').textContent === 'yt-dlp 2026.12.12（内置）',
        el('youtube-ytdlp-status').textContent);

    el('youtube-search-input').value = 'rick';
    el('btn-youtube-search').dispatch('click');
    await tick();
    check('search sends the keyword and page 1',
        JSON.stringify(calls.search) === JSON.stringify([['rick', 1]]),
        JSON.stringify(calls.search));
    check('a result card is rendered', el('youtube-results').children.length === 1,
        el('youtube-results').children.length);
    check('the more button is visible when has_more', el('btn-youtube-more').hidden === false);

    const cardWrap = el('youtube-results').children[0];
    const card = cardWrap.children[0];
    const title = findByClass(cardWrap, 'vc-title')[0];
    const author = findByClass(cardWrap, 'vc-up')[0];
    const duration = findByClass(cardWrap, 'vc-dur')[0];
    const images = findTag(cardWrap, 'img');
    check('card shows title, cover, author and duration',
        title && title.textContent === 'Never Gonna Give You Up'
        && author && author.textContent === 'Rick Astley'
        && duration && duration.textContent === '3:33'
        && images.length === 1 && images[0].src === 'https://i.ytimg.com/vi/x/hqdefault.jpg',
        `${title && title.textContent} / ${author && author.textContent} / ${duration && duration.textContent}`);
    check('card has download and favorite actions', cardWrap.children.length === 2
        && cardWrap.children[1].children.length === 2);
    const downloadButton = cardWrap.children[1].children[0];
    const favButton = cardWrap.children[1].children[1];

    favButton.dispatch('click');
    await tick();
    check('favorite toggle writes local state only',
        calls.favorite.length === 1 && calls.favorite[0][1] === true
        && calls.favorite[0][2].title === 'Never Gonna Give You Up',
        JSON.stringify(calls.favorite));
    check('favorite click does not start a download', calls.download.length === 0);

    card.dispatch('click');
    await tick();
    await tick();
    check('clicking the card downloads by video id without playback',
        calls.download.length === 1 && calls.download[0][0] === 'dQw4w9WgXcQ'
        && calls.download[0][1] === 0
        && calls.download[0][2].title === 'Never Gonna Give You Up'
        && calls.download[0][3] === '',
        JSON.stringify(calls.download));
    check('download progress is rendered on the page and finishes',
        el('youtube-download-row').hidden === false
        && el('youtube-download-fill').style.width === '100%'
        && el('youtube-download-status').textContent === '下载完成',
        `${el('youtube-download-row').hidden} ${el('youtube-download-fill').style.width} `
        + el('youtube-download-status').textContent);

    downloadButton.dispatch('click');
    await tick();
    await tick();
    check('the download button also calls youtube_download',
        calls.download.length === 2 && calls.download[1][0] === 'dQw4w9WgXcQ',
        JSON.stringify(calls.download));

    el('youtube-url-input').value = 'https://youtu.be/dQw4w9WgXcQ';
    el('btn-youtube-url-download').dispatch('click');
    await tick();
    await tick();
    check('pasting a link downloads it directly',
        calls.download.length === 3 && calls.download[2][0] === ''
        && calls.download[2][3] === 'https://youtu.be/dQw4w9WgXcQ',
        JSON.stringify(calls.download));
    const beforeEmpty = calls.download.length;
    el('youtube-url-input').value = '   ';
    el('btn-youtube-url-download').dispatch('click');
    await tick();
    check('empty link is rejected before calling the bridge',
        calls.download.length === beforeEmpty && toasts.some((t) => t[1] === '请先输入视频链接'),
        JSON.stringify(toasts));

    el('btn-youtube-download-cancel').dispatch('click');
    await tick();
    check('cancel download calls the bridge', calls.cancel.length === 1,
        JSON.stringify(calls.cancel));

    el('btn-youtube-ytdlp-update').dispatch('click');
    await tick();
    await tick();
    check('update yt-dlp calls the bridge', calls.ytdlpUpdate === 1);
    check('yt-dlp status refreshes to the updated managed version',
        el('youtube-ytdlp-status').textContent === 'yt-dlp 2026.12.30（独立更新）',
        el('youtube-ytdlp-status').textContent);
    check('yt-dlp update button is enabled again after finishing',
        el('btn-youtube-ytdlp-update').disabled === false);

    favTab.dispatch('click');
    await tick();
    check('favorites tab shows local favorites',
        el('youtube-favorites').children.length === 1
        && el('youtube-seg-favorites').hidden === false,
        `${el('youtube-favorites').children.length} hidden=${el('youtube-seg-favorites').hidden} `);
    const favWrap = el('youtube-favorites').children[0];
    check('favorite card also has a download action',
        favWrap.children[1].children[0].textContent === 'youtube.download');

    el('btn-youtube-export').dispatch('click');
    el('btn-youtube-import').dispatch('click');
    await tick();
    check('export/import call the bridge', calls.export === 1 && calls.import === 1,
        `${calls.export}/${calls.import}`);

    if (failures) {
        console.error(`\n${failures} YouTube check(s) failed.`);
        process.exit(1);
    }
    console.log('\nAll YouTube frontend checks passed.');
})();
