/* AO3 那一页：搜索、作品详情、章节阅读、本地收藏、镜像清单。
 *
 * AO3 不登录：只读公开作品，收藏只进本机 ao3.json。结构照晋江那一页
 * （jjwxc.js）：搜索 / 收藏 / 设置三个标签，一个全屏详情面板和一个
 * 内嵌阅读器。只通过三样东西和主界面打交道：
 *
 *   state.api.ao3_*   —— 后端（src/gui/ao3_bridge.py）
 *   t(key)            —— 文案
 *   Ao3UI.enter()     —— app.js 切到本页时叫一声
 *
 * 跟 jjwxc.js 一样，这个文件必须在 app.js 之前加载：加载时不碰
 * state / t，只在函数体里用。
 */
'use strict';

const ao3State = {
    tab: 'search',
    word: '',
    page: 1,
    results: [],
    hasMore: false,
    loading: false,
    error: '',
    fandomFilter: '',
    fandom: '',
    fandomSort: 'updated',
    fandomPage: 1,
    fandomResults: [],
    fandomHasMore: false,
    fandomLoading: false,
    fandomError: '',
    fandomFavorites: [],
    favorites: [],
    detail: null,
    detailFavorite: false,
    detailLoading: false,
    reading: { workId: '', chapterId: '', index: -1 },
    mirrors: [],
    defaults: [],
    bound: false
};

function ao3El(id) {
    return document.getElementById(id);
}

function ao3Api() {
    return (typeof state !== 'undefined' && state.api) ? state.api : null;
}

function ao3Toast(type, message) {
    if (!message) return;
    if (typeof showToast === 'function') showToast(type, message);
}

/** 从后端的返回里取一句能显示的错。 */
function ao3ErrorMessage(result, fallbackKey) {
    if (result && result.error) return String(result.error);
    if (result && result.message) return String(result.message);
    return t(fallbackKey || 'error.unknown');
}

function ao3SetState(id, message) {
    const el = ao3El(id);
    if (el) el.textContent = message || '';
}

function ao3CountLabel(value) {
    const n = Number(value) || 0;
    if (typeof formatPlayCount === 'function') return formatPlayCount(n);
    return String(n);
}

/** 详情 / 收藏里的标签数组（rating 可能是字符串也可能是数组）。 */
function ao3TagList(value) {
    if (Array.isArray(value)) return value.filter(Boolean).map(String);
    const text = String(value || '').trim();
    return text ? [text] : [];
}

/** 把一份作品（搜索结果或详情）收成收藏里存的形状。 */
function ao3FavoriteMeta(source) {
    const item = source || {};
    const tags = item.tags && typeof item.tags === 'object' && !Array.isArray(item.tags)
        ? item.tags : {};
    const flatTags = Array.isArray(item.tags) ? item.tags : [];
    return {
        id: String(item.id || ''),
        title: item.title || '',
        author: item.author || (Array.isArray(item.authors) ? item.authors.join(', ') : ''),
        fandoms: ao3TagList(tags.fandoms || item.fandoms),
        tags: flatTags.length ? flatTags.map(String) : [
            ...ao3TagList(tags.relationships),
            ...ao3TagList(tags.characters),
            ...ao3TagList(tags.freeform)
        ],
        rating: ao3TagList(tags.rating || item.rating).join(', '),
        warnings: ao3TagList(tags.warnings || item.warnings),
        summary: item.summary || '',
        language: item.language || '',
        words: Number(item.words) || 0,
        chapters: Number(item.chapters_total || item.chapters) || 0,
        kudos: Number(item.kudos) || 0,
        hits: Number(item.hits) || 0,
        bookmarks: Number(item.bookmarks) || 0,
        updated: item.updated || ''
    };
}

/** 搜索结果里的一张卡片。 */
function ao3RenderCard(item, options) {
    const opts = options || {};
    const card = document.createElement('button');
    card.className = 'ao3-card';
    card.type = 'button';
    if (opts.favorite) card.classList.add('is-favorite');

    const title = document.createElement('span');
    title.className = 'ao3-card-title';
    title.textContent = item.title || '';
    card.appendChild(title);

    const sub = document.createElement('span');
    sub.className = 'ao3-card-sub';
    const parts = [];
    if (item.author) parts.push(item.author);
    if (item.words) parts.push(t('ao3.words_count', { count: ao3CountLabel(item.words) }));
    if (item.kudos) parts.push(t('ao3.kudos_count', { count: ao3CountLabel(item.kudos) }));
    sub.textContent = parts.join(' · ');
    card.appendChild(sub);

    const fandoms = Array.isArray(item.fandoms) ? item.fandoms : [];
    if (fandoms.length) {
        const line = document.createElement('span');
        line.className = 'ao3-card-fandom';
        line.textContent = fandoms.slice(0, 2).join(' / ');
        card.appendChild(line);
    }

    card.addEventListener('click', () => {
        if (opts.onClick) opts.onClick(item);
        else Ao3UI.openDetail(item.id);
    });
    return card;
}

function ao3RenderResults() {
    const grid = ao3El('ao3-results');
    if (!grid) return;
    grid.innerHTML = '';
    ao3State.results.forEach((item) => {
        grid.appendChild(ao3RenderCard(item, { favorite: !!item.favorite }));
    });
    const more = ao3El('btn-ao3-more');
    if (more) more.hidden = !ao3State.hasMore;
    if (ao3State.loading && !ao3State.results.length) {
        ao3SetState('ao3-search-state', t('common.loading'));
    } else if (!ao3State.results.length) {
        ao3SetState('ao3-search-state',
            ao3State.error || t('ao3.search_empty'));
    } else {
        ao3SetState('ao3-search-state', ao3State.error || '');
    }
}

async function ao3Search(reset) {
    const api = ao3Api();
    const input = ao3El('ao3-search-input');
    const word = input ? String(input.value || '').trim() : ao3State.word;
    const filterEl = ao3El('ao3-fandom-filter');
    const fandom = filterEl ? String(filterEl.value || '').trim() : '';
    if (!word && !fandom) {
        ao3State.results = [];
        ao3State.hasMore = false;
        ao3State.error = '';
        ao3RenderResults();
        return;
    }
    if (!api || typeof api.ao3_search !== 'function') {
        ao3SetState('ao3-search-state', t('error.unknown'));
        return;
    }
    if (ao3State.loading) return;
    if (reset) {
        ao3State.page = 1;
        ao3State.results = [];
        ao3State.hasMore = false;
    } else {
        ao3State.page += 1;
    }
    ao3State.word = word;
    ao3State.fandomFilter = fandom;
    ao3State.loading = true;
    ao3State.error = '';
    ao3SetState('ao3-search-state', t('common.loading'));
    let result = null;
    try {
        if (!word && fandom && typeof api.ao3_browse === 'function') {
            result = await api.ao3_browse(fandom, ao3State.page, 'updated');
        } else {
            result = await api.ao3_search(word, ao3State.page, fandom);
        }
    } catch (err) {
        result = { success: false, error: t('error.network') };
    }
    ao3State.loading = false;
    if (!result || !result.success) {
        ao3State.error = ao3ErrorMessage(result, 'error.network');
        if (!ao3State.results.length) ao3State.page = Math.max(1, ao3State.page - 1);
        ao3RenderResults();
        return;
    }
    const rows = Array.isArray(result.results) ? result.results : [];
    ao3State.results = reset ? rows : ao3State.results.concat(rows);
    ao3State.hasMore = !!result.has_more;
    ao3RenderResults();
}

function ao3RenderFavorites() {
    const grid = ao3El('ao3-favorites');
    const stateEl = ao3El('ao3-favorites-state');
    if (!grid) return;
    grid.innerHTML = '';
    if (!ao3State.favorites.length) {
        if (stateEl) stateEl.textContent = t('ao3.favorites_empty');
        return;
    }
    if (stateEl) stateEl.textContent = '';
    ao3State.favorites.forEach((item) => {
        grid.appendChild(ao3RenderCard(item, {
            favorite: true,
            onClick: (entry) => Ao3UI.openDetail(entry.id)
        }));
    });
}

async function ao3LoadFavorites(force) {
    const api = ao3Api();
    if (!api || typeof api.ao3_favorites !== 'function') return [];
    if (ao3State.favorites.length && !force) {
        ao3RenderFavorites();
        return ao3State.favorites;
    }
    try {
        const result = await api.ao3_favorites();
        ao3State.favorites = (result && result.items) || [];
    } catch (err) {
        ao3State.favorites = [];
    }
    ao3RenderFavorites();
    return ao3State.favorites;
}

/* --------------------------------------------------------------- 分区 */

function ao3RenderFandomFavorites() {
    const box = ao3El('ao3-fandom-favorites');
    if (!box) return;
    box.innerHTML = '';
    if (!ao3State.fandomFavorites.length) {
        const note = document.createElement('span');
        note.className = 'page-hint';
        note.textContent = t('ao3.fandom_favorites_empty');
        box.appendChild(note);
        return;
    }
    const current = String(ao3State.fandom || '').toLowerCase();
    ao3State.fandomFavorites.forEach((item) => {
        const name = String(item.name || '');
        const row = document.createElement('span');
        row.className = 'ao3-fandom-fav';
        if (name.toLowerCase() === current) row.classList.add('is-active');
        const open = document.createElement('button');
        open.type = 'button';
        open.className = 'chip';
        open.textContent = name;
        open.title = t('ao3.browse_fandom_title');
        open.addEventListener('click', () => Ao3UI.openFandom(name));
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'btn btn-icon btn-sm ao3-fandom-remove';
        remove.textContent = '×';
        remove.title = t('ao3.fandom_unfavorite');
        remove.setAttribute('aria-label', t('ao3.fandom_unfavorite'));
        remove.addEventListener('click', () => Ao3UI.toggleFandomFavorite(name, false));
        row.append(open, remove);
        box.appendChild(row);
    });
}

async function ao3LoadFandomFavorites(force) {
    const api = ao3Api();
    if (!api || typeof api.ao3_fandoms !== 'function') return [];
    if (ao3State.fandomFavorites.length && !force) {
        ao3RenderFandomFavorites();
        return ao3State.fandomFavorites;
    }
    try {
        const result = await api.ao3_fandoms();
        ao3State.fandomFavorites = (result && result.items) || [];
    } catch (err) {
        ao3State.fandomFavorites = [];
    }
    ao3RenderFandomFavorites();
    return ao3State.fandomFavorites;
}

function ao3RenderFandomResults() {
    const grid = ao3El('ao3-fandom-results');
    if (!grid) return;
    grid.innerHTML = '';
    ao3State.fandomResults.forEach((item) => {
        grid.appendChild(ao3RenderCard(item, { favorite: !!item.favorite }));
    });
    const more = ao3El('btn-ao3-fandom-more');
    if (more) more.hidden = !ao3State.fandomHasMore;
    const title = ao3El('ao3-fandom-title');
    if (title) {
        title.textContent = ao3State.fandom
            ? t('ao3.fandom_results_title', { name: ao3State.fandom }) : '';
    }
    const favBtn = ao3El('btn-ao3-fandom-favorite');
    if (favBtn) {
        const active = ao3State.fandomFavorites.some((item) =>
            String(item.name || '').toLowerCase() === String(ao3State.fandom || '').toLowerCase());
        favBtn.classList.toggle('is-active', active);
        favBtn.title = active ? t('ao3.fandom_unfavorite') : t('ao3.fandom_favorite');
        favBtn.hidden = !ao3State.fandom;
    }
    if (ao3State.fandomLoading && !ao3State.fandomResults.length) {
        ao3SetState('ao3-fandom-state', t('common.loading'));
    } else if (!ao3State.fandomResults.length) {
        ao3SetState('ao3-fandom-state',
            ao3State.fandomError || (ao3State.fandom ? t('ao3.fandom_empty') : ''));
    } else {
        ao3SetState('ao3-fandom-state', ao3State.fandomError || '');
    }
}

async function ao3BrowseFandom(fandom, reset) {
    const api = ao3Api();
    const tag = String(fandom !== undefined && fandom !== null && fandom !== ''
        ? fandom : (ao3State.fandom || '')).trim();
    if (!tag) return;
    if (!api || typeof api.ao3_browse !== 'function') {
        ao3SetState('ao3-fandom-state', t('error.unknown'));
        return;
    }
    if (ao3State.fandomLoading) return;
    if (reset) {
        ao3State.fandom = tag;
        ao3State.fandomPage = 1;
        ao3State.fandomResults = [];
        ao3State.fandomHasMore = false;
        const input = ao3El('ao3-fandom-input');
        if (input) input.value = tag;
    } else {
        ao3State.fandomPage += 1;
    }
    const sortEl = ao3El('ao3-fandom-sort');
    if (sortEl) ao3State.fandomSort = sortEl.value || 'updated';
    ao3State.fandomLoading = true;
    ao3State.fandomError = '';
    ao3SetState('ao3-fandom-state', t('common.loading'));
    let result = null;
    try {
        result = await api.ao3_browse(tag, ao3State.fandomPage, ao3State.fandomSort);
    } catch (err) {
        result = { success: false, error: t('error.network') };
    }
    ao3State.fandomLoading = false;
    if (!result || !result.success) {
        ao3State.fandomError = ao3ErrorMessage(result, 'error.network');
        if (!ao3State.fandomResults.length) {
            ao3State.fandomPage = Math.max(1, ao3State.fandomPage - 1);
        }
        ao3RenderFandomResults();
        ao3RenderFandomFavorites();
        return;
    }
    const rows = Array.isArray(result.results) ? result.results : [];
    ao3State.fandomResults = reset ? rows : ao3State.fandomResults.concat(rows);
    ao3State.fandomHasMore = !!result.has_more;
    ao3RenderFandomResults();
    ao3RenderFandomFavorites();
}

/* ------------------------------------------------------------- 作品详情 */

function ao3RenderDetail() {
    const panel = ao3El('ao3-detail');
    if (!panel) return;
    const detail = ao3State.detail;
    if (!detail) {
        panel.hidden = true;
        return;
    }
    panel.hidden = false;

    const title = ao3El('ao3-detail-title');
    if (title) title.textContent = detail.title || '';
    const meta = ao3El('ao3-detail-meta');
    if (meta) {
        const parts = [];
        const tags = detail.tags || {};
        const author = detail.author
            || (Array.isArray(detail.authors) ? detail.authors.join(', ') : '');
        if (author) parts.push(author);
        if (detail.words) parts.push(t('ao3.words_count', { count: ao3CountLabel(detail.words) }));
        if (detail.kudos) parts.push(t('ao3.kudos_count', { count: ao3CountLabel(detail.kudos) }));
        if (detail.hits) parts.push(t('ao3.hits_count', { count: ao3CountLabel(detail.hits) }));
        if (detail.language) parts.push(detail.language);
        if (detail.updated) parts.push(t('ao3.updated_on', { date: detail.updated }));
        const rating = ao3TagList(tags.rating);
        if (rating.length) parts.push(rating.join(', '));
        meta.textContent = parts.join(' · ');
    }
    const tagsBox = ao3El('ao3-detail-tags');
    if (tagsBox) {
        tagsBox.innerHTML = '';
        const tags = detail.tags || {};
        const fandomTags = ao3TagList(tags.fandoms).map((name) => ({ name, fandom: true }));
        const otherTags = [
            ...ao3TagList(tags.relationships),
            ...ao3TagList(tags.characters),
            ...ao3TagList(tags.freeform),
            ...ao3TagList(tags.warnings)
        ].map((name) => ({ name, fandom: false }));
        const seen = new Set();
        [...fandomTags, ...otherTags].forEach((entry) => {
            if (seen.has(entry.name)) return;
            seen.add(entry.name);
            if (entry.fandom) {
                // 点分区标签直接去「分区」页看这个分区的最新作品
                const chip = document.createElement('button');
                chip.type = 'button';
                chip.className = 'chip ao3-chip-btn';
                chip.textContent = entry.name;
                chip.title = t('ao3.browse_fandom_title');
                chip.addEventListener('click', () => Ao3UI.openFandom(entry.name));
                tagsBox.appendChild(chip);
            } else {
                const chip = document.createElement('span');
                chip.className = 'chip';
                chip.textContent = entry.name;
                tagsBox.appendChild(chip);
            }
        });
    }
    const intro = ao3El('ao3-detail-intro');
    if (intro) {
        const lines = [];
        if (detail.summary) lines.push(t('ao3.summary_label') + '\n' + detail.summary);
        if (detail.notes) lines.push(t('ao3.notes_label') + '\n' + detail.notes);
        intro.textContent = lines.join('\n\n');
    }
    const favBtn = ao3El('btn-ao3-detail-favorite');
    if (favBtn) favBtn.classList.toggle('is-active', !!ao3State.detailFavorite);

    const chaptersBox = ao3El('ao3-detail-chapters');
    if (chaptersBox) {
        chaptersBox.innerHTML = '';
        const list = Array.isArray(detail.chapter_list) ? detail.chapter_list : [];
        const total = Number(detail.chapters_total) || list.length;
        if (list.length > 1) {
            list.forEach((chapter, index) => {
                const row = document.createElement('button');
                row.type = 'button';
                row.className = 'ao3-chapter';
                const label = document.createElement('span');
                label.className = 'ao3-chapter-title';
                label.textContent = (chapter.index || index + 1) + '. ' + (chapter.title || '');
                row.appendChild(label);
                row.addEventListener('click', () => {
                    Ao3UI.openReader(chapter.id || '', index);
                });
                chaptersBox.appendChild(row);
            });
        } else {
            const row = document.createElement('button');
            row.type = 'button';
            row.className = 'ao3-chapter';
            const label = document.createElement('span');
            label.className = 'ao3-chapter-title';
            label.textContent = t('ao3.read_chapters', { count: total || 1 });
            row.appendChild(label);
            row.addEventListener('click', () => { Ao3UI.openReader('', 0); });
            chaptersBox.appendChild(row);
        }
    }
}

/* --------------------------------------------------------------- 阅读器 */

function ao3RenderReader(payload) {
    const scroller = ao3El('ao3-reader-body');
    if (!scroller) return;
    scroller.innerHTML = '';
    const body = document.createElement('div');
    body.className = 'ao3-reader-text';
    const data = payload || {};
    if (data.error) {
        const note = document.createElement('p');
        note.className = 'ao3-reader-note';
        note.textContent = data.error;
        body.appendChild(note);
    } else {
        const paragraphs = String(data.text || '')
            .replace(/\r\n/g, '\n')
            .split(/\n+/)
            .map((line) => line.trim())
            .filter((line) => line.length > 0);
        if (!paragraphs.length) {
            const note = document.createElement('p');
            note.className = 'ao3-reader-note';
            note.textContent = t('ao3.reader_empty');
            body.appendChild(note);
        } else {
            paragraphs.forEach((line) => {
                const para = document.createElement('p');
                para.className = 'ao3-reader-paragraph';
                para.textContent = line;
                body.appendChild(para);
            });
        }
    }
    scroller.appendChild(body);
}

/* ---------------------------------------------------------------- 镜像 */

function ao3RenderMirrors() {
    const list = ao3El('ao3-mirror-list');
    if (!list) return;
    list.innerHTML = '';
    if (!ao3State.mirrors.length) {
        const note = document.createElement('p');
        note.className = 'page-hint';
        note.textContent = t('ao3.mirrors_empty');
        list.appendChild(note);
        return;
    }
    const defaults = new Set(ao3State.defaults || []);
    ao3State.mirrors.forEach((url, index) => {
        const row = document.createElement('div');
        row.className = 'ao3-mirror-row';
        const order = document.createElement('span');
        order.className = 'ao3-mirror-index';
        order.textContent = String(index + 1);
        row.appendChild(order);
        const label = document.createElement('span');
        label.className = 'ao3-mirror-url';
        label.textContent = url;
        row.appendChild(label);
        if (defaults.has(url)) {
            const badge = document.createElement('span');
            badge.className = 'ao3-mirror-badge';
            badge.textContent = t('ao3.mirror_builtin');
            row.appendChild(badge);
        }
        const remove = document.createElement('button');
        remove.type = 'button';
        remove.className = 'btn btn-sm btn-secondary';
        remove.textContent = t('ao3.mirror_remove');
        remove.addEventListener('click', () => {
            const next = ao3State.mirrors.slice();
            next.splice(index, 1);
            Ao3UI.saveMirrors(next);
        });
        row.appendChild(remove);
        list.appendChild(row);
    });
}

/* ----------------------------------------------------------------- API */

const Ao3UI = {
    init() {
        if (ao3State.bound) return;
        ao3State.bound = true;

        const tabs = ao3El('ao3-tabs');
        if (tabs) {
            tabs.querySelectorAll('[data-ao3-tab]').forEach((tab) => {
                tab.addEventListener('click', () => Ao3UI.setTab(tab.dataset.ao3Tab));
            });
        }
        const searchBtn = ao3El('btn-ao3-search');
        if (searchBtn) searchBtn.addEventListener('click', () => ao3Search(true));
        const input = ao3El('ao3-search-input');
        if (input) {
            input.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    ao3Search(true);
                }
            });
        }
        const more = ao3El('btn-ao3-more');
        if (more) more.addEventListener('click', () => ao3Search(false));
        const filterInput = ao3El('ao3-fandom-filter');
        if (filterInput) {
            filterInput.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    ao3Search(true);
                }
            });
        }
        const fandomBrowse = ao3El('btn-ao3-fandom-browse');
        if (fandomBrowse) {
            fandomBrowse.addEventListener('click', () => {
                const fandomInput = ao3El('ao3-fandom-input');
                const tag = fandomInput ? String(fandomInput.value || '').trim() : '';
                if (tag) ao3BrowseFandom(tag, true);
            });
        }
        const fandomInput = ao3El('ao3-fandom-input');
        if (fandomInput) {
            fandomInput.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    const tag = String(fandomInput.value || '').trim();
                    if (tag) ao3BrowseFandom(tag, true);
                }
            });
        }
        const fandomSort = ao3El('ao3-fandom-sort');
        if (fandomSort) {
            fandomSort.addEventListener('change', () => {
                if (ao3State.fandom) ao3BrowseFandom(ao3State.fandom, true);
            });
        }
        const fandomMore = ao3El('btn-ao3-fandom-more');
        if (fandomMore) {
            fandomMore.addEventListener('click', () => ao3BrowseFandom(ao3State.fandom, false));
        }
        const fandomFav = ao3El('btn-ao3-fandom-favorite');
        if (fandomFav) {
            fandomFav.addEventListener('click', () => Ao3UI.toggleFandomFavorite());
        }
        const back = ao3El('btn-ao3-back');
        if (back) {
            back.addEventListener('click', () => {
                if (typeof showView === 'function') showView('home');
            });
        }
        const favClose = ao3El('btn-ao3-export');
        if (favClose) favClose.addEventListener('click', () => Ao3UI.exportFavorites());
        const favImport = ao3El('btn-ao3-import');
        if (favImport) favImport.addEventListener('click', () => Ao3UI.importFavorites());

        const detailClose = ao3El('btn-ao3-detail-close');
        if (detailClose) detailClose.addEventListener('click', () => Ao3UI.closeDetail());
        const detailFav = ao3El('btn-ao3-detail-favorite');
        if (detailFav) detailFav.addEventListener('click', () => Ao3UI.toggleFavorite());

        const readerClose = ao3El('btn-ao3-reader-close');
        if (readerClose) readerClose.addEventListener('click', () => Ao3UI.closeReader());
        const readerPrev = ao3El('btn-ao3-reader-prev');
        if (readerPrev) readerPrev.addEventListener('click', () => Ao3UI.stepChapter(-1));
        const readerNext = ao3El('btn-ao3-reader-next');
        if (readerNext) readerNext.addEventListener('click', () => Ao3UI.stepChapter(1));

        const mirrorAdd = ao3El('btn-ao3-mirror-add');
        if (mirrorAdd) mirrorAdd.addEventListener('click', () => Ao3UI.addMirror());
        const mirrorReset = ao3El('btn-ao3-mirror-reset');
        if (mirrorReset) mirrorReset.addEventListener('click', () => Ao3UI.saveMirrors([]));
        const mirrorInput = ao3El('ao3-mirror-input');
        if (mirrorInput) {
            mirrorInput.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    Ao3UI.addMirror();
                }
            });
        }
    },

    /** 切到本页时叫一声：刷新当前标签的数据，不主动发网络请求。 */
    async enter() {
        Ao3UI.init();
        if (ao3State.tab === 'favorites') {
            await Ao3UI.reloadFavorites();
        } else if (ao3State.tab === 'fandoms') {
            await ao3LoadFandomFavorites();
            ao3RenderFandomResults();
        } else if (ao3State.tab === 'mirrors') {
            await Ao3UI.loadMirrors();
        } else {
            // 收藏状态可能变了（在详情里收藏过），搜索列表的标记跟着刷新。
            await Ao3UI.refreshSearchMarks();
        }
    },

    setTab(tab) {
        const next = tab || 'search';
        ao3State.tab = next;
        const tabs = ao3El('ao3-tabs');
        if (tabs) {
            tabs.querySelectorAll('[data-ao3-tab]').forEach((button) => {
                button.classList.toggle('is-active', button.dataset.ao3Tab === next);
            });
        }
        ['search', 'favorites', 'fandoms', 'mirrors'].forEach((name) => {
            const seg = ao3El('ao3-seg-' + name);
            if (seg) seg.hidden = name !== next;
        });
        if (next === 'favorites') Ao3UI.reloadFavorites();
        if (next === 'fandoms') {
            ao3LoadFandomFavorites().then(() => ao3RenderFandomResults());
        }
        if (next === 'mirrors') Ao3UI.loadMirrors();
    },

    async refreshSearchMarks() {
        if (!ao3State.results.length) return;
        const api = ao3Api();
        if (!api || typeof api.ao3_favorites !== 'function') return;
        try {
            const result = await api.ao3_favorites();
            const ids = new Set(((result && result.items) || []).map((item) => String(item.id)));
            ao3State.results.forEach((item) => {
                item.favorite = ids.has(String(item.id));
            });
            ao3RenderResults();
        } catch (err) { /* 标不上也不影响搜索 */ }
    },

    async reloadFavorites() {
        await ao3LoadFavorites(true);
    },

    openFandom(fandom) {
        const name = String(fandom || '').trim();
        if (!name) return;
        Ao3UI.setTab('fandoms');
        const input = ao3El('ao3-fandom-input');
        if (input) input.value = name;
        ao3State.fandom = name;
        ao3State.fandomResults = [];
        ao3State.fandomPage = 1;
        ao3BrowseFandom(name, true);
    },

    async toggleFandomFavorite(fandom, forceFlag) {
        const api = ao3Api();
        if (!api || typeof api.ao3_set_fandom_favorite !== 'function') return;
        const name = String(fandom || ao3State.fandom || '').trim();
        if (!name) return;
        const current = ao3State.fandomFavorites.some((item) =>
            String(item.name || '').toLowerCase() === name.toLowerCase());
        const next = typeof forceFlag === 'boolean' ? forceFlag : !current;
        try {
            const result = await api.ao3_set_fandom_favorite(name, next);
            if (!result || !result.success) {
                ao3Toast('error', ao3ErrorMessage(result, 'ao3.fandom_favorite_failed'));
                return;
            }
            ao3Toast('ok', next ? t('ao3.fandom_favorited') : t('ao3.fandom_unfavorited'));
            await ao3LoadFandomFavorites(true);
            ao3RenderFandomResults();
        } catch (err) {
            ao3Toast('error', t('ao3.fandom_favorite_failed'));
        }
    },

    async openDetail(workId) {
        const api = ao3Api();
        if (!api || typeof api.ao3_work !== 'function') {
            ao3Toast('error', t('error.unknown'));
            return;
        }
        ao3State.detailLoading = true;
        ao3SetState('ao3-search-state', t('common.loading'));
        let result = null;
        try {
            result = await api.ao3_work(String(workId || ''));
        } catch (err) {
            result = { success: false, error: t('error.network') };
        }
        ao3State.detailLoading = false;
        ao3SetState('ao3-search-state', '');
        if (!result || !result.success) {
            ao3Toast('error', ao3ErrorMessage(result, 'ao3.detail_failed'));
            return;
        }
        ao3State.detail = result;
        ao3State.detailFavorite = !!result.favorite;
        ao3RenderDetail();
    },

    closeDetail() {
        const panel = ao3El('ao3-detail');
        if (panel) panel.hidden = true;
        ao3State.detail = null;
        ao3State.detailFavorite = false;
    },

    async toggleFavorite() {
        const api = ao3Api();
        const detail = ao3State.detail;
        if (!api || !detail) return;
        if (ao3State.detailLoading) return;
        const next = !ao3State.detailFavorite;
        try {
            const result = await api.ao3_set_favorite(
                String(detail.id || ''), next, ao3FavoriteMeta(detail));
            if (!result || !result.success) {
                ao3Toast('error', ao3ErrorMessage(result, 'ao3.favorite_failed'));
                return;
            }
            ao3State.detailFavorite = !!result.favorite;
            const favBtn = ao3El('btn-ao3-detail-favorite');
            if (favBtn) favBtn.classList.toggle('is-active', ao3State.detailFavorite);
            ao3Toast('ok', ao3State.detailFavorite ? t('ao3.favorited') : t('ao3.unfavorited'));
            await ao3LoadFavorites(true);
        } catch (err) {
            ao3Toast('error', t('ao3.favorite_failed'));
        }
    },

    async openReader(chapterId, index) {
        const api = ao3Api();
        const detail = ao3State.detail;
        if (!api || typeof api.ao3_chapter !== 'function' || !detail) return;
        const panel = ao3El('ao3-reader');
        if (panel) panel.hidden = false;
        const list = Array.isArray(detail.chapter_list) ? detail.chapter_list : [];
        const at = typeof index === 'number' ? index : 0;
        ao3State.reading = {
            workId: String(detail.id || ''),
            chapterId: String(chapterId || ''),
            index: at
        };
        ao3SetState('ao3-reader-state', t('common.loading'));
        const titleEl = ao3El('ao3-reader-title');
        if (titleEl) titleEl.textContent = detail.title || '';
        const scroller = ao3El('ao3-reader-body');
        if (scroller) scroller.scrollTop = 0;
        let result = null;
        try {
            result = await api.ao3_chapter(String(detail.id || ''), String(chapterId || ''));
        } catch (err) {
            result = { success: false, error: t('error.network') };
        }
        if (!result || !result.success) {
            ao3RenderReader({ error: ao3ErrorMessage(result, 'ao3.chapter_failed') });
            ao3SetState('ao3-reader-state', ao3ErrorMessage(result, 'ao3.chapter_failed'));
            return;
        }
        if (result.title && titleEl) {
            titleEl.textContent = (detail.title ? detail.title + ' · ' : '') + result.title;
        }
        ao3RenderReader({ text: result.text || '' });
        ao3SetState('ao3-reader-state', '');
        Ao3UI.updateReaderNav();
        if (scroller) scroller.scrollTop = 0;
    },

    updateReaderNav() {
        const detail = ao3State.detail || {};
        const list = Array.isArray(detail.chapter_list) ? detail.chapter_list : [];
        const prev = ao3El('btn-ao3-reader-prev');
        const next = ao3El('btn-ao3-reader-next');
        const index = ao3State.reading.index || 0;
        if (prev) prev.hidden = !(list.length > 1 && index > 0);
        if (next) next.hidden = !(list.length > 1 && index < list.length - 1);
    },

    stepChapter(delta) {
        const detail = ao3State.detail || {};
        const list = Array.isArray(detail.chapter_list) ? detail.chapter_list : [];
        if (list.length <= 1) return;
        const index = (ao3State.reading.index || 0) + delta;
        if (index < 0 || index >= list.length) return;
        const chapter = list[index] || {};
        Ao3UI.openReader(chapter.id || '', index);
    },

    closeReader() {
        const panel = ao3El('ao3-reader');
        if (panel) panel.hidden = true;
        const scroller = ao3El('ao3-reader-body');
        if (scroller) scroller.innerHTML = '';
        ao3State.reading = { workId: '', chapterId: '', index: -1 };
    },

    async loadMirrors() {
        const api = ao3Api();
        if (!api || typeof api.ao3_mirrors !== 'function') return;
        try {
            const result = await api.ao3_mirrors();
            if (result && result.success) {
                ao3State.mirrors = result.mirrors || [];
                ao3State.defaults = result.defaults || [];
                ao3RenderMirrors();
            }
        } catch (err) {
            ao3SetState('ao3-search-state', t('error.network'));
        }
    },

    async addMirror() {
        const input = ao3El('ao3-mirror-input');
        const raw = input ? String(input.value || '').trim() : '';
        if (!raw) return;
        const next = ao3State.mirrors.concat([raw]);
        const ok = await Ao3UI.saveMirrors(next);
        if (ok && input) input.value = '';
    },

    async saveMirrors(list) {
        const api = ao3Api();
        if (!api || typeof api.ao3_set_mirrors !== 'function') return false;
        try {
            const result = await api.ao3_set_mirrors(list || []);
            if (!result || !result.success) {
                ao3Toast('error', ao3ErrorMessage(result, 'ao3.mirrors_save_failed'));
                return false;
            }
            ao3State.mirrors = result.mirrors || [];
            ao3State.defaults = result.defaults || ao3State.defaults;
            ao3RenderMirrors();
            ao3Toast('ok', result.custom ? t('ao3.mirrors_saved') : t('ao3.mirrors_reset_done'));
            return true;
        } catch (err) {
            ao3Toast('error', t('ao3.mirrors_save_failed'));
            return false;
        }
    },

    async exportFavorites() {
        const api = ao3Api();
        if (!api || typeof api.ao3_export_favorites !== 'function') return;
        try {
            const result = await api.ao3_export_favorites();
            if (result && result.success) {
                ao3Toast('ok', t('ao3.export_done', { count: result.count || 0 }));
            } else if (result && result.message) {
                ao3Toast('error', result.message);
            }
        } catch (err) {
            ao3Toast('error', t('ao3.export_failed'));
        }
    },

    async importFavorites() {
        const api = ao3Api();
        if (!api || typeof api.ao3_import_favorites !== 'function') return;
        try {
            const result = await api.ao3_import_favorites();
            if (result && result.success) {
                ao3Toast('ok', t('ao3.import_done', { added: result.added || 0 }));
                await ao3LoadFavorites(true);
            } else if (result && result.message) {
                ao3Toast('error', result.message);
            }
        } catch (err) {
            ao3Toast('error', t('ao3.import_failed'));
        }
    }
};

window.Ao3UI = Ao3UI;
