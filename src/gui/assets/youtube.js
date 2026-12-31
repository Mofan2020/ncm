/* YouTube 页：搜索、粘贴链接下载、本地收藏的导出导入。
 *
 * YouTube 不登录，也不在应用里播放。搜索结果给出标题、封面、作者和时长，
 * 点卡片或「下载」按钮就交给 yt-dlp 保存到下载目录；也可以把视频链接直接
 * 粘到输入框里下载。yt-dlp 有一份内置的，用户还可以在页面顶部单独更新它，
 * 不需要升级整个应用。
 *
 * 进入页面时不自动搜索：只有用户点「搜索」或「加载更多」才会问 YouTube。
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
    downloading: false,
    downloadTitle: '',
    lastDownloadStatus: '',
    ytdlpBusy: false,
    ytdlpStatus: null,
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
    return (result && (result.error || result.message)) || t(fallbackKey || 'error.unknown');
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

function ytDownloadButton(item) {
    const button = document.createElement('button');
    button.className = 'btn btn-sm btn-primary yt-download-btn';
    button.type = 'button';
    button.textContent = t('youtube.download');
    button.disabled = !!youtubeState.downloading;
    button.addEventListener('click', (event) => {
        event.stopPropagation();
        ytStartDownload(item);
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
        ytStartDownload(item);
    });
    wrap.appendChild(card);
    const actions = document.createElement('div');
    actions.className = 'bili-card-actions yt-card-actions';
    actions.appendChild(ytDownloadButton(item));
    actions.appendChild(ytFavoriteButton(item, opts.onFavoriteChanged));
    wrap.appendChild(actions);
    return wrap;
}

function ytShowSearchState(message) {
    const box = ytEl('youtube-search-state');
    if (!box) return;
    box.textContent = message || '';
}

function ytRenderDownloadProgress(payload) {
    const row = ytEl('youtube-download-row');
    const fill = ytEl('youtube-download-fill');
    const status = ytEl('youtube-download-status');
    const cancel = ytEl('btn-youtube-download-cancel');
    if (!row || !status) return;
    const p = payload || {};
    const kind = String(p.status || 'downloading');
    const percent = Math.max(0, Math.min(100, Number(p.progress) || 0));
    const title = String(p.title || youtubeState.downloadTitle || '').trim();
    const label = title ? title.slice(0, 64) + ' · ' : '';
    row.hidden = false;
    if (fill) fill.style.width = percent + '%';
    if (cancel) cancel.hidden = !(kind === 'downloading' || kind === 'merging');
    if (kind === 'downloading') {
        const stage = p.stage === 'video' ? t('youtube.download_stage_video') : '';
        const bytes = p.total
            ? ' · ' + ytFmtCount(p.downloaded) + ' / ' + ytFmtCount(p.total)
            : '';
        status.textContent = label + (stage ? stage + ' ' : '') + Math.round(percent) + '%' + bytes;
    } else if (kind === 'merging') {
        status.textContent = label + t('youtube.download_merging');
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

/** 下载一条搜索结果，或者用户粘贴的链接。 */
async function ytStartDownload(item, urlOverride) {
    const source = item || {};
    const videoId = String(source.id || '').trim();
    const link = String(urlOverride || source.url || '').trim();
    const title = String(source.title || '').trim();
    if (!videoId && !link) return;
    const api = ytApi();
    if (!api || typeof api.youtube_download !== 'function') {
        ytToast('error', t('error.unknown'));
        return;
    }
    if (youtubeState.downloading) {
        ytToast('warning', t('youtube.download_busy'));
        return;
    }
    youtubeState.downloading = true;
    youtubeState.downloadTitle = title || link;
    youtubeState.lastDownloadStatus = 'downloading';
    ytRenderDownloadProgress({ status: 'downloading', progress: 0, title: youtubeState.downloadTitle });
    let result = null;
    try {
        result = await api.youtube_download(videoId, 0, { title }, link);
    } catch (err) {
        result = { success: false, message: String(err && err.message || err) };
    }
    youtubeState.downloading = false;
    if (!result || !result.success) {
        const cancelled = !!(result && result.cancelled);
        const status = cancelled ? 'cancelled' : 'failed';
        if (youtubeState.lastDownloadStatus !== status) {
            youtubeState.lastDownloadStatus = status;
            if (cancelled) {
                ytRenderDownloadProgress({ status: 'cancelled' });
            } else {
                ytRenderDownloadProgress({
                    status: 'failed',
                    message: (result && result.message) || t('youtube.download_failed'),
                });
            }
        }
    } else if (youtubeState.lastDownloadStatus !== 'completed') {
        youtubeState.lastDownloadStatus = 'completed';
        ytRenderDownloadProgress({ status: 'completed', progress: 100, title });
    }
}

async function ytDownloadFromUrl() {
    const input = ytEl('youtube-url-input');
    const raw = input ? input.value.trim() : '';
    if (!raw) {
        ytToast('warning', t('youtube.url_required'));
        return;
    }
    await ytStartDownload({ id: '', title: '', url: raw }, raw);
}

async function ytCancelDownload() {
    const api = ytApi();
    if (!api || typeof api.youtube_cancel_download !== 'function') return;
    try {
        await api.youtube_cancel_download('');
    } catch (err) { /* the running call reports its own outcome */ }
}

function ytRenderSearch() {
    const grid = ytEl('youtube-results');
    const more = ytEl('btn-youtube-more');
    if (!grid) return;
    grid.innerHTML = '';
    youtubeState.items.forEach((item) => {
        grid.appendChild(ytCard(item, {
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

function ytRenderFavorites() {
    const grid = ytEl('youtube-favorites');
    const box = ytEl('youtube-favorites-state');
    if (!grid) return;
    grid.innerHTML = '';
    youtubeState.favorites.forEach((item) => {
        grid.appendChild(ytCard(item, {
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

/* ---------------------------------------------------------------- yt-dlp */

function ytRenderYtdlpStatus(status) {
    const box = ytEl('youtube-ytdlp-status');
    if (!box) return;
    const data = status || {};
    const version = String(data.version || data.bundled_version || '').trim();
    const active = data.active === 'managed' ? 'managed' : 'bundled';
    if (!version) {
        box.textContent = t('youtube.ytdlp_status_unavailable');
        return;
    }
    box.textContent = t(active === 'managed'
        ? 'youtube.ytdlp_status_managed' : 'youtube.ytdlp_status_bundled', { version });
}

async function ytLoadYtdlpStatus() {
    const api = ytApi();
    if (!api || typeof api.youtube_ytdlp_status !== 'function') return;
    try {
        const result = await api.youtube_ytdlp_status();
        if (result && result.success !== false) {
            youtubeState.ytdlpStatus = result;
            ytRenderYtdlpStatus(result);
        }
    } catch (err) {
        const box = ytEl('youtube-ytdlp-status');
        if (box) box.textContent = t('youtube.ytdlp_status_unavailable');
    }
}

async function ytUpdateYtdlp() {
    const api = ytApi();
    const button = ytEl('btn-youtube-ytdlp-update');
    if (!api || typeof api.youtube_ytdlp_update !== 'function' || youtubeState.ytdlpBusy) {
        return;
    }
    youtubeState.ytdlpBusy = true;
    if (button) button.disabled = true;
    const box = ytEl('youtube-ytdlp-status');
    if (box) box.textContent = t('youtube.ytdlp_checking');
    let result = null;
    try {
        result = await api.youtube_ytdlp_update();
    } catch (err) {
        result = { success: false, error: String(err && err.message || err) };
    }
    youtubeState.ytdlpBusy = false;
    if (button) button.disabled = false;
    if (result && result.success) {
        if (result.up_to_date) {
            ytToast('success', t('youtube.ytdlp_up_to_date', {
                version: result.version || '',
            }));
        } else {
            ytToast('success', t('youtube.ytdlp_updated', {
                version: result.version || '',
            }));
        }
        await ytLoadYtdlpStatus();
    } else {
        ytToast('error', ytErrorMessage(result, 'youtube.ytdlp_update_failed'));
        await ytLoadYtdlpStatus();
    }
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
        const urlDownload = ytEl('btn-youtube-url-download');
        if (urlDownload) urlDownload.addEventListener('click', () => ytDownloadFromUrl());
        const urlInput = ytEl('youtube-url-input');
        if (urlInput) {
            urlInput.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') {
                    event.preventDefault();
                    ytDownloadFromUrl();
                }
            });
        }
        const downloadCancel = ytEl('btn-youtube-download-cancel');
        if (downloadCancel) downloadCancel.addEventListener('click', () => ytCancelDownload());
        const ytdlpUpdate = ytEl('btn-youtube-ytdlp-update');
        if (ytdlpUpdate) ytdlpUpdate.addEventListener('click', () => ytUpdateYtdlp());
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
        ytSetTab('search');
        ytRenderSearch();
        ytLoadYtdlpStatus();
    },
    enter() {
        // 只刷新本地内容，绝不在这里自动搜 YouTube。
        if (youtubeState.tab === 'favorites') ytLoadFavorites();
        if (youtubeState.tab === 'search') ytRenderSearch();
        ytLoadYtdlpStatus();
    },
    /** 后端推来的下载进度；app.js 的 onYoutubeDownloadProgress 转到这里。 */
    onDownloadProgress(payload) {
        if (!payload) return;
        youtubeState.lastDownloadStatus = String(payload.status || '');
        if (payload.title) youtubeState.downloadTitle = String(payload.title);
        ytRenderDownloadProgress(payload);
        if (payload.status === 'completed' || payload.status === 'failed'
            || payload.status === 'cancelled') {
            youtubeState.downloading = false;
        }
    },
    /** 后端推来的独立 yt-dlp 更新进度。 */
    onYtdlpProgress(payload) {
        if (!payload) return;
        const box = ytEl('youtube-ytdlp-status');
        if (!box) return;
        const status = String(payload.status || '');
        const percent = Math.max(0, Math.min(100, Number(payload.progress) || 0));
        if (status === 'checking') {
            box.textContent = t('youtube.ytdlp_checking');
        } else if (status === 'downloading') {
            box.textContent = t('youtube.ytdlp_downloading', { progress: Math.round(percent) });
        } else if (status === 'failed' && payload.error) {
            box.textContent = String(payload.error);
        }
    },
};

window.YouTubeUI = YouTubeUI;
