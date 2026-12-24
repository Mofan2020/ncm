/* YouTube 页前端的无头检查。用 Node 的 vm 跑真 youtube.js + 一个最小 DOM。
 *
 * 不碰网络：state.api 全是假的，只验证接线和状态流转。
 * 重点三条：进入页面不发搜索请求；搜索/打开视频/收藏只走 bridge；
 * 详情里只有「读评论」，没有评论输入、点赞按钮。
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {fileURLToPath} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const youtubePath = path.join(root, 'src', 'gui', 'assets', 'youtube.js');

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

const ids = {};
function el(id, tag = 'div') {
    if (!ids[id]) ids[id] = new FakeElement(tag);
    return ids[id];
}
for (const [id, tag] of [
    ['youtube-results', 'div'], ['youtube-search-results', 'div'],
    ['youtube-search-state', 'div'], ['youtube-search-input', 'input'],
    ['btn-youtube-search', 'button'], ['btn-youtube-more', 'button'],
    ['youtube-tabs', 'div'], ['youtube-seg-search', 'div'],
    ['youtube-seg-favorites', 'div'], ['youtube-favorites', 'div'],
    ['youtube-favorites-state', 'div'], ['youtube-player-modal', 'div'],
    ['youtube-video', 'video'], ['youtube-video-name', 'div'],
    ['youtube-player-meta', 'div'], ['youtube-player-status', 'span'],
    ['btn-youtube-video-favorite', 'button'], ['youtube-comments', 'div'],
    ['youtube-comments-state', 'div'], ['btn-youtube-comments-more', 'button'],
    ['btn-youtube-export', 'button'], ['btn-youtube-import', 'button'],
    ['btn-youtube-back', 'button'], ['youtube-title', 'h1'],
    ['youtube-download-quality', 'select'], ['btn-youtube-download', 'button'],
    ['btn-youtube-download-cancel', 'button'], ['youtube-download-row', 'div'],
    ['youtube-download-fill', 'div'], ['youtube-download-status', 'div'],
]) {
    el(id, tag);
}
// Tabs get dataset attributes and the overlay close control.
const searchTab = new FakeElement('button');
searchTab.dataset.youtubeTab = 'search';
const favTab = new FakeElement('button');
favTab.dataset.youtubeTab = 'favorites';
el('youtube-tabs').appendChild(searchTab);
el('youtube-tabs').appendChild(favTab);
const closeBackdrop = new FakeElement('div');
closeBackdrop.setAttribute('data-close', 'youtube-player-modal');

function matches(el, selector) {
    if (selector === '[data-youtube-tab]') return el.dataset.youtubeTab !== undefined;
    if (selector === '[data-close="youtube-player-modal"]') {
        return el.getAttribute('data-close') === 'youtube-player-modal';
    }
    return false;
}
const documentListeners = {};
const document = {
    getElementById: (id) => ids[id] || null,
    createElement: (tag) => new FakeElement(tag),
    querySelectorAll: (selector) => {
        if (selector === '#youtube-tabs [data-youtube-tab]') {
            return el('youtube-tabs').children.filter((node) => matches(node, '[data-youtube-tab]'));
        }
        if (selector === '[data-close="youtube-player-modal"]') return [closeBackdrop];
        return [];
    },
    addEventListener: (type, fn) => {
        (documentListeners[type] = documentListeners[type] || []).push(fn);
    },
};

const calls = {search: [], video: [], comments: [], favorite: [], export: 0, import: 0,
    download: [], cancel: []};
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
        youtube_video: async (id) => {
            calls.video.push(id);
            return {
                success: true,
                video: {id, title: 'Never Gonna Give You Up', author: 'Rick Astley',
                        duration: 213, views: 1200000, favorite: false},
                stream: {url: 'http://127.0.0.1:9/m/token/yt?u=abc', available: true},
                qualities: [{label: '1080p', height: 1080}, {label: '720p', height: 720}],
            };
        },
        youtube_comments: async (id, continuation) => {
            calls.comments.push([id, continuation]);
            if (!continuation) {
                return {success: true, has_more: true, continuation: 'MORE', comments: [{
                    id: 'c1', text: 'Great song', author: 'Alice',
                    published: '1 day ago', likes: '42', replies: '3',
                    is_creator: false,
                }]};
            }
            return {success: true, has_more: false, continuation: '', comments: [{
                id: 'c2', text: 'Second', author: 'Bob', likes: '1',
                replies: '0', is_creator: false,
            }]};
        },
        youtube_set_favorite: async (id, favorite, meta) => {
            calls.favorite.push([id, favorite, meta]);
            return {success: true, favorite, count: favorite ? 1 : 0};
        },
        youtube_favorites: async () => ({
            success: true, count: 1,
            items: [{id: 'fav1', title: 'Saved video', author: 'Author',
                     duration: 10, favorite: true}],
        }),
        youtube_export_favorites: async () => {
            calls.export += 1;
            return {success: true, count: 1};
        },
        youtube_import_favorites: async () => {
            calls.import += 1;
            return {success: true, added: 1, count: 2};
        },
        youtube_download: async (id, quality, meta) => {
            calls.download.push([id, quality, meta]);
            sandbox.YouTubeUI.onDownloadProgress({
                status: 'downloading', progress: 40, downloaded: 40, total: 100,
            });
            sandbox.YouTubeUI.onDownloadProgress({status: 'completed', progress: 100});
            return {success: true, path: '/tmp/out.mp4'};
        },
        youtube_cancel_download: async (id) => {
            calls.cancel.push(id);
            return {success: true, cancelled: true};
        },
    },
};
const toasts = [];
const sandbox = {
    document, state,
    t: (key, params) => `${key}${params ? ':' + JSON.stringify(params) : ''}`,
    showToast: (type, msg) => toasts.push([type, msg]),
    formatPlayCount: (n) => String(n),
    fmtTime: (seconds) => `${Math.floor(seconds / 60)}:${String(seconds % 60).padStart(2, '0')}`,
    bridgeHas: () => true,
    openModal: () => {},
    closeModal: () => {},
    backToHome: () => {},
    console,
    setTimeout, clearTimeout,
};
sandbox.window = sandbox;
const context = vm.createContext(sandbox);
vm.runInContext(fs.readFileSync(youtubePath, 'utf8'), context, {filename: 'youtube.js'});

function tick() {
    return new Promise((resolve) => setTimeout(resolve, 0));
}

(async () => {
    const ui = context.YouTubeUI;
    check('YouTube UI exists', !!ui);

    ui.init();
    ui.enter();
    await tick();
    check('entering never searches YouTube on its own', calls.search.length === 0,
        JSON.stringify(calls.search));

    el('youtube-search-input').value = 'rick';
    el('btn-youtube-search').dispatch('click');
    await tick();
    check('search sends the keyword and page 1', JSON.stringify(calls.search) === JSON.stringify([['rick', 1]]),
        JSON.stringify(calls.search));
    check('a result card is rendered', el('youtube-results').children.length === 1,
        el('youtube-results').children.length);
    check('the more button is visible when has_more', el('btn-youtube-more').hidden === false);
    const cardWrap = el('youtube-results').children[0];
    check('card has a favorite action', cardWrap.children.length === 2
        && cardWrap.children[1].children.length === 1);

    // Clicking the favorite action must not open the video.
    const favButton = cardWrap.children[1].children[0];
    favButton.dispatch('click');
    await tick();
    check('favorite toggle writes local state only',
        calls.favorite.length === 1 && calls.favorite[0][1] === true
        && calls.favorite[0][2].title === 'Never Gonna Give You Up',
        JSON.stringify(calls.favorite));
    check('favorite click did not open the video', calls.video.length === 0);

    cardWrap.children[0].dispatch('click');
    await tick();
    check('opening a card asks the bridge for the video', JSON.stringify(calls.video) === JSON.stringify(['dQw4w9WgXcQ']),
        JSON.stringify(calls.video));
    check('the proxied stream is assigned to the video',
        el('youtube-video').src === 'http://127.0.0.1:9/m/token/yt?u=abc',
        el('youtube-video').src);
    check('first comment page is requested', calls.comments.length === 1
        && calls.comments[0][1] === '', JSON.stringify(calls.comments));
    check('comments rendered read-only text',
        el('youtube-comments').children.length === 1
        && el('youtube-comments').children[0].children[1].textContent === 'Great song');
    check('no comment input or like button exists in the YouTube page',
        !Object.keys(ids).some((id) => /comment-input|comment-send|like/i.test(id)));

    el('btn-youtube-comments-more').dispatch('click');
    await tick();
    check('more comments sends the continuation token',
        calls.comments[1] && calls.comments[1][1] === 'MORE'
        && el('youtube-comments').children.length === 2,
        JSON.stringify(calls.comments));

    el('btn-youtube-video-favorite').dispatch('click');
    await tick();
    check('favorite can be toggled from the player',
        calls.favorite.length === 2 && calls.favorite[1][1] === true,
        JSON.stringify(calls.favorite));

    // ---- download controls in the player modal -------------------------
    const qualitySelect = el('youtube-download-quality');
    check('quality dropdown lists best then YouTube heights',
        qualitySelect.children.length === 3
        && qualitySelect.children[0].value === '0'
        && qualitySelect.children[1].value === '1080'
        && qualitySelect.children[2].value === '720',
        JSON.stringify(qualitySelect.children.map((o) => o.value)));
    qualitySelect.value = '720';
    el('btn-youtube-download').dispatch('click');
    await tick();
    await tick();
    check('download asks the bridge with the chosen height',
        calls.download.length === 1 && calls.download[0][0] === 'dQw4w9WgXcQ'
        && calls.download[0][1] === 720
        && calls.download[0][2].title === 'Never Gonna Give You Up',
        JSON.stringify(calls.download));
    check('download progress is rendered and finishes',
        el('youtube-download-row').hidden === false
        && el('youtube-download-fill').style.width === '100%'
        && el('youtube-download-status').textContent === 'youtube.download_done',
        `${el('youtube-download-row').hidden} ${el('youtube-download-fill').style.width} `
        + el('youtube-download-status').textContent);
    el('btn-youtube-download-cancel').dispatch('click');
    await tick();
    check('cancel download calls the bridge', calls.cancel.length === 1,
        JSON.stringify(calls.cancel));

    favTab.dispatch('click');
    await tick();
    check('favorites tab shows local favorites',
        el('youtube-favorites').children.length === 1
        && el('youtube-seg-favorites').hidden === false,
        `${el('youtube-favorites').children.length} hidden=${el('youtube-seg-favorites').hidden} `
        + vm.runInContext('JSON.stringify({tab: youtubeState.tab, fav: youtubeState.favorites})', context));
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
