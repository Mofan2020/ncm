#!/usr/bin/env node
/**
 * 每个平台自己的搜索，和收藏弹窗里的「新建收藏夹」。
 *
 * 用户提的三件事里有两件落在这里：
 *
 *   1. B站收藏弹窗要能新建收藏夹 —— 一个还没有收藏夹的账号，原来只能看到
 *      一句「还没有收藏夹」，弹窗里没有入口。
 *   2. 网易云、B站各自的页面要有自己的搜索 —— 网易云的搜索框以前直接跳去
 *      聚合搜索；B站页面根本没有搜索。
 *
 * 这里把 app.js 真的加载起来跑：
 *
 *   - 空收藏夹时建一个，返回的 id 要变成一条**已勾选**的行，保存时进 add；
 *   - 网易云搜索走 search_multi，歌曲进列表、歌单进侧栏，切类型不再请求；
 *   - B站搜索把关键词、分区、排序、页码原样交给 search_bilibili_tracks，
 *     「更多」翻到第 2 页并接在后面。
 *
 * Run:  node scripts/check-source-search.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const appPath = process.env.NCM_APP_JS || path.join(root, 'src', 'gui', 'assets', 'app.js');
const htmlPath = path.join(root, 'src', 'gui', 'assets', 'index.html');

/* ---------------------------------------------------------------- fake DOM */

function findDeep(root, match) {
    const walk = (node) => {
        for (const child of node.children || []) {
            if (match(child)) return child;
            const found = walk(child);
            if (found) return found;
        }
        return null;
    };
    return walk(root);
}

function matches(el, selector) {
    const className = String(el.className || '');
    if (selector === 'input[data-folder]') {
        return el.tagName === 'INPUT' && el.dataset && el.dataset.folder !== undefined;
    }
    if (selector === '.state-block') {
        return className.split(/\s+/).indexOf('state-block') >= 0;
    }
    return false;
}

function makeElement(tag) {
    const store = {
        tagName: String(tag || 'div').toUpperCase(),
        children: [],
        parentNode: null,
        dataset: {},
        style: { setProperty() {}, removeProperty() {} },
        classList: {
            add() {}, remove() {}, toggle() {}, contains: () => false,
        },
        addEventListener() {},
        removeEventListener() {},
        appendChild(child) {
            child.parentNode = store;
            store.children.push(child);
            return child;
        },
        append(...items) {
            items.forEach((item) => store.appendChild(item));
        },
        remove() {
            if (!store.parentNode) return;
            const index = store.parentNode.children.indexOf(store);
            if (index >= 0) store.parentNode.children.splice(index, 1);
        },
        removeAttribute() {},
        setAttribute() {},
        getAttribute: () => null,
        querySelector: (selector) => findDeep(store, (el) => matches(el, selector)),
        querySelectorAll: () => [],
        closest: () => null,
        scrollTo() {},
        focus() {},
        value: '',
        checked: false,
        className: '',
        textContent: '',
        title: '',
        placeholder: '',
        hidden: false,
        disabled: false,
        src: '',
        alt: '',
        loading: '',
        decoding: '',
        onerror: null,
        onclick: null,
        options: [],
    };
    return new Proxy(store, {
        get(target, prop) {
            if (prop === 'innerHTML') return target._html || '';
            if (prop === 'firstChild') return (target.children || [])[0] || null;
            return prop in target ? target[prop] : undefined;
        },
        set(target, prop, value) {
            if (prop === 'innerHTML') {
                // 真 DOM 里赋 '' 就是删光子节点；不清的话列表会一直累加，
                // 断言读到的永远是第一轮画出来的东西。
                target._html = value;
                if (value === '') target.children.length = 0;
                return true;
            }
            target[prop] = value;
            return true;
        },
    });
}

const elementsById = new Map();
function getElementById(id) {
    if (!elementsById.has(id)) elementsById.set(id, makeElement('div'));
    return elementsById.get(id);
}

function flattenTranslations(node, prefix = '') {
    const out = {};
    for (const [key, value] of Object.entries(node)) {
        const name = prefix ? `${prefix}.${key}` : key;
        if (value && typeof value === 'object' && !Array.isArray(value)) {
            Object.assign(out, flattenTranslations(value, name));
        } else {
            out[name] = String(value);
        }
    }
    return out;
}

const translations = flattenTranslations(
    JSON.parse(fs.readFileSync(path.join(root, 'src', 'i18n', 'zh_cn.json'), 'utf8')),
);

const sandbox = {
    console,
    __translations: translations,
    setTimeout, clearTimeout, setInterval, clearInterval,
    document: {
        getElementById,
        querySelector: () => null,
        querySelectorAll: () => [],
        createElement: (tag) => makeElement(tag),
        createElementNS: (ns, tag) => makeElement(tag),
        createDocumentFragment: () => makeElement('fragment'),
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
        state.translations = globalThis.__translations || {};

        /* ---------------- 1) 收藏弹窗：空列表里新建一个 ------------------ */
        const folderCalls = [];
        state.api = {
            get_bilibili_favorite_states: async () => ({success: true, folders: []}),
            bili_create_favorite_folder: async (title, intro, privacy) => {
                folderCalls.push({title: title, intro: intro, privacy: privacy});
                return {success: true, id: '999', message: ''};
            },
        };
        biliDetail.bvid = 'BV1';
        await openBiliFavoritePanel();
        const favList = document.getElementById('bili-fav-list');
        results.emptyRows = favList.children.length;

        document.getElementById('bili-fav-new-title').value = '新夹子';
        document.getElementById('bili-fav-new-private').checked = true;
        await createFolderInBiliFavPanel();
        results.createCall = folderCalls[0] || null;
        const created = favList.querySelector('input[data-folder]');
        results.createdId = created ? created.dataset.folder : '';
        results.createdChecked = created ? !!created.checked : false;
        results.createdWas = created ? created.dataset.was : '';

        /* ---------------- 2) 网易云页自己的搜索 -------------------------- */
        let neteaseCalls = 0;
        const song = {id: '1', name: '晴天', artists: '周杰伦', album: '叶惠美',
                      cover_url: '', duration: 269000, play_count: 10};
        const playlist = {id: '10', name: '精选', creator: '某人', track_count: 3,
                          cover_url: ''};
        state.api.search_multi = async (word, limit, offset) => {
            neteaseCalls += 1;
            results.neteaseArgs = [word, limit, offset];
            return {
                success: true,
                results: {
                    songs: [song],
                    playlists: [playlist],
                    artists: [{id: '2', name: '周杰伦', cover_url: ''}],
                    albums: [{id: '3', name: '叶惠美', artist: '周杰伦', cover_url: ''}],
                    users: [{id: '4', name: '听歌的人', avatar_url: '', description: ''}],
                },
            };
        };
        document.getElementById('search-input').value = '周杰伦';
        document.getElementById('search-kind').value = 'song';
        await runNeteaseSearch(false);
        results.neteaseMode = player.searchMode;
        results.neteaseSongs = player.visible.map((t) => t.name);
        results.neteaseCallsAfterSearch = neteaseCalls;

        player.searchKind = 'playlist';
        renderNeteaseSearchResults();
        results.neteasePlaylistRows = document.getElementById('playlist-list').children.length;
        results.neteaseCallsAfterKindSwitch = neteaseCalls;

        player.searchKind = 'album';
        renderNeteaseSearchResults();
        results.neteaseAlbumRows = document.getElementById('playlist-list').children.length;
        player.searchKind = 'user';
        renderNeteaseSearchResults();
        results.neteaseUserRows = document.getElementById('playlist-list').children.length;

        /* ---------------- 3) B站页自己的搜索 ------------------------------ */
        const biliCalls = [];
        state.api.search_bilibili_tracks = async (word, partition, order, page, size, live) => {
            biliCalls.push({word: word, partition: partition, order: order,
                            page: page, size: size, live: live});
            return {
                success: true,
                tracks: [{bvid: 'BV9', name: '视频', artists: 'UP', cover_url: '',
                          duration: 60, play_count: 1, url: ''}],
            };
        };
        document.getElementById('bili-search-input').value = '猫';
        document.getElementById('bili-search-order').value = 'play';
        document.getElementById('bili-search-partition').value = '28';
        await runBiliSearch(false);
        results.biliFirstCall = biliCalls[0] || null;
        results.biliItems = biliSection.search.items.length;
        results.biliPageAfterFirst = biliSection.search.page;
        await runBiliSearch(true);
        results.biliSecondCall = biliCalls[1] || null;
        results.biliItemsAfterMore = biliSection.search.items.length;

        /* ---------------- 4) Bangumi 页搜索的条目类型 -------------------- */
        const bgmCalls = [];
        state.api.search_bangumi = async (word, limit, type) => {
            bgmCalls.push({word: word, limit: limit, type: type});
            return {success: true, items: []};
        };
        document.getElementById('bangumi-search-input').value = '芙莉莲';
        document.getElementById('bangumi-search-type').value = '3';
        bangumiState.keyword = '芙莉莲';
        await searchBangumi(true);
        results.bgmCall = bgmCalls[0] || null;

        globalThis.__results = results;
    })();
`;

const iconsPath = path.join(root, 'src', 'gui', 'assets', 'icons.js');
vm.createContext(sandbox);
vm.runInContext(
    fs.readFileSync(iconsPath, 'utf8') + '\n'
    + fs.readFileSync(appPath, 'utf8') + '\n' + harness,
    sandbox,
    { filename: 'app.js' },
);

try {
    await sandbox.__done;
} catch (err) {
    console.error('the harness threw:', err && err.message);
    console.error(err && err.stack ? err.stack.split('\n').slice(0, 10).join('\n') : '');
    process.exit(1);
}
const r = sandbox.__results;
if (!r) {
    console.error('the harness did not leave any results');
    process.exit(1);
}

const html = fs.readFileSync(htmlPath, 'utf8');

check('空收藏夹时先显示一句提示', r.emptyRows === 1, String(r.emptyRows));
check('新建收藏夹把名字、简介、隐私交给后端',
    r.createCall && r.createCall.title === '新夹子' && r.createCall.intro === ''
    && r.createCall.privacy === 1, JSON.stringify(r.createCall));
check('新建的那一行用的是后端返回的 id', r.createdId === '999', r.createdId);
check('新建的那一行已经勾上', r.createdChecked === true);
check('新建的那一行记为「这次改的」（保存时进 add）',
    r.createdWas === '0', r.createdWas);

check('网易云搜索走自己的 bridge', r.neteaseArgs
    && r.neteaseArgs[0] === '周杰伦' && r.neteaseArgs[2] === 0,
    JSON.stringify(r.neteaseArgs));
check('歌曲进了播放列表', (r.neteaseSongs || []).indexOf('晴天') >= 0,
    JSON.stringify(r.neteaseSongs));
check('切到歌单类型时列表里是歌单',
    r.neteasePlaylistRows === 1, String(r.neteasePlaylistRows));
check('切类型不重新请求', r.neteaseCallsAfterKindSwitch === r.neteaseCallsAfterSearch,
    `${r.neteaseCallsAfterKindSwitch} vs ${r.neteaseCallsAfterSearch}`);
check('专辑类型能画出来', r.neteaseAlbumRows === 1, String(r.neteaseAlbumRows));
check('用户类型能画出来', r.neteaseUserRows === 1, String(r.neteaseUserRows));

check('B站搜索把关键词/分区/排序/页码原样交给后端',
    r.biliFirstCall && r.biliFirstCall.word === '猫'
    && r.biliFirstCall.partition === '28' && r.biliFirstCall.order === 'play'
    && r.biliFirstCall.page === 1 && r.biliFirstCall.size === 30,
    JSON.stringify(r.biliFirstCall));
check('B站搜索把直播间也一起问',
    r.biliFirstCall && r.biliFirstCall.live === true,
    JSON.stringify(r.biliFirstCall));
check('B站搜索拿到一条结果', r.biliItems === 1, String(r.biliItems));
check('翻页后页码前进', r.biliPageAfterFirst === 2, String(r.biliPageAfterFirst));
check('「更多」请求第 2 页', r.biliSecondCall && r.biliSecondCall.page === 2,
    JSON.stringify(r.biliSecondCall));
check('「更多」是接在后面而不是替换', r.biliItemsAfterMore === 2,
    String(r.biliItemsAfterMore));

check('Bangumi 搜索把关键词和条目类型交给后端',
    r.bgmCall && r.bgmCall.word === '芙莉莲' && r.bgmCall.type === 3,
    JSON.stringify(r.bgmCall));
check('Bangumi 页有类型筛选',
    html.indexOf('id="bangumi-search-type"') >= 0
    && html.indexOf('value="3"') >= 0 && html.indexOf('value="6"') >= 0);

check('B站页有搜索标签与面板',
    html.indexOf('data-tab="search"') >= 0 && html.indexOf('id="bili-search"') >= 0);
check('收藏弹窗里有新建收藏夹的输入框与按钮',
    html.indexOf('id="bili-fav-new-title"') >= 0
    && html.indexOf('id="btn-bili-fav-create"') >= 0);

if (failures.length) {
    console.error(`\n${failures.length} check(s) failed: ${failures.join(', ')}`);
    process.exit(1);
}
console.log('\nall checks passed');
