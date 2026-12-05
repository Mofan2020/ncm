/* 晋江阅读器窗口。
 *
 * 这一份是「单独开一个窗口」时用的那一半：向后端要章节正文，画出来，
 * 把进度记回去。主窗口里的内嵌阅读器走另一条路（app.js），两边共用
 * jjwxc-reader.js 里的渲染和排版。
 *
 * 后端走的还是同一个桥（window.pywebview.api），所以这里用到的方法
 * 主窗口里也有。
 */
'use strict';

(function () {
    const state = {
        api: null,
        translations: {},
        settings: {},
        novelId: '',
        chapterId: '',
        /** 开窗口时后端发的 token，关窗口要用它。 */
        token: '',
        detail: null,
        chapter: null,
        index: -1,
        loading: false
    };

    function el(id) {
        return document.getElementById(id);
    }

    /** 文案。翻译还没到的时候返回键名，不显示空白。 */
    function t(key, params) {
        let text = state.translations[key];
        if (text === undefined || text === null) return key;
        if (params) {
            Object.keys(params).forEach((name) => {
                text = text.replace(new RegExp('\\{' + name + '\\}', 'g'),
                    String(params[name]));
            });
        }
        return text;
    }

    /** 等 pywebview 把桥注进来。 */
    function waitForApi() {
        return new Promise((resolve) => {
            if (window.pywebview && window.pywebview.api
                && typeof window.pywebview.api.get_settings === 'function') {
                resolve(window.pywebview.api);
                return;
            }
            let tries = 0;
            const timer = setInterval(() => {
                tries += 1;
                if (window.pywebview && window.pywebview.api) {
                    clearInterval(timer);
                    resolve(window.pywebview.api);
                } else if (tries > 100) {
                    clearInterval(timer);
                    resolve(null);
                }
            }, 100);
        });
    }

    /** 从地址栏读参数。 */
    function queryParams() {
        const out = {};
        const raw = window.location.search.replace(/^\?/, '');
        if (!raw) return out;
        raw.split('&').forEach((pair) => {
            const index = pair.indexOf('=');
            if (index < 0) return;
            const key = decodeURIComponent(pair.slice(0, index));
            const value = decodeURIComponent(pair.slice(index + 1));
            out[key] = value;
        });
        return out;
    }

    function setStatus(text) {
        const status = el('jr-status');
        if (status) status.textContent = text || '';
    }

    function setLoading(on) {
        const loading = el('jr-loading');
        if (loading) loading.hidden = !on;
    }

    /** 当前的章节在章节表里的位置。 */
    function chapterIndex() {
        if (!state.detail || !state.detail.chapters) return -1;
        const list = state.detail.chapters;
        for (let i = 0; i < list.length; i += 1) {
            if (String(list[i].chapter_id) === String(state.chapterId)) return i;
        }
        return -1;
    }

    /** 上一章 / 下一章（跳过 VIP 章——它们点开也看不到）。 */
    function neighbour(offset) {
        if (!state.detail || !state.detail.chapters) return null;
        const list = state.detail.chapters;
        let index = state.index;
        for (let step = 0; step < list.length; step += 1) {
            index += offset;
            if (index < 0 || index >= list.length) return null;
            if (!list[index].is_vip) return list[index];
        }
        return null;
    }

    /** 存进度。滚动停下之后才存，不然每滚一下就写一次盘。 */
    let progressTimer = null;
    function saveProgress() {
        if (!state.api || !state.novelId || !state.chapterId) return;
        if (progressTimer) clearTimeout(progressTimer);
        progressTimer = setTimeout(() => {
            const percent = window.JjwxcReader.readPercent(el('jr-reader'));
            state.api.jjwxc_set_progress(state.novelId, state.chapterId, percent, {
                title: state.detail ? state.detail.title : '',
                author: state.detail ? state.detail.author : '',
                chapter_title: state.chapter ? state.chapter.title : ''
            }).catch(() => { /* 存不上也不该打断阅读 */ });
        }, 600);
    }

    /** 画工具栏上的按钮。 */
    function paintControls() {
        const prev = el('jr-prev');
        const next = el('jr-next');
        if (prev) prev.textContent = t('jjwxc.reader_prev');
        if (next) next.textContent = t('jjwxc.reader_next');
        const theme = el('jr-theme');
        if (theme) theme.textContent = t('jjwxc.reader_theme');
        const close = el('jr-close');
        if (close) close.textContent = t('common.close');
    }

    /** 换一章。 */
    async function openChapter(chapter) {
        if (!chapter || !state.api) return;
        state.chapterId = String(chapter.chapter_id);
        state.loading = true;
        setLoading(true);
        setStatus(t('common.loading'));
        try {
            const result = await state.api.jjwxc_chapter(state.novelId,
                state.chapterId);
            state.chapter = result || {};
        } catch (err) {
            state.chapter = { error: t('error.network') };
        }
        state.loading = false;
        setLoading(false);
        state.index = chapterIndex();
        paint();
        // 记一条阅读历史
        if (state.api.jjwxc_record_reading) {
            state.api.jjwxc_record_reading(state.novelId, state.chapterId, {
                title: state.detail ? state.detail.title : '',
                author: state.detail ? state.detail.author : '',
                cover: state.detail ? state.detail.cover : '',
                chapter_title: state.chapter ? state.chapter.title : '',
                chapter_index: state.index
            }).catch(() => { /* 历史记不上不影响读 */ });
        }
    }

    /** 把这一章画出来。 */
    function paint() {
        const reader = el('jr-reader');
        const title = el('jr-title');
        const sub = el('jr-sub');
        const detail = state.detail || {};
        if (title) {
            title.textContent = detail.title
                ? t('jjwxc.reader_title', { title: detail.title })
                : '';
        }
        if (sub) {
            const parts = [];
            if (detail.author) parts.push(detail.author);
            if (state.chapter && state.chapter.title) parts.push(state.chapter.title);
            if (state.chapter && state.chapter.word_count) {
                parts.push(t('jjwxc.reader_words', { count: state.chapter.word_count }));
            }
            sub.textContent = parts.join(' · ');
        }
        // 排版写在**根节点**上：背景是 .jr-root 画的，CSS 变量只往下继承，
        // 写在 #jr-reader 上的话，换背景按钮点了看着没反应。
        window.JjwxcReader.applySettings(el('jr-root'), state.settings);
        window.JjwxcReader.render(reader, {
            title: detail.title,
            chapter_title: state.chapter ? state.chapter.title : '',
            content: state.chapter ? state.chapter.content : '',
            chapter_id: state.chapterId,
            novel_id: state.novelId,
            index: state.index,
            is_vip: state.chapter ? state.chapter.is_vip : false,
            error: state.chapter ? state.chapter.error : ''
        }, {
            vipText: t('jjwxc.reader_vip'),
            emptyText: t('jjwxc.reader_empty')
        });
        setStatus(t('jjwxc.reader_position', {
            current: state.index + 1,
            total: (detail.chapters || []).length
        }));
        // 恢复进度
        const restore = state.restorePercent;
        if (restore) {
            state.restorePercent = null;
            setTimeout(() => window.JjwxcReader.scrollToPercent(reader, restore), 30);
        }
    }

    /**
     * 关掉这个窗口。
     *
     * 不能只写 ``window.close()``：在 pywebview 的独立窗口里那是空操作
     * （那个 API 只对浏览器里 window.open 出来的弹窗有效）。窗口是后端
     * 建的，所以请后端按 token 关。
     */
    async function closeWindow() {
        const token = state.token;
        if (state.api && token && typeof state.api.jjwxc_close_reader === 'function') {
            try {
                await state.api.jjwxc_close_reader(token);
                return;
            } catch (err) {
                /* 关不掉也要往下试 window.close */
            }
        }
        window.close();
    }

    /** 字号变了：立刻生效，也存下去。 */
    function changeFontSize(delta) {
        const current = Number(state.settings.reader_font_size) || 18;
        const next = Math.min(32, Math.max(12, current + delta));
        state.settings.reader_font_size = next;
        window.JjwxcReader.applySettings(el('jr-root'), state.settings);
        if (state.api) {
            state.api.update_settings('jjwxc', { reader_font_size: next })
                .catch(() => { /* 存不上也不该打断阅读 */ });
        }
    }

    /** 换背景主题。 */
    function cycleTheme() {
        const order = ['system', 'light', 'dark', 'sepia', 'green'];
        const current = String(state.settings.reader_background || 'system');
        const index = order.indexOf(current);
        const next = order[(index + 1) % order.length];
        state.settings.reader_background = next;
        window.JjwxcReader.applySettings(el('jr-root'), state.settings);
        if (state.api) {
            state.api.update_settings('jjwxc', { reader_background: next })
                .catch(() => { /* 存不上也不该打断阅读 */ });
        }
    }

    function bind() {
        const up = el('jr-font-up');
        if (up) up.addEventListener('click', () => changeFontSize(1));
        const down = el('jr-font-down');
        if (down) down.addEventListener('click', () => changeFontSize(-1));
        const theme = el('jr-theme');
        if (theme) theme.addEventListener('click', cycleTheme);
        const close = el('jr-close');
        if (close) {
            close.addEventListener('click', () => closeWindow());
        }
        const prev = el('jr-prev');
        if (prev) {
            prev.addEventListener('click', () => {
                const target = neighbour(-1);
                if (target) openChapter(target);
            });
        }
        const next = el('jr-next');
        if (next) {
            next.addEventListener('click', () => {
                const target = neighbour(1);
                if (target) openChapter(target);
            });
        }
        const root = el('jr-root');
        if (root) {
            root.addEventListener('scroll', saveProgress, { passive: true });
        }
        document.addEventListener('keydown', (event) => {
            if (event.key === 'ArrowRight') {
                const target = neighbour(1);
                if (target) openChapter(target);
            } else if (event.key === 'ArrowLeft') {
                const target = neighbour(-1);
                if (target) openChapter(target);
            }
        });
    }

    async function boot() {
        state.api = await waitForApi();
        if (!state.api) {
            setStatus(t('error.unknown'));
            return;
        }
        const params = queryParams();
        state.novelId = params.novel || '';
        state.chapterId = params.chapter || '';
        state.token = params.w || '';
        try {
            state.translations = await state.api.get_translations() || {};
        } catch (err) {
            state.translations = {};
        }
        try {
            const settings = await state.api.get_settings();
            state.settings = (settings && settings.jjwxc) || {};
        } catch (err) {
            state.settings = {};
        }
        paintControls();
        bind();
        if (!state.novelId) {
            setStatus(t('error.unknown'));
            return;
        }
        try {
            state.detail = await state.api.jjwxc_detail(state.novelId);
        } catch (err) {
            state.detail = null;
        }
        // 找这一章；地址栏没给就在第一章里找第一个免费章
        if (!state.chapterId && state.detail && state.detail.chapters) {
            const first = state.detail.chapters.find((item) => !item.is_vip);
            if (first) state.chapterId = String(first.chapter_id);
        }
        state.index = chapterIndex();
        // 读到哪里了
        try {
            const progress = await state.api.jjwxc_progress(state.novelId);
            if (progress && progress.progress
                && String(progress.progress.chapter_id) === String(state.chapterId)) {
                state.restorePercent = Number(progress.progress.percent) || 0;
            }
        } catch (err) {
            state.restorePercent = null;
        }
        if (!state.chapterId) {
            setStatus(t('jjwxc.reader_no_chapter'));
            return;
        }
        await openChapter({ chapter_id: state.chapterId });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', boot);
    } else {
        boot();
    }
})();
