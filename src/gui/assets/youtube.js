/* YouTube 页：搜索、看视频、读评论、本地收藏的导出导入。
 *
 * YouTube 不登录。这里只做只读动作：搜索、播放、读评论；收藏写本机 JSON。
 * 没有点赞、评论输入、订阅这些按钮（后端也没有写接口）。
 *
 * 进入页面时不自动发请求：只有用户点「搜索」、打开视频、点「更多」才会
 * 问 YouTube。别在定时器或 enter() 里调用搜索，免得短时间里打一串请求。
 */
'use strict';

const youtubeState = {
    tab: 'search',
    word: '',
    page: 1,
    items: [],
    loading: false,
    exhausted: true,
    error: '',
    favorites: [],
    detail: null,
    detailFavorite: false,
    comments: [],
    continuation: '',
    commentsLoading: false,
    qualities: [],
    downloading: false,
    bound: false,
};

function ytEl(id) {
    return document.getElementById(id);
}

function ytApi() {
    return (typeof state !== 'undefined' && state.api) ? state.api : null;
}

function ytSetState(id, message) {
    const el = ytEl(id);
    if (el) el.textContent = message || '';
}

function ytToast(type, message) {
    if (!message) return;
    if (typeof showToast === 'function') showToast(type, message);
}

/** Prefer the translated error key the backend marks (e.g. rate limit). */
function ytErrorMessage(result, fallbackKey) {
    if (result && result.error_key) return t(result.error_key);
    return (result && result.error) || t(fallbackKey || 'error.unknown');
}

function ytFmtCount(value) {
    if (typeof formatPlayCount === 'function') return formatPlayCount(value);
    const n = Number(value) || 0;
    return n >= 10000 ? (n / 10000).toFixed(1) + '万' : String(n);
}

function ytFmtTime(seconds) {
    if (typeof fmtTime === 'function') return fmtTime(Number(seconds) || 0);
    const total = Math.max(0, Number(seconds) || 0);
    const m = Math.floor(total / 60);
    const s = Math.floor(total % 60);
    return `${m}:${String(s).padStart(2, '0')}`;
}

function ytMeta(item) {
    const source = item || {};
    return {
        id: source.id || '',
        title: source.title || source.name || '',
        author: source.author || source.artists || '',
        duration: Number(source.duration) || 0,
        thumbnail: source.thumbnail || source.cover_url || '',
        description: source.description || '',
    };
}

function ytSetFavorite(videoId, favorite, meta) {
    const api = ytApi();
    if (!api || typeof api.youtube_set_favorite !== 'function' || !videoId) {
        return Promise.resolve(null);
    }
    return api.youtube_set_favorite(videoId, !!favorite, meta || {}).catch(() => null);
}

function ytFavoriteButton(item, onDone) {
    const button = document.createElement('button');
    button.className = 'btn btn-sm btn-secondary yt-fav-btn';
    button.type = 'button';
    button.textContent = item.favorite ? t('youtube.unfavorite') : t('youtube.favorite');
    button.addEventListener('click', async (event) => {
        event.stopPropagation();
        const next = !item.favorite;
        button.disabled = true;
        const result = await ytSetFavorite(item.id, next, ytMeta(item));
        button.disabled = false;
        if (!result || !result.success) {
            ytToast('error', ytErrorMessage(result, 'youtube.favorite_failed'));
            return;
        }
        item.favorite = !!result.favorite;
        button.textContent = item.favorite ? t('youtube.unfavorite') : t('youtube.favorite');
        ytToast('success', item.favorite ? t('youtube.favorite_saved')
            : t('youtube.favorite_removed'));
        if (typeof onDone === 'function') onDone(item);
    });
    return button;
}

function ytCard(item, options) {
    const opts = options || {};
    const wrap = document.createElement('div');
    wrap.className = 'bili-card-wrap yt-card';
    const card = document.createElement('button');
    card.className = 'video-card';
    card.type = 'button';
    card.setAttribute('aria-label', item.title || '');
    const thumb = document.createElement('div');
    thumb.className = 'vc-thumb';
    if (item.thumbnail) {
        const image = document.createElement('img');
        image.src = item.thumbnail;
        image.alt = '';
        image.loading = 'lazy';
        image.addEventListener('error', () => { image.remove(); });
        thumb.appendChild(image);
    }
    if (item.duration) {
        const duration = document.createElement('span');
        duration.className = 'vc-dur';
        duration.textContent = ytFmtTime(item.duration);
        thumb.appendChild(duration);
    }
    card.appendChild(thumb);
    const title = document.createElement('span');
    title.className = 'vc-title';
    title.textContent = item.title || '';
    card.appendChild(title);
    const sub = document.createElement('span');
    sub.className = 'vc-sub';
    const up = document.createElement('span');
    up.className = 'vc-up';
    up.textContent = item.author || '';
    sub.appendChild(up);
    if (item.views_text) {
        const plays = document.createElement('span');
        plays.className = 'vc-plays';
        plays.textContent = item.views_text;
        sub.appendChild(plays);
    }
    card.appendChild(sub);
    card.addEventListener('click', () => {
        if (typeof opts.onOpen === 'function') opts.onOpen(item);
    });
    wrap.appendChild(card);
    const actions = document.createElement('div');
    actions.className = 'bili-card-actions';
    actions.appendChild(ytFavoriteButton(item, opts.onFavoriteChanged));
    wrap.appendChild(actions);
    return wrap;
}

function ytShowSearchState(message) {
    const box = ytEl('youtube-search-state');
    if (!box) return;
    box.textContent = message || '';
}

function ytRenderSearch() {
    const grid = ytEl('youtube-results');
    const more = ytEl('btn-youtube-more');
    if (!grid) return;
    grid.innerHTML = '';
    youtubeState.items.forEach((item) => {
        grid.appendChild(ytCard(item, {
            onOpen: ytOpenVideo,
            onFavoriteChanged: () => {},
        }));
    });
    if (more) {
        more.hidden = youtubeState.loading || youtubeState.exhausted
            || !youtubeState.items.length;
        more.textContent = youtubeState.loading
            ? t('youtube.loading') : t('youtube.load_more');
        more.disabled = youtubeState.loading;
    }
    if (youtubeState.error) {
        ytShowSearchState(youtubeState.error);
    } else if (!youtubeState.loading && !youtubeState.items.length
               && youtubeState.word) {
        ytShowSearchState(t('youtube.no_results'));
    } else if (!youtubeState.loading && !youtubeState.items.length) {
        ytShowSearchState(t('youtube.search_empty'));
    } else {
        ytShowSearchState('');
    }
}

async function ytSearch(more) {
    const input = ytEl('youtube-search-input');
    const word = input ? input.value.trim() : '';
    if (!more && !word) {
        ytToast('warning', t('player.search_empty'));
        return;
    }
    if (youtubeState.loading) return;
    const api = ytApi();
    if (!api || typeof api.youtube_search !== 'function') {
        youtubeState.error = t('error.unknown');
        ytRenderSearch();
        return;
    }
    if (!more) {
        youtubeState.word = word;
        youtubeState.page = 1;
        youtubeState.items = [];
        youtubeState.exhausted = false;
        youtubeState.error = '';
    }
    youtubeState.loading = true;
    ytRenderSearch();
    try {
        const result = await api.youtube_search(youtubeState.word, youtubeState.page);
        if (!result || !result.success) {
            youtubeState.error = ytErrorMessage(result, 'error.network');
            youtubeState.loading = false;
            ytRenderSearch();
            return;
        }
        const items = result.results || [];
        youtubeState.items = youtubeState.page === 1
            ? items : youtubeState.items.concat(items);
        youtubeState.exhausted = !result.has_more;
        youtubeState.page += 1;
        youtubeState.error = '';
        youtubeState.loading = false;
        ytRenderSearch();
    } catch (err) {
        youtubeState.error = t('error.network');
        youtubeState.loading = false;
        ytRenderSearch();
    }
}

function ytUpdateDetailFavoriteButton() {
    const button = ytEl('btn-youtube-video-favorite');
    if (!button || !youtubeState.detail) return;
    button.textContent = youtubeState.detailFavorite
        ? t('youtube.unfavorite') : t('youtube.favorite');
}

function ytRenderComments() {
    const list = ytEl('youtube-comments');
    const more = ytEl('btn-youtube-comments-more');
    if (!list) return;
    list.innerHTML = '';
    youtubeState.comments.forEach((comment) => {
        const row = document.createElement('div');
        row.className = 'yt-comment';
        const head = document.createElement('div');
        head.className = 'yt-comment-head';
        const author = document.createElement('span');
        author.className = 'yt-comment-author';
        author.textContent = comment.author || '';
        head.appendChild(author);
        if (comment.is_creator) {
            const badge = document.createElement('span');
            badge.className = 'yt-comment-badge';
            badge.textContent = t('youtube.creator_badge');
            head.appendChild(badge);
        }
        if (comment.published) {
            const when = document.createElement('span');
            when.className = 'yt-comment-time';
            when.textContent = comment.published;
            head.appendChild(when);
        }
        row.appendChild(head);
        const body = document.createElement('div');
        body.className = 'yt-comment-text';
        body.textContent = comment.text || '';
        row.appendChild(body);
        const foot = document.createElement('div');
        foot.className = 'yt-comment-foot';
        const likes = document.createElement('span');
        likes.textContent = t('youtube.likes', { count: comment.likes || '0' });
        foot.appendChild(likes);
        if (comment.replies && comment.replies !== '0') {
            const replies = document.createElement('span');
            replies.textContent = t('youtube.replies', { count: comment.replies });
            foot.appendChild(replies);
        }
        row.appendChild(foot);
        list.appendChild(row);
    });
    if (more) {
        more.hidden = youtubeState.commentsLoading
            || !youtubeState.continuation || !youtubeState.detail;
        more.textContent = youtubeState.commentsLoading
            ? t('youtube.loading') : t('youtube.comments_load_more');
        more.disabled = youtubeState.commentsLoading;
    }
    const stateBox = ytEl('youtube-comments-state');
    if (stateBox) {
        if (youtubeState.commentsError) stateBox.textContent = youtubeState.commentsError;
        else if (!youtubeState.commentsLoading && youtubeState.detail
                 && !youtubeState.comments.length && !youtubeState.continuation
                 && youtubeState.commentsLoaded) {
            stateBox.textContent = t('youtube.comments_empty');
        } else if (youtubeState.commentsLoading && !youtubeState.comments.length) {
            stateBox.textContent = t('youtube.loading');
        } else {
            stateBox.textContent = '';
        }
    }
}

async function ytLoadComments(more) {
    if (!youtubeState.detail || youtubeState.commentsLoading) return;
    const api = ytApi();
    if (!api || typeof api.youtube_comments !== 'function') return;
    if (more && !youtubeState.continuation) return;
    youtubeState.commentsLoading = true;
    youtubeState.commentsError = '';
    ytRenderComments();
    try {
        const result = await api.youtube_comments(
            youtubeState.detail.id, more ? youtubeState.continuation : '');
        if (!result || !result.success) {
            youtubeState.commentsError = ytErrorMessage(
                result, 'youtube.comments_failed');
            youtubeState.commentsLoading = false;
            youtubeState.commentsLoaded = true;
            ytRenderComments();
            return;
        }
        const incoming = result.comments || [];
        youtubeState.comments = more ? youtubeState.comments.concat(incoming) : incoming;
        youtubeState.continuation = result.continuation || '';
        youtubeState.commentsLoaded = true;
        youtubeState.commentsLoading = false;
        ytRenderComments();
    } catch (err) {
        youtubeState.commentsError = t('youtube.comments_failed');
        youtubeState.commentsLoaded = true;
        youtubeState.commentsLoading = false;
        ytRenderComments();
    }
}

/** Stop the player and forget the open video. */
function ytClosePlayer() {
    youtubeState.detailRequest = (youtubeState.detailRequest || 0) + 1;
    const video = ytEl('youtube-video');
    if (video) {
        try { video.pause(); } catch (err) { /* not playing */ }
        video.removeAttribute('src');
        try { video.load(); } catch (err) { /* test DOM */ }
    }
    youtubeState.detail = null;
    youtubeState.comments = [];
    youtubeState.continuation = '';
    youtubeState.commentsError = '';
    youtubeState.commentsLoaded = false;
    if (typeof closeModal === 'function') closeModal('youtube-player-modal');
}

/* --------------------------------------------------------- download (yt-dlp) */

/** Fill the quality dropdown: "best" first, then every height YouTube offers. */
function ytRenderDownloadQuality(qualities) {
    const select = ytEl('youtube-download-quality');
    if (!select) return;
    select.innerHTML = '';
    const best = document.createElement('option');
    best.value = '0';
    best.textContent = t('youtube.download_best');
    select.appendChild(best);
    (qualities || []).forEach((entry) => {
        const height = parseInt(entry && entry.height, 10) || 0;
        if (!height) return;
        const option = document.createElement('option');
        option.value = String(height);
        option.textContent = (entry.label || (height + 'p'));
        select.appendChild(option);
    });
    select.value = '0';
}

/** Show one progress event (or the local "starting" state) in the modal. */
function ytRenderDownloadProgress(payload) {
    const row = ytEl('youtube-download-row');
    const fill = ytEl('youtube-download-fill');
    const status = ytEl('youtube-download-status');
    const cancel = ytEl('btn-youtube-download-cancel');
    if (!row || !status) return;
    const p = payload || {};
    const kind = String(p.status || 'downloading');
    const percent = Math.max(0, Math.min(100, Number(p.progress) || 0));
    row.hidden = false;
    if (fill) fill.style.width = percent + '%';
    if (cancel) cancel.hidden = !(kind === 'downloading' || kind === 'merging');
    if (kind === 'downloading') {
        const stage = p.stage === 'video' ? t('youtube.download_stage_video') : '';
        const bytes = p.total
            ? ' · ' + ytFmtCount(p.downloaded) + ' / ' + ytFmtCount(p.total)
            : '';
        status.textContent = (stage ? stage + ' ' : '') + Math.round(percent) + '%' + bytes;
    } else if (kind === 'merging') {
        status.textContent = t('youtube.download_merging');
    } else if (kind === 'completed') {
        status.textContent = t('youtube.download_done');
        ytToast('success', t('youtube.download_done'));
    } else if (kind === 'cancelled') {
        status.textContent = t('youtube.download_cancelled');
    } else if (kind === 'failed') {
        status.textContent = p.message || t('youtube.download_failed');
        ytToast('error', p.message || t('youtube.download_failed'));
    }
}

async function ytStartDownload() {
    const detail = youtubeState.detail;
    const api = ytApi();
    if (!detail || !detail.id) return;
    if (!api || typeof api.youtube_download !== 'function') {
        ytToast('error', t('error.unknown'));
        return;
    }
    if (youtubeState.downloading) return;
    const select = ytEl('youtube-download-quality');
    const quality = select ? (parseInt(select.value, 10) || 0) : 0;
    youtubeState.downloading = true;
    ytRenderDownloadProgress({ status: 'downloading', progress: 0 });
    let result = null;
    try {
        result = await api.youtube_download(detail.id, quality, {
            title: detail.title || '',
        });
    } catch (err) {
        result = { success: false, message: String(err && err.message || err) };
    }
    youtubeState.downloading = false;
    if (!result || !result.success) {
        if (result && result.cancelled) {
            ytRenderDownloadProgress({ status: 'cancelled' });
        } else {
            ytRenderDownloadProgress({
                status: 'failed',
                message: (result && result.message) || t('youtube.download_failed'),
            });
        }
    }
}

async function ytCancelDownload() {
    const api = ytApi();
    if (!api || typeof api.youtube_cancel_download !== 'function') return;
    try {
        await api.youtube_cancel_download('');
    } catch (err) { /* the running call reports its own outcome */ }
}

function ytRenderPlayerMeta(video, item) {
    const name = ytEl('youtube-video-name');
    const meta = ytEl('youtube-player-meta');
    if (name) name.textContent = video.title || item.title || '';
    if (!meta) return;
    meta.textContent = '';
    const author = document.createElement('span');
    author.textContent = video.author || item.author || '';
    meta.appendChild(author);
    const duration = Number(video.duration || item.duration) || 0;
    if (duration) {
        const length = document.createElement('span');
        length.textContent = ytFmtTime(duration);
        meta.appendChild(length);
    }
    if (video.views) {
        const views = document.createElement('span');
        views.textContent = t('youtube.views', { count: ytFmtCount(video.views) });
        meta.appendChild(views);
    }
}

async function ytOpenVideo(item) {
    if (!item || !item.id) return;
    const api = ytApi();
    if (!api || typeof api.youtube_video !== 'function') {
        ytToast('error', t('error.unknown'));
        return;
    }
    youtubeState.detail = ytMeta(item);
    youtubeState.detailFavorite = !!item.favorite;
    youtubeState.detailRequest = (youtubeState.detailRequest || 0) + 1;
    const requestId = youtubeState.detailRequest;
    youtubeState.comments = [];
    youtubeState.continuation = '';
    youtubeState.commentsError = '';
    youtubeState.commentsLoaded = false;
    youtubeState.commentsLoading = false;
    const status = ytEl('youtube-player-status');
    const meta = ytEl('youtube-player-meta');
    if (status) status.textContent = t('youtube.loading');
    if (meta) meta.textContent = '';
    ytRenderComments();
    ytUpdateDetailFavoriteButton();
    if (typeof openModal === 'function') openModal('youtube-player-modal');
    let result;
    try {
        result = await api.youtube_video(item.id);
    } catch (err) {
        if (requestId !== youtubeState.detailRequest) return;
        if (status) status.textContent = t('youtube.play_failed');
        return;
    }
    // Esc/tab switch/another card may have closed or replaced this request.
    if (requestId !== youtubeState.detailRequest) return;
    if (!result || !result.success) {
        if (status) status.textContent = ytErrorMessage(result, 'youtube.play_failed');
        return;
    }
    const video = result.video || {};
    const stream = result.stream || {};
    youtubeState.detail = Object.assign({}, youtubeState.detail, video);
    youtubeState.detailFavorite = !!video.favorite;
    youtubeState.qualities = Array.isArray(result.qualities) ? result.qualities : [];
    ytRenderDownloadQuality(youtubeState.qualities);
    const downloadRow = ytEl('youtube-download-row');
    if (downloadRow) downloadRow.hidden = true;
    ytRenderPlayerMeta(youtubeState.detail, item);
    ytUpdateDetailFavoriteButton();
    const videoEl = ytEl('youtube-video');
    if (stream.available && stream.url && videoEl) {
        videoEl.src = stream.url;
        try { videoEl.load(); } catch (err) { /* test DOM */ }
        if (status) status.textContent = '';
        const started = videoEl.play();
        if (started && typeof started.catch === 'function') started.catch(() => {});
    } else if (status) {
        status.textContent = t('youtube.no_stream');
    }
    ytLoadComments(false);
}

function ytRenderFavorites() {
    const grid = ytEl('youtube-favorites');
    const box = ytEl('youtube-favorites-state');
    if (!grid) return;
    grid.innerHTML = '';
    youtubeState.favorites.forEach((item) => {
        grid.appendChild(ytCard(item, {
            onOpen: ytOpenVideo,
            onFavoriteChanged: () => ytLoadFavorites(),
        }));
    });
    if (box) {
        box.textContent = youtubeState.favorites.length
            ? '' : t('youtube.favorites_empty');
    }
}

async function ytLoadFavorites() {
    const api = ytApi();
    if (!api || typeof api.youtube_favorites !== 'function') {
        ytRenderFavorites();
        return;
    }
    try {
        const result = await api.youtube_favorites();
        youtubeState.favorites = (result && result.items) || [];
    } catch (err) {
        youtubeState.favorites = [];
    }
    ytRenderFavorites();
}

function ytSetTab(tab) {
    youtubeState.tab = tab === 'favorites' ? 'favorites' : 'search';
    document.querySelectorAll('#youtube-tabs [data-youtube-tab]').forEach((button) => {
        const active = button.dataset.youtubeTab === youtubeState.tab;
        button.classList.toggle('is-active', active);
        button.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    const searchSeg = ytEl('youtube-seg-search');
    const favSeg = ytEl('youtube-seg-favorites');
    if (searchSeg) searchSeg.hidden = youtubeState.tab !== 'search';
    if (favSeg) favSeg.hidden = youtubeState.tab !== 'favorites';
    if (youtubeState.tab === 'favorites') ytLoadFavorites();
}

const YouTubeUI = {
    init() {
        if (youtubeState.bound) return;
        youtubeState.bound = true;
        const back = ytEl('btn-youtube-back');
        if (back) back.addEventListener('click', () => {
            if (typeof backToHome === 'function') backToHome();
        });
        const tabs = ytEl('youtube-tabs');
        if (tabs) {
            tabs.addEventListener('click', (event) => {
                const button = event.target.closest('[data-youtube-tab]');
                if (button) ytSetTab(button.dataset.youtubeTab);
            });
        }
        const search = ytEl('btn-youtube-search');
        if (search) search.addEventListener('click', () => ytSearch(false));
        const input = ytEl('youtube-search-input');
        if (input) {
            input.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    ytSearch(false);
                }
            });
        }
        const more = ytEl('btn-youtube-more');
        if (more) more.addEventListener('click', () => ytSearch(true));
        const commentsMore = ytEl('btn-youtube-comments-more');
        if (commentsMore) {
            commentsMore.addEventListener('click', () => ytLoadComments(true));
        }
        const downloadButton = ytEl('btn-youtube-download');
        if (downloadButton) downloadButton.addEventListener('click', () => ytStartDownload());
        const downloadCancel = ytEl('btn-youtube-download-cancel');
        if (downloadCancel) downloadCancel.addEventListener('click', () => ytCancelDownload());
        const favButton = ytEl('btn-youtube-video-favorite');
        if (favButton) {
            favButton.addEventListener('click', async () => {
                if (!youtubeState.detail) return;
                const next = !youtubeState.detailFavorite;
                const result = await ytSetFavorite(
                    youtubeState.detail.id, next, ytMeta(youtubeState.detail));
                if (!result || !result.success) {
                    ytToast('error', ytErrorMessage(result, 'youtube.favorite_failed'));
                    return;
                }
                youtubeState.detailFavorite = !!result.favorite;
                youtubeState.detail.favorite = youtubeState.detailFavorite;
                ytUpdateDetailFavoriteButton();
                ytToast('success', youtubeState.detailFavorite
                    ? t('youtube.favorite_saved') : t('youtube.favorite_removed'));
                ytLoadFavorites();
            });
        }
        const exportButton = ytEl('btn-youtube-export');
        if (exportButton) {
            exportButton.addEventListener('click', async () => {
                const api = ytApi();
                if (!api || typeof api.youtube_export_favorites !== 'function') return;
                try {
                    const result = await api.youtube_export_favorites();
                    if (result && result.success) {
                        ytToast('success', t('youtube.export_done', {
                            count: result.count || 0,
                        }));
                    } else if (result && !result.cancelled && result.message) {
                        ytToast('error', result.message);
                    }
                } catch (err) {
                    ytToast('error', t('youtube.export_failed'));
                }
            });
        }
        const importButton = ytEl('btn-youtube-import');
        if (importButton) {
            importButton.addEventListener('click', async () => {
                const api = ytApi();
                if (!api || typeof api.youtube_import_favorites !== 'function') return;
                try {
                    const result = await api.youtube_import_favorites();
                    if (result && result.success) {
                        ytToast('success', t('youtube.import_done', {
                            added: result.added || 0,
                        }));
                        await ytLoadFavorites();
                    } else if (result && !result.cancelled) {
                        ytToast('error', ytErrorMessage(result, 'youtube.import_failed'));
                    }
                } catch (err) {
                    ytToast('error', t('youtube.import_failed'));
                }
            });
        }
        document.querySelectorAll('[data-close="youtube-player-modal"]').forEach((el) => {
            el.addEventListener('click', () => ytClosePlayer());
        });
        document.addEventListener('keydown', (event) => {
            if (event.key !== 'Escape') return;
            // The app-wide Esc handler may hide the modal before this runs,
            // so don't gate on visibility: stop whenever a video is open.
            if (youtubeState.detail) ytClosePlayer();
        }, true);
        ytSetTab('search');
        ytRenderSearch();
    },
    enter() {
        // 只刷新本地内容，绝不在这里自动搜 YouTube。
        if (youtubeState.tab === 'favorites') ytLoadFavorites();
        if (youtubeState.tab === 'search') ytRenderSearch();
    },
    /** 后端推来的下载进度；app.js 的 onYoutubeDownloadProgress 转到这里。 */
    onDownloadProgress(payload) {
        if (!payload) return;
        ytRenderDownloadProgress(payload);
        if (payload.status === 'completed' || payload.status === 'failed'
            || payload.status === 'cancelled') {
            youtubeState.downloading = false;
        }
    },
};

window.YouTubeUI = YouTubeUI;
