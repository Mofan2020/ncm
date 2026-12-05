/* 晋江那一页：搜索（带筛选）、详情、章节表、收藏、历史。
 *
 * 单独一个文件是因为 app.js 已经一万六千行了：晋江的页面自成一套
 * （四个标签、一堆筛选条件、一个详情面板、一个内嵌阅读器），塞进去
 * 只会让本来就难找的东西更难找。这里只通过三个东西和主界面打交道：
 *
 *   state.api.jjwxc_*  —— 后端（src/gui/jjwxc_bridge.py）
 *   t(key)             —— 文案
 *   JjwxcUI.enter()    —— app.js 切到本页时叫一声
 *
 * 依赖 app.js 的全局 state / t / showToast，所以这个文件必须在 app.js
 * 之前加载：加载时不碰它们（都在函数体里用），只保证名字先存在。
 */
'use strict';

/** 晋江页面自己的状态。跟 app.js 的 state 分开，互不干扰。 */
const jjwxcState = {
    tab: 'search',
    keyword: '',
    page: 1,
    totalPages: 0,
    results: [],
    loading: false,
    error: '',
    /** 筛选条件：键是筛选名，值是选项里的值。 */
    filters: {},
    /** 标签清单（bq 用）。 */
    tags: [],
    /** 标签筛选选中的那一个。 */
    tag: '',
    favorites: [],
    history: [],
    /** 当前打开的那本书。 */
    detail: null,
    detailLoading: false,
    /** 内嵌阅读器正在读的那一章（存进度要用：小说号 + 章节号）。 */
    reading: null,
    readerSettings: {},
    /** 下载队列的状态（后端给的：每个任务下到第几章）。 */
    downloadQueue: { tasks: [] },
    /** 轮询下载队列的定时器。 */
    downloadTimer: null
};

function jjwxcEl(id) {
    return document.getElementById(id);
}

function jjwxcApi() {
    return (typeof state !== 'undefined' && state.api) ? state.api : null;
}

/**
 * 一本书的封面地址。
 *
 * 搜索结果里后端已经给了封面；本地的收藏和历史是另一批数据，早先记下的
 * 可能没有封面——按小说号补一个，免得卡片是灰的。
 */
function jjwxcCover(item) {
    const novel = item || {};
    if (novel.cover) return novel.cover;
    const key = String(novel.novel_id || '').trim();
    if (!key) return '';
    return 'https://i9-static.jjwxc.net/novelimage.php?novelid=' + key;
}

/**
 * 晋江的设置。
 *
 * 先看 app.js 的 ``state.settings``（启动时加载好、每次保存后都会更新），
 * 页面自己那份只当兜底——它只有保存过设置之后才有值。
 */
function jjwxcSettings() {
    if (typeof state !== 'undefined' && state.settings && state.settings.jjwxc) {
        return state.settings.jjwxc;
    }
    return jjwxcState.readerSettings || {};
}

function jjwxcSetState(id, message) {
    const el = jjwxcEl(id);
    if (el) el.textContent = message || '';
}

function jjwxcToast(type, message) {
    if (!message) return;
    if (typeof showToast === 'function') showToast(type, message);
}

/** 一本书渲染成卡片。 */
function jjwxcTile(novel, options) {
    const opts = options || {};
    const card = document.createElement('button');
    card.className = 'video-card is-tile';
    card.type = 'button';
    const title = novel.title || '';
    card.setAttribute('aria-label', title);

    const thumb = document.createElement('div');
    thumb.className = 'vc-thumb';
    if (novel.cover) {
        const image = document.createElement('img');
        image.src = novel.cover;
        image.alt = '';
        image.loading = 'lazy';
        image.addEventListener('error', () => { image.remove(); });
        thumb.appendChild(image);
    }
    if (novel.progress) {
        const badge = document.createElement('span');
        badge.className = 'vc-dur';
        badge.textContent = novel.progress;
        thumb.appendChild(badge);
    }
    card.appendChild(thumb);

    const label = document.createElement('span');
    label.className = 'vc-title';
    label.textContent = title;
    card.appendChild(label);

    const sub = document.createElement('span');
    sub.className = 'vc-sub';
    const parts = [];
    if (novel.author) parts.push(novel.author);
    if (novel.word_count) parts.push(formatPlayCount(novel.word_count) + ' ' + t('jjwxc.words'));
    sub.textContent = parts.join(' · ');
    card.appendChild(sub);

    card.addEventListener('click', () => {
        if (opts.onClick) opts.onClick(novel);
        else JjwxcUI.openDetail(novel.novel_id);
    });
    return card;
}

/** 筛选条件的下拉框。后端给选项表，这里画出来。 */
function jjwxcBuildFilters() {
    const box = jjwxcEl('jjwxc-filters');
    if (!box) return;
    box.innerHTML = '';
    const api = jjwxcApi();
    if (!api || !api.jjwxc_filters) return;
    api.jjwxc_filters().then((result) => {
        const table = (result && result.filters) || {};
        box.innerHTML = '';
        Object.keys(table).forEach((key) => {
            const spec = table[key];
            const label = document.createElement('label');
            label.className = 'option';
            const name = document.createElement('span');
            name.textContent = (spec.label_key && t(spec.label_key) !== spec.label_key)
                ? t(spec.label_key) : spec.label;
            const select = document.createElement('select');
            select.className = 'select';
            select.id = 'jjwxc-filter-' + key;
            select.dataset.filter = key;
            (spec.options || []).forEach((option) => {
                const item = document.createElement('option');
                item.value = String(option.value);
                // 有翻译就用翻译（英文界面），没有就退回后端给的中文名。
                item.textContent = (option.key && t(option.key) !== option.key)
                    ? t(option.key) : option.label;
                if (String(option.value) === String(spec.default)) {
                    item.selected = true;
                    jjwxcState.filters[key] = spec.default;
                }
                select.appendChild(item);
            });
            select.addEventListener('change', () => {
                jjwxcState.filters[key] = Number(select.value);
                jjwxcState.page = 1;
                searchJjwxc(true);
            });
            label.appendChild(name);
            label.appendChild(select);
            box.appendChild(label);
        });
    }).catch(() => { /* 筛选拿不到就只留关键词搜索 */ });
}

/** 标签筛选。279 个标签，下拉框里按热度排。 */
function jjwxcBuildTags() {
    const select = jjwxcEl('jjwxc-tag');
    const api = jjwxcApi();
    if (!select || !api || !api.jjwxc_tags) return;
    api.jjwxc_tags().then((result) => {
        const tags = (result && result.tags) || [];
        jjwxcState.tags = tags;
        select.innerHTML = '';
        const any = document.createElement('option');
        any.value = '';
        any.textContent = t('jjwxc.filter_tag_all');
        select.appendChild(any);
        tags.slice(0, 120).forEach((tag) => {
            const item = document.createElement('option');
            item.value = tag.id;
            item.textContent = tag.name;
            select.appendChild(item);
        });
    }).catch(() => { /* 标签拿不到就不显示这一项 */ });
}

/** 搜小说。 */
async function searchJjwxc(force) {
    const keyword = String(jjwxcState.keyword || '').trim();
    const grid = jjwxcEl('jjwxc-results');
    const stateEl = jjwxcEl('jjwxc-state');
    if (!grid) return;
    if (!keyword) {
        jjwxcState.results = [];
        jjwxcState.page = 1;
        jjwxcState.totalPages = 0;
        renderJjwxcResults();
        return;
    }
    if (jjwxcState.results.length && !force && jjwxcState.page > 1) {
        renderJjwxcResults();
        return;
    }
    jjwxcState.loading = true;
    jjwxcState.error = '';
    renderJjwxcResults();
    const api = jjwxcApi();
    try {
        const filters = Object.assign({}, jjwxcState.filters);
        if (jjwxcState.tag) filters.bq = jjwxcState.tag;
        const result = await api.jjwxc_search(keyword, jjwxcState.page, filters);
        if (result && result.results) {
            if (jjwxcState.page === 1) {
                jjwxcState.results = result.results;
            } else {
                jjwxcState.results = jjwxcState.results.concat(result.results);
            }
            jjwxcState.totalPages = Number(result.total_pages) || 0;
        } else {
            jjwxcState.results = jjwxcState.page === 1 ? [] : jjwxcState.results;
        }
    } catch (err) {
        jjwxcState.results = jjwxcState.page === 1 ? [] : jjwxcState.results;
        jjwxcState.error = t('jjwxc.search_failed');
    }
    jjwxcState.loading = false;
    renderJjwxcResults();
}

function renderJjwxcResults() {
    const grid = jjwxcEl('jjwxc-results');
    const stateEl = jjwxcEl('jjwxc-state');
    const more = jjwxcEl('btn-jjwxc-more');
    if (!grid) return;
    grid.innerHTML = '';
    if (stateEl) {
        stateEl.textContent = jjwxcState.loading ? t('common.loading')
            : (jjwxcState.error || '');
    }
    if (jjwxcState.loading && !jjwxcState.results.length) {
        for (let i = 0; i < 5; i += 1) {
            const skeleton = document.createElement('div');
            skeleton.className = 'skeleton-row';
            grid.appendChild(skeleton);
        }
        return;
    }
    if (!jjwxcState.results.length) {
        if (stateEl && !jjwxcState.error) stateEl.textContent = t('jjwxc.search_empty');
        return;
    }
    jjwxcState.results.forEach((novel) => {
        grid.appendChild(jjwxcTile(novel, {
            onClick: (item) => JjwxcUI.openDetail(item.novel_id)
        }));
    });
    if (more) {
        const hasMore = jjwxcState.totalPages > jjwxcState.page;
        more.hidden = !hasMore;
        more.disabled = jjwxcState.loading;
        more.textContent = jjwxcState.loading ? t('common.loading') : t('common.load_more');
    }
}

/** 本地收藏。 */
async function loadJjwxcFavorites(force) {
    const grid = jjwxcEl('jjwxc-favorites');
    const stateEl = jjwxcEl('jjwxc-favorites-state');
    if (!grid) return;
    const api = jjwxcApi();
    if (!api || !api.jjwxc_favorites) return;
    if (jjwxcState.favorites.length && !force) {
        renderJjwxcFavorites();
        return;
    }
    try {
        const result = await api.jjwxc_favorites();
        jjwxcState.favorites = (result && result.favorites) || [];
    } catch (err) {
        jjwxcState.favorites = [];
    }
    renderJjwxcFavorites();
}

function renderJjwxcFavorites() {
    const grid = jjwxcEl('jjwxc-favorites');
    const stateEl = jjwxcEl('jjwxc-favorites-state');
    if (!grid) return;
    grid.innerHTML = '';
    if (!jjwxcState.favorites.length) {
        if (stateEl) stateEl.textContent = t('jjwxc.fav_empty');
        return;
    }
    if (stateEl) stateEl.textContent = '';
    jjwxcState.favorites.forEach((item) => {
        grid.appendChild(jjwxcTile({
            novel_id: item.novel_id,
            title: item.title,
            author: item.author,
            cover: jjwxcCover(item),
            word_count: item.word_count,
            progress: item.status
        }, {
            onClick: (entry) => JjwxcUI.openDetail(entry.novel_id)
        }));
    });
}

/** 本地阅读历史。 */
async function loadJjwxcHistory(force) {
    const grid = jjwxcEl('jjwxc-history');
    const stateEl = jjwxcEl('jjwxc-history-state');
    const clear = jjwxcEl('btn-jjwxc-clear-history');
    if (!grid) return;
    const api = jjwxcApi();
    if (!api || !api.jjwxc_history) return;
    if (jjwxcState.history.length && !force) {
        renderJjwxcHistory();
        return;
    }
    try {
        const result = await api.jjwxc_history();
        jjwxcState.history = (result && result.history) || [];
    } catch (err) {
        jjwxcState.history = [];
    }
    renderJjwxcHistory();
}

function renderJjwxcHistory() {
    const grid = jjwxcEl('jjwxc-history');
    const stateEl = jjwxcEl('jjwxc-history-state');
    const clear = jjwxcEl('btn-jjwxc-clear-history');
    if (!grid) return;
    grid.innerHTML = '';
    if (clear) clear.hidden = !jjwxcState.history.length;
    if (!jjwxcState.history.length) {
        if (stateEl) stateEl.textContent = t('jjwxc.history_empty');
        return;
    }
    if (stateEl) stateEl.textContent = '';
    jjwxcState.history.forEach((item) => {
        const card = jjwxcTile({
            novel_id: item.novel_id,
            title: item.title,
            author: item.author,
            cover: jjwxcCover(item)
        }, {
            onClick: (entry) => JjwxcUI.openDetail(entry.novel_id)
        });
        // 历史这一栏要显示读到哪一章了。
        const sub = card.querySelector('.vc-sub');
        if (sub && item.chapter_title) {
            sub.textContent = item.chapter_title;
        }
        grid.appendChild(card);
    });
}

/** 画下载队列。 */
function renderJjwxcDownloadQueue() {
    const box = jjwxcEl('jjwxc-download-queue');
    const list = jjwxcEl('jjwxc-download-list');
    if (!box || !list) return;
    const queue = jjwxcState.downloadQueue || { tasks: [] };
    const tasks = queue.tasks || [];
    box.hidden = tasks.length === 0;
    list.innerHTML = '';
    tasks.forEach((task) => {
        const row = document.createElement('div');
        row.className = 'jjwxc-queue-row';
        const label = document.createElement('span');
        label.className = 'jjwxc-queue-label';
        label.textContent = task.title || task.novel_id || '';
        row.appendChild(label);
        const status = document.createElement('span');
        const state = task.status || 'pending';
        status.className = 'jjwxc-queue-status is-' + state;
        status.textContent = jjwxcQueueStatusText(task);
        row.appendChild(status);
        list.appendChild(row);
    });
}

/** 队列里一行写什么。 */
function jjwxcQueueStatusText(task) {
    const status = task.status || 'pending';
    const total = Number(task.total) || 0;
    const index = Number(task.index) || 0;
    if (status === 'done') {
        return t('jjwxc.download_status_done', {
            count: Number(task.chapters) || 0,
            skipped: Number(task.skipped_vip) || 0
        });
    }
    if (status === 'failed') {
        return t('jjwxc.download_status_failed');
    }
    if (status === 'cancelled') {
        return t('jjwxc.download_status_cancelled');
    }
    if (status === 'running' && total > 0) {
        return t('jjwxc.download_status_running', { index, total });
    }
    return t('jjwxc.download_status_pending');
}

/** 一章在章节表里渲染成一行。 */
function jjwxcChapterRow(chapter, options) {
    const opts = options || {};
    const row = document.createElement('button');
    row.className = 'jjwxc-chapter';
    row.type = 'button';
    if (chapter.is_vip) row.classList.add('is-vip');

    const title = document.createElement('span');
    title.className = 'jjwxc-chapter-title';
    title.textContent = chapter.index + '. ' + (chapter.title || '');
    row.appendChild(title);

    if (chapter.is_vip) {
        const flag = document.createElement('span');
        flag.className = 'jjwxc-chapter-flag';
        flag.textContent = t('jjwxc.vip_badge');
        row.appendChild(flag);
    } else if (chapter.word_count) {
        const meta = document.createElement('span');
        meta.className = 'jjwxc-chapter-meta';
        meta.textContent = t('jjwxc.chapter_words', { count: chapter.word_count });
        row.appendChild(meta);
    }

    row.addEventListener('click', () => {
        if (chapter.is_vip) {
            // VIP 章节不支持查看——说清楚，别让它看着能点。
            jjwxcToast('warn', t('jjwxc.vip_cannot_read'));
            return;
        }
        if (opts.onClick) opts.onClick(chapter);
    });
    return row;
}

/** 画详情面板。 */
function renderJjwxcDetail() {
    const panel = jjwxcEl('jjwxc-detail');
    if (!panel) return;
    const detail = jjwxcState.detail;
    if (!detail) {
        panel.hidden = true;
        return;
    }
    panel.hidden = false;

    const cover = jjwxcEl('jjwxc-detail-cover');
    if (cover) {
        cover.innerHTML = '';
        if (detail.cover) {
            const image = document.createElement('img');
            image.src = detail.cover;
            image.alt = '';
            image.addEventListener('error', () => { image.remove(); });
            cover.appendChild(image);
        }
    }
    const title = jjwxcEl('jjwxc-detail-title');
    if (title) title.textContent = detail.title || '';
    const meta = jjwxcEl('jjwxc-detail-meta');
    if (meta) {
        const parts = [];
        if (detail.author) parts.push(detail.author);
        if (detail.article_type) parts.push(detail.article_type);
        if (detail.progress) parts.push(detail.progress);
        if (detail.word_count) {
            parts.push(t('jjwxc.detail_words', { count: detail.word_count }));
        }
        if (detail.favorites) {
            parts.push(t('jjwxc.detail_favorites', { count: detail.favorites }));
        }
        meta.textContent = parts.join(' · ');
    }
    const intro = jjwxcEl('jjwxc-detail-intro');
    if (intro) intro.textContent = detail.intro || '';
    const tags = jjwxcEl('jjwxc-detail-tags');
    if (tags) {
        tags.innerHTML = '';
        (detail.tags || []).forEach((name) => {
            const chip = document.createElement('span');
            chip.className = 'chip';
            chip.textContent = name;
            tags.appendChild(chip);
        });
    }
    const chapters = jjwxcEl('jjwxc-detail-chapters');
    if (chapters) {
        chapters.innerHTML = '';
        const showVip = jjwxcSettings().show_vip_chapters !== false;
        const list = (detail.chapters || []).filter(
            (chapter) => showVip || !chapter.is_vip);
        list.forEach((chapter) => {
            chapters.appendChild(jjwxcChapterRow(chapter, {
                onClick: (entry) => JjwxcUI.readChapter(detail.novel_id, entry)
            }));
        });
        if (!list.length) {
            const empty = document.createElement('p');
            empty.className = 'page-hint';
            empty.textContent = t('jjwxc.chapters_empty');
            chapters.appendChild(empty);
        }
    }
    // 收藏按钮的状态：图标填上、按钮变红，不然收藏了看不出来。
    const favButton = jjwxcEl('btn-jjwxc-detail-favorite');
    if (favButton) {
        const favorite = !!(detail && detail.favorite);
        favButton.classList.toggle('is-active', favorite);
        favButton.setAttribute('aria-pressed', favorite ? 'true' : 'false');
        // 提示也跟着变：收藏了之后按下去是「取消收藏」。
        favButton.title = favorite ? t('jjwxc.unfavorite') : t('jjwxc.favorite');
        if (typeof setIcon === 'function') {
            setIcon(favButton, 'star', { filled: favorite });
        }
    }
}

/** 晋江页面。 */
const JjwxcUI = {
    /** app.js 切到本页时叫一声：把当前那一页刷新一遍。 */
    enter() {
        // 设置每次进来都读一遍：用户在设置面板里改了字号或背景，这一页
        // 立刻就按新的来。
        JjwxcUI.reloadSettings();
        // 下载可能还在跑（用户切到别的页去了），进来先看一眼队列。
        JjwxcUI.refreshDownloadQueue();
        if (jjwxcState.tab === 'favorites') loadJjwxcFavorites(true);
        else if (jjwxcState.tab === 'history') loadJjwxcHistory(true);
        else if (!jjwxcState.filters || !Object.keys(jjwxcState.filters).length) {
            jjwxcBuildFilters();
            jjwxcBuildTags();
        }
    },

    /** 切标签页。 */
    setTab(tab) {
        const known = ['search', 'favorites', 'history'];
        jjwxcState.tab = known.indexOf(tab) >= 0 ? tab : 'search';
        document.querySelectorAll('#jjwxc-tabs .top-tab').forEach((button) =>
            button.classList.toggle('is-active',
                button.dataset.jjwxcTab === jjwxcState.tab));
        known.forEach((key) => {
            const box = jjwxcEl('jjwxc-seg-' + key);
            if (box) box.hidden = key !== jjwxcState.tab;
        });
        if (jjwxcState.tab === 'favorites') loadJjwxcFavorites(false);
        if (jjwxcState.tab === 'history') loadJjwxcHistory(false);
    },

    /** 搜索。 */
    search() {
        const input = jjwxcEl('jjwxc-search-input');
        jjwxcState.keyword = input ? input.value : '';
        jjwxcState.page = 1;
        jjwxcState.results = [];
        searchJjwxc(true);
    },

    /** 再加载一页。 */
    loadMore() {
        if (jjwxcState.loading) return;
        jjwxcState.page += 1;
        searchJjwxc(true);
    },

    /** 打开一本书的详情。 */
    async openDetail(novelId) {
        const api = jjwxcApi();
        if (!api || !api.jjwxc_detail) return;
        const id = String(novelId || '');
        if (!id) return;
        jjwxcState.detailLoading = true;
        jjwxcState.detail = { novel_id: id };
        renderJjwxcDetail();
        try {
            const detail = await api.jjwxc_detail(id);
            jjwxcState.detail = detail || { novel_id: id };
            if (api.jjwxc_is_favorite) {
                const fav = await api.jjwxc_is_favorite(id);
                jjwxcState.detail.favorite = !!(fav && fav.favorite);
            }
        } catch (err) {
            jjwxcState.detail = { novel_id: id, error: t('jjwxc.detail_failed') };
        }
        jjwxcState.detailLoading = false;
        renderJjwxcDetail();
    },

    /** 关掉详情面板。 */
    closeDetail() {
        jjwxcState.detail = null;
        const panel = jjwxcEl('jjwxc-detail');
        if (panel) panel.hidden = true;
    },

    /** 收藏 / 取消收藏（只写本地）。 */
    async toggleFavorite() {
        const api = jjwxcApi();
        const detail = jjwxcState.detail;
        if (!api || !api.jjwxc_set_favorite || !detail) return;
        const want = !detail.favorite;
        const meta = {
            title: detail.title || '',
            author: detail.author || '',
            cover: detail.cover || '',
            intro: detail.intro || '',
            tags: detail.tags || [],
            word_count: detail.word_count || 0,
            status: detail.progress || ''
        };
        try {
            const result = await api.jjwxc_set_favorite(detail.novel_id, want, meta);
            detail.favorite = !!(result && result.favorite);
            jjwxcToast('ok', detail.favorite
                ? t('jjwxc.favorite_done') : t('jjwxc.favorite_removed'));
            renderJjwxcDetail();
            if (jjwxcState.tab === 'favorites') loadJjwxcFavorites(true);
        } catch (err) {
            jjwxcToast('error', t('jjwxc.favorite_failed'));
        }
    },

    /**
     * 把这本书排进下载队列。
     *
     * 不是「下完再返回」：一本书就是几十上百个章节请求，同步下的话界面
     * 一直空着，用户既看不到进度也停不掉。排队之后界面一秒问一次队列
     * 状态（refreshDownloadQueue）。
     */
    async download() {
        const api = jjwxcApi();
        const detail = jjwxcState.detail;
        if (!api || !api.jjwxc_download || !detail) return;
        jjwxcToast('info', t('jjwxc.download_started'));
        try {
            const result = await api.jjwxc_download(detail.novel_id, true);
            if (result && result.success) {
                jjwxcToast('ok', t('jjwxc.download_queued'));
                await JjwxcUI.refreshDownloadQueue();
            } else {
                jjwxcToast('error', (result && result.message)
                    || t('jjwxc.download_failed'));
            }
        } catch (err) {
            jjwxcToast('error', t('jjwxc.download_failed'));
        }
    },

    /**
     * 读一次下载队列并画出来。
     *
     * 后台线程在下，界面这边一秒问一次：下到第几章了、跳过几章 VIP、
     * 有没有失败。队列空了就把定时器停掉。
     */
    async refreshDownloadQueue() {
        const api = jjwxcApi();
        if (!api || !api.jjwxc_download_queue) return;
        try {
            const result = await api.jjwxc_download_queue();
            if (!result) return;
            jjwxcState.downloadQueue = result;
            renderJjwxcDownloadQueue();
            const busy = (Number(result.pending) || 0) > 0
                || (Number(result.running) || 0) > 0;
            if (busy && !jjwxcState.downloadTimer) {
                jjwxcState.downloadTimer = setInterval(
                    () => JjwxcUI.refreshDownloadQueue(), 1000);
            } else if (!busy && jjwxcState.downloadTimer) {
                clearInterval(jjwxcState.downloadTimer);
                jjwxcState.downloadTimer = null;
            }
        } catch (err) {
            /* 读不到就留着原来的 */
        }
    },

    /** 停掉整个下载队列，包括正在下的那一本。 */
    async cancelDownloadQueue() {
        const api = jjwxcApi();
        if (!api || !api.jjwxc_cancel_download_queue) return;
        try {
            await api.jjwxc_cancel_download_queue();
            jjwxcToast('ok', t('jjwxc.download_cancelled'));
            await JjwxcUI.refreshDownloadQueue();
        } catch (err) {
            jjwxcToast('error', t('jjwxc.download_failed'));
        }
    },

    /** 清掉已经结束的下载任务。 */
    async clearDownloadQueue() {
        const api = jjwxcApi();
        if (!api || !api.jjwxc_clear_download_queue) return;
        try {
            await api.jjwxc_clear_download_queue();
            await JjwxcUI.refreshDownloadQueue();
        } catch (err) {
            /* 忽略 */
        }
    },

    /**
     * 读一章。
     *
     * 用户在设置里开了「阅读时开新窗口」就开一个窗口，否则在主窗口
     * 里读（内嵌阅读器）。
     */
    async readChapter(novelId, chapter) {
        const api = jjwxcApi();
        if (!api || !chapter) return;
        // 设置要从 app.js 的 state.settings 里读：那边是启动时就加载好的，
        // 页面自己那份（jjwxcState.readerSettings）只有保存过设置之后才有
        // 值——只用它的话，「阅读时开新窗口」这个开关在重启后是不生效的，
        // 读着读着又回到主窗口里读。
        const settings = jjwxcSettings();
        if (settings.reader_window) {
            try {
                const result = await api.jjwxc_open_reader(novelId, chapter.chapter_id);
                if (result && result.success) return;
                if (result && result.url) {
                    // 没法开真窗口（开发模式）：在主窗口里读。
                    JjwxcUI.readInline(novelId, chapter);
                    return;
                }
            } catch (err) {
                // 开不了就在主窗口里读。
            }
        }
        JjwxcUI.readInline(novelId, chapter);
    },

    /** 在主窗口里读。 */
    async readInline(novelId, chapter) {
        const api = jjwxcApi();
        const panel = jjwxcEl('jjwxc-reader');
        if (!api || !panel) return;
        panel.hidden = false;
        // 正文画在**滚动容器里**（不是画在面板上）：进度是按滚动位置算的，
        // 画在面板上就找不到那个滚动容器，算出来的比例是错的。
        const scroller = jjwxcEl('jjwxc-reader-scroller');
        if (scroller) scroller.innerHTML = '';
        const stateEl = jjwxcEl('jjwxc-reader-state');
        if (stateEl) stateEl.textContent = t('common.loading');
        jjwxcState.reading = { novelId: novelId, chapterId: chapter.chapter_id,
            title: chapter.title || '', index: chapter.index || 0 };
        try {
            const content = await api.jjwxc_chapter(novelId, chapter.chapter_id);
            const detail = jjwxcState.detail || {};
            if (window.JjwxcReader) {
                window.JjwxcReader.applySettings(panel, jjwxcSettings());
                window.JjwxcReader.render(scroller || panel, {
                    title: detail.title || '',
                    chapter_title: chapter.title || '',
                    content: content ? content.content : '',
                    is_vip: content ? content.is_vip : false,
                    error: content ? content.error : ''
                }, {
                    vipText: t('jjwxc.reader_vip'),
                    emptyText: t('jjwxc.reader_empty')
                });
            }
            if (stateEl) stateEl.textContent = '';
            if (api.jjwxc_record_reading) {
                api.jjwxc_record_reading(novelId, chapter.chapter_id, {
                    title: detail.title || '',
                    author: detail.author || '',
                    cover: detail.cover || '',
                    chapter_title: chapter.title || '',
                    chapter_index: chapter.index
                }).catch(() => { /* 历史记不上不影响读 */ });
            }
            if (scroller) scroller.scrollTop = 0;
            JjwxcUI.bindReaderScroll();
        } catch (err) {
            if (stateEl) stateEl.textContent = t('error.network');
        }
    },

    /** 关掉内嵌阅读器（先把进度存了）。 */
    closeReader() {
        JjwxcUI.saveProgress();
        const panel = jjwxcEl('jjwxc-reader');
        if (panel) panel.hidden = true;
        jjwxcState.reading = null;
    },

    /**
     * 存阅读进度。
     *
     * **章节号不能写成小说号**——写错了的话，进度会被记到一本叫
     * 「小说号」的书上，正文那一章的进度永远是空的。
     */
    saveProgress() {
        const api = jjwxcApi();
        const detail = jjwxcState.detail;
        const panel = jjwxcEl('jjwxc-reader');
        const reading = jjwxcState.reading;
        if (!api || !detail || !panel || !reading || !window.JjwxcReader) return;
        const percent = window.JjwxcReader.readPercent(panel);
        api.jjwxc_set_progress(reading.novelId, reading.chapterId, percent, {
            title: detail.title || '',
            author: detail.author || '',
            cover: detail.cover || '',
            chapter_title: reading.title || '',
            chapter_index: reading.index || 0
        }).catch(() => { /* 存不上也不该打断阅读 */ });
    },

    /** 滚动停下之后才存进度，不然每滚一下就写一次盘。 */
    bindReaderScroll() {
        const scroller = jjwxcEl('jjwxc-reader-scroller');
        if (!scroller || scroller.dataset.jjwxcBound) return;
        scroller.dataset.jjwxcBound = '1';
        let timer = null;
        scroller.addEventListener('scroll', () => {
            if (timer) clearTimeout(timer);
            timer = setTimeout(() => { JjwxcUI.saveProgress(); }, 700);
        }, { passive: true });
    },

    /** 切标签并搜索。 */
    setTag(tagId) {
        jjwxcState.tag = tagId || '';
        jjwxcState.page = 1;
        jjwxcState.results = [];
        searchJjwxc(true);
    },

    async clearHistory() {
        const api = jjwxcApi();
        if (!api || !api.jjwxc_clear_history) return;
        try {
            await api.jjwxc_clear_history();
            jjwxcState.history = [];
            renderJjwxcHistory();
        } catch (err) {
            /* 清不掉也不该崩 */
        }
    },

    /** 设置弹窗保存完之后，把新的设置读进来。 */
    async reloadSettings() {
        const api = jjwxcApi();
        if (!api || !api.get_settings) return;
        try {
            const settings = await api.get_settings();
            jjwxcState.readerSettings = (settings && settings.jjwxc) || {};
            const panel = jjwxcEl('jjwxc-reader');
            if (panel && window.JjwxcReader) {
                window.JjwxcReader.applySettings(panel, jjwxcSettings());
            }
        } catch (err) {
            /* 读不到设置就用默认值 */
        }
    }
};

window.JjwxcUI = JjwxcUI;
