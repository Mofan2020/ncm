/**
 * SkycMedia - the Bilibili player window.
 *
 * The video plays in a window of its own, so the main window stays usable
 * while it runs.  This file is the whole of that window: it asks the backend
 * for the streams, the danmaku and the comments, and it draws them.
 *
 * The backend is reached through the same bridge as the main window
 * (``window.pywebview.api``), so every method used here also exists in the
 * main interface.
 */
'use strict';

(function () {
    /** Everything the window needs to know about the video it shows. */
    const state = {
        api: null,
        translations: {},
        mediaBase: '',
        bvid: '',
        page: 1,
        quality: 0,
        /** 正在放的是哪一集（分P 的 cid）；0 = 视频自己的默认集。 */
        cid: 0,
        streams: null,
        danmaku: [],
        danmakuCursor: 0,
        danmakuOn: true,
        danmakuSize: 18,
        danmakuOpacity: 0.9,
        /** The colour every danmaku is drawn in; -1 keeps the sender's. */
        danmakuColor: -1,
        /** How long a scrolling danmaku takes to cross the picture. */
        danmakuSpeed: 8,
        /** The part of the picture the danmaku may use. */
        danmakuArea: 'full',
        /** "normal", "block" or "precise". */
        danmakuMode: 'normal',
        /** How many fixed danmaku are on the picture, per position. */
        danmakuFixed: { top: 0, bottom: 0 },
        resumePlayback: true,
        /** Whether the lossless track is wanted for the next playback. */
        hiresDefault: false,
        /** What the user switched to for this video (null = follow the setting). */
        hiresOverride: null,
        stat: {},
        liked: false,
        coinGiven: 0,
        comments: [],
        commentPage: 1,
        commentHasMore: false,
        commentLoading: false,
        // The likes this account gave, by rpid of the comment.
        likedComments: {},
        // The threads that were opened: the replies, by rpid of the comment
        // on top of the thread.
        expandedReplies: {},
        // The threads that are being read at the moment.
        expandingReplies: {},
        // The comment the next message answers.
        replyTo: null,
        // The comments that are already on the picture, so a reply that
        // comes twice is drawn once.
        drawnComments: new Set(),
        live: [],
        rows: []
    };

    /** The danmaku that are on the picture at the moment. */
    const LIVE_SECONDS = 8;

    function el(id) {
        return document.getElementById(id);
    }

    /** The translation of a key; the key itself when it is missing. */
    function t(key, params) {
        let text = state.translations[key];
        if (typeof text !== 'string' || !text) text = key;
        if (params) {
            Object.keys(params).forEach((name) => {
                text = text.split('{' + name + '}').join(String(params[name]));
            });
        }
        return text;
    }

    /**
     * The translation of a key, or nothing when the catalogue does not know it.
     *
     * The window paints its labels before the translations arrive.  Writing
     * the key itself would put "bili.coin" on the button, so an unknown key
     * leaves the label empty until the catalogue shows up.
     */
    function label(key, params) {
        const text = state.translations[key];
        if (typeof text !== 'string' || !text) return '';
        if (!params) return text;
        return Object.keys(params).reduce(
            (out, name) => out.split('{' + name + '}').join(String(params[name])),
            text);
    }

    /**
     * Whether the bridge is not just there but *callable*.
     *
     * pywebview creates ``window.pywebview.api`` as an object first and
     * injects the methods into it a moment later.  Polling for the object
     * alone therefore returns a handle whose every call resolves to
     * ``undefined``: the window then has no translations (buttons keep empty
     * labels), no quality list, an empty comment panel and no streams.  That
     * is exactly the "only sound, no picture" window that was reported.
     * The main window has always checked for a real method; this one did not.
     */
    function apiReady() {
        return !!(window.pywebview && window.pywebview.api
            && typeof window.pywebview.api.get_settings === 'function');
    }

    /** Wait for the pywebview bridge; it is injected after the page loads. */
    function waitForApi(deadline) {
        return new Promise((resolve) => {
            const started = Date.now();
            const check = () => {
                if (apiReady()) {
                    resolve(window.pywebview.api);
                    return;
                }
                if (Date.now() - started > (deadline || 20000)) {
                    resolve(null);
                    return;
                }
                setTimeout(check, 60);
            };
            check();
        });
    }

    /** Put the fixed labels of the window in place. */
    function applyStaticText() {
        const title = label('bili.window_title');
        if (title) document.title = title;
        setLabel('bp-page-label', 'bili.pages');
        setLabel('bp-quality-label', 'bili.quality');
        setLabel('bp-danmaku-label', 'bili.settings_danmaku');
        setLabel('bp-size-label', 'bili.settings_danmaku_size');
        setLabel('bp-opacity-label', 'bili.settings_danmaku_opacity');
        setLabel('bp-danmaku-send', 'bili.danmaku_send');
        setLabel('bp-comment-send', 'bili.comment_send');
        setPlaceholder('bp-comment-input', 'bili.comment_placeholder');
        setPlaceholder('bp-danmaku-input', 'bili.danmaku_placeholder');
        setLabel('bp-tab-comments', 'bili.comments');
        setLabel('bp-tab-danmaku', 'bili.danmaku');
        setLabel('bp-like', 'bili.like');
        setLabel('bp-coin', 'bili.coin');
        setLabel('bp-favorite', 'bili.favorite_add');
        setLabel('bp-coin-one', 'bili.coin_one');
        setLabel('bp-coin-two', 'bili.coin_two');
        setLabel('bp-fav-title', 'bili.favorite_pick');
        setPlaceholder('bp-fav-new-title', 'bili.folder_create_title');
        setLabel('bp-fav-new-private-label', 'bili.folder_private');
        setLabel('bp-fav-new-create', 'bili.folder_create');
        el('bp-close').textContent = '×';
        const closeTitle = label('bili.close_player');
        if (closeTitle) el('bp-close').setAttribute('title', closeTitle);
    }

    /**
     * Write a label into an element.
     *
     * An unknown key leaves the element alone: the window paints itself
     * before the catalogue arrives, and a button that reads "bili.coin" is
     * worse than a button that is still empty.
     */
    function setLabel(id, key) {
        const node = el(id);
        if (!node) return;
        const text = label(key);
        if (!text) return;
        node.textContent = text;
    }

    /** The same for a placeholder. */
    function setPlaceholder(id, key) {
        const node = el(id);
        if (!node) return;
        const text = label(key);
        if (!text) return;
        node.setAttribute('placeholder', text);
    }

    /** The status of the player, in the words of the interface. */
    function setStatus(code) {
        const node = el('bp-status');
        if (!node) return;
        const keys = {
            connecting: 'bili.status_connecting',
            buffering: 'bili.buffering',
            ready: 'bili.video_ready',
            streaming: 'bili.streaming',
            error: 'bili.video_error',
            audio_only: 'bili.audio_only'
        };
        node.textContent = t(keys[code] || 'bili.buffering');
        node.className = 'bp-status' + (code === 'error' ? ' is-error' : '');
    }

    /**
     * The overlay on top of the picture.
     *
     * Without it the window is a black rectangle for as long as the backend
     * takes to answer, and a failure is a single red word in the corner.  The
     * overlay says what is happening, and when it goes wrong it offers the one
     * thing the user actually wants: a way to try again.
     */
    let overlay = null;

    function ensureOverlay() {
        if (overlay || !window.BiliOverlay) return overlay;
        overlay = window.BiliOverlay.createOverlay({
            t: t,
            onRetry: () => {
                overlay.hide();
                loadStreams(state.quality);
            }
        });
        return overlay;
    }

    /** Paint a state over the picture. */
    function showOverlay(kind, detailKey) {
        const view = ensureOverlay();
        if (view) view.show(kind, detailKey);
    }

    /** Take the overlay away. */
    function hideOverlay() {
        if (overlay) overlay.hide();
    }

    /** The URL of a Bilibili picture, through the loopback proxy. */
    function imageSrc(url) {
        const raw = String(url || '').trim();
        if (!raw) return '';
        if (!raw.startsWith('http://') && !raw.startsWith('https://')) return raw;
        if (!state.mediaBase) return '';
        return state.mediaBase + '/bili?u=' + encodeURIComponent(raw);
    }

    /* -------------------------------------------------------------- the video */

    /** The quality list of the video that is playing. */
    function renderQualities(streams) {
        const select = el('bp-quality');
        if (!select) return;
        select.innerHTML = '';
        const auto = document.createElement('option');
        auto.value = '0';
        auto.textContent = t('bili.quality_auto');
        select.appendChild(auto);
        const offered = ['0'];
        (streams.qualities || []).forEach((quality) => {
            if (!quality || !quality.available) return;
            const option = document.createElement('option');
            option.value = String(quality.id);
            option.textContent = quality.name || String(quality.id);
            select.appendChild(option);
            offered.push(option.value);
        });
        // 名单里没有请求的画质时，显示真正在播的那个，而不是回到「自动」。
        const wanted = String(state.quality || 0);
        const played = String(Number(streams.picked_quality) || 0);
        if (offered.indexOf(wanted) >= 0) select.value = wanted;
        else if (played !== '0' && offered.indexOf(played) >= 0) select.value = played;
        else select.value = '0';
    }

    /**
     * The Hi-Res switch.
     *
     * It only appears when the video carries a lossless track.  A video that
     * has one but the account may not have it (the track is a member
     * privilege) shows the switch greyed out with the reason, so the user
     * learns why the sound is not the one they asked for.
     */
    function renderHires(streams) {
        const field = el('bp-hires-field');
        const box = el('bp-hires-on');
        if (!field || !box) return;
        const available = !!(streams && streams.hires_available);
        const granted = !!(streams && streams.hires_granted);
        field.hidden = !available;
        if (!available) {
            box.checked = false;
            box.disabled = true;
            return;
        }
        box.disabled = !granted;
        const wanted = state.hiresOverride === null
            ? state.hiresDefault : state.hiresOverride;
        box.checked = !!wanted && granted;
        const label = el('bp-hires-label');
        if (label) {
            label.textContent = granted
                ? t('bili.hires_on')
                : t('bili.hires_needs_member');
        }
    }

    /** Whether the next playback should use the lossless track. */
    function hiresWanted() {
        const wanted = state.hiresOverride === null
            ? state.hiresDefault : state.hiresOverride;
        return !!wanted;
    }

    /** Switch the lossless track on or off and start over with it. */
    async function changeHires(checked) {
        state.hiresOverride = !!checked;
        const videoEl = el('bp-video');
        if (!videoEl || !state.bvid) return;
        const position = videoEl.currentTime || 0;
        const restore = () => {
            try { videoEl.currentTime = position; } catch (err) { /* 还没准备好 */ }
        };
        videoEl.addEventListener('loadedmetadata', restore, { once: true });
        await loadStreams(state.quality, state.cid);
        if (position) restore();
    }

    /**
     * The episode list (分P / 合集).
     *
     * 普通投稿也能有多集：合集投稿和「分P」在接口里是同一个 `pages`
     * 数组。只有一集时整条藏起来——多数视频就一集，多一行空控件只是
     * 噪音。
     */
    function renderPages(streams) {
        const field = el('bp-page-field');
        const select = el('bp-page');
        if (!field || !select) return;
        const pages = (streams && Array.isArray(streams.pages)) ? streams.pages : [];
        select.innerHTML = '';
        if (pages.length < 2) {
            field.hidden = true;
            state.cid = Number((streams && streams.cid) || 0) || 0;
            return;
        }
        field.hidden = false;
        const current = Number(state.cid || (streams && streams.cid) || 0);
        pages.forEach((page) => {
            const option = document.createElement('option');
            option.value = String(page.cid || 0);
            const index = Number(page.page) || 0;
            const name = String(page.title || '');
            option.textContent = index
                ? ('P' + index + (name ? ' ' + name : ''))
                : name;
            if (Number(page.cid) === current) option.selected = true;
            select.appendChild(option);
        });
        if (current) select.value = String(current);
    }

    /** Switch to another episode: same quality, from the start. */
    async function changePage(cid) {
        state.cid = Number(cid) || 0;
        const videoEl = el('bp-video');
        if (videoEl) {
            try { videoEl.pause(); } catch (err) { /* not started yet */ }
        }
        await loadStreams(state.quality, state.cid);
    }

    /** Switch to another quality and keep the place in the video. */
    async function changeQuality(value) {
        const videoEl = el('bp-video');
        if (!videoEl || !state.bvid) return;
        const position = videoEl.currentTime || 0;
        const restore = () => {
            try { videoEl.currentTime = position; } catch (err) { /* not ready yet */ }
        };
        videoEl.addEventListener('loadedmetadata', restore, { once: true });
        await loadStreams(Number(value) || 0);
        if (position) restore();
    }

    /** Fetch the streams and hand them to the player. */
    async function loadStreams(quality, cid) {
        const videoEl = el('bp-video');
        if (!videoEl || !state.api) return;
        const bvid = state.bvid;
        if (!bvid) {
            setStatus('error');
            showOverlay('error', 'bili.overlay_no_stream');
            return;
        }
        showOverlay('loading');
        // The very same loader the inline player of the main window uses:
        // the streams, the deadline and the resume all live in one place,
        // so the two surfaces cannot drift apart again.
        const outcome = await window.BiliStreamLoader.load({
            api: state.api,
            bvid: bvid,
            quality: quality,
            cid: cid === undefined ? state.cid : cid,
            videoEl: videoEl,
            onStatus: (code) => setStatus(code),
            onStreams: (result) => {
                state.streams = result;
                state.quality = quality;
                el('bp-title').textContent = result.title || state.bvid;
                el('bp-sub').textContent = result.author || '';
                renderQualities(result);
                renderHires(result);
                renderPages(result);
            },
            hires: hiresWanted(),
            resumePlayback: !!state.resumePlayback
        });
        if (outcome.ok) {
            hideOverlay();
            if (outcome.resumed > 0) {
                const mm = Math.floor(outcome.resumed / 60).toString().padStart(2, '0');
                const ss = Math.floor(outcome.resumed % 60).toString().padStart(2, '0');
                const msg = label('bili.resumed_from', { time: mm + ':' + ss });
                if (msg) showToast(msg, 3000);
            }
            return;
        }
        setStatus('error');
        if (outcome.error === 'timeout') {
            showOverlay('error', 'bili.overlay_timeout');
        } else {
            showOverlay('error', 'bili.overlay_no_stream');
        }
    }

    /* -------------------------------------------------------------- the danmaku */

    /** The size and the transparency of the danmaku, as the settings say. */
    function applyDanmakuStyle() {
        const layer = el('bp-danmaku-layer');
        if (!layer) return;
        layer.style.fontSize = (state.danmakuSize || 18) + 'px';
        layer.style.opacity = String(state.danmakuOpacity ?? 0.9);
        // The area setting cuts the layer down to the part of the picture
        // the user picked: the upper quarter, the lower one, or all of it.
        layer.style.bottom = state.danmakuArea === 'top' ? '75%' : '';
        layer.style.top = state.danmakuArea === 'bottom' ? '75%' : '';
    }

    /** Take every danmaku off the picture. */
    function clearLiveDanmaku() {
        state.live.forEach((entry) => {
            if (entry.el && entry.el.parentNode) entry.el.parentNode.removeChild(entry.el);
        });
        state.live = [];
        state.rows = [];
        state.danmakuFixed = { top: 0, bottom: 0 };
    }

    /**
     * The row a new danmaku may use.
     *
     * Two danmaku that scroll over the same line at the same time would
     * sit on top of each other, so every row remembers until when it is
     * busy.  The rules live in danmaku-display.js so the main window
     * and this one cannot drift apart.
     */
    function pickRow(now) {
        if (typeof DanmakuDisplay === 'undefined') return 0;
        return DanmakuDisplay.pickRow(state.rows, now, state.danmakuSpeed);
    }

    /** Show the danmaku that belong to the time the video is at. */
    function updateLiveDanmaku(currentTime) {
        const layer = el('bp-danmaku-layer');
        if (!layer) return;
        if (!state.danmakuOn) {
            clearLiveDanmaku();
            return;
        }
        const now = Number(currentTime || 0);
        const life = state.danmakuSpeed || 8;
        for (let index = state.live.length - 1; index >= 0; index -= 1) {
            if (state.live[index].start + life < now) {
                const entry = state.live[index];
                if (entry.el && entry.el.parentNode) entry.el.parentNode.removeChild(entry.el);
                state.live.splice(index, 1);
            }
        }
        while (state.danmakuCursor < state.danmaku.length) {
            const item = state.danmaku[state.danmakuCursor];
            // 还没到的弹幕停在这里等下一帧。游标先推过去的话，这条就被
            // 永远跳过了——第一帧过去，整张列表就画不出一条。
            if (item && Number(item.time || 0) > now) break;
            state.danmakuCursor += 1;
            if (!item) continue;
            const node = document.createElement('span');
            node.className = 'bp-danmaku';
            const mode = Number(item.mode || 1);
            node.style.color = DanmakuDisplay
                ? DanmakuDisplay.color(item, state.danmakuColor)
                : '#' + ('000000' + (Number(item.color || 16777215)).toString(16)).slice(-6);
            node.style.fontSize = (DanmakuDisplay
                ? DanmakuDisplay.size(item, state.danmakuSize)
                : (state.danmakuSize || 18)) + 'px';
            if (mode === 4 || mode === 5) {
                node.classList.add('is-fixed');
                if (DanmakuDisplay) {
                    node.classList.add(...DanmakuDisplay.classes(item, state.danmakuMode));
                }
                const key = mode === 4 ? 'bottom' : 'top';
                const used = state.danmakuFixed[key] || 0;
                state.danmakuFixed[key] = used + 1;
                const line = state.danmakuSize || 18;
                if (mode === 4) {
                    node.style.bottom = (14 + used * line * 1.35) + 'px';
                } else {
                    node.style.top = (8 + used * line * 1.35) + 'px';
                }
            } else {
                if (DanmakuDisplay) {
                    node.classList.add(...DanmakuDisplay.classes(item, state.danmakuMode));
                }
                const row = pickRow(now);
                node.style.top = (8 + row * (state.danmakuSize || 18) * 1.35) + 'px';
                node.style.setProperty('--bp-start', (layer.clientWidth || 640) + 'px');
                node.style.setProperty('--bp-duration', life + 's');
            }
            node.textContent = item.text || '';
            layer.appendChild(node);
            state.live.push({ el: node, start: now });
        }
    }

    /** The whole danmaku list, with the second each one belongs to. */
    function renderDanmakuList() {
        const list = el('bp-danmaku-list');
        if (!list) return;
        list.innerHTML = '';
        if (!state.danmaku.length) {
            const empty = document.createElement('div');
            empty.className = 'bp-empty';
            empty.textContent = t('bili.danmaku_empty');
            list.appendChild(empty);
            return;
        }
        state.danmaku.forEach((item) => {
            if (!item) return;
            const row = document.createElement('div');
            row.className = 'bp-danmaku-row';
            const time = document.createElement('span');
            time.className = 'bp-danmaku-time';
            time.textContent = fmtTime(item.time || 0);
            row.appendChild(time);
            const text = document.createElement('span');
            text.className = 'bp-danmaku-text';
            text.textContent = item.text || '';
            row.appendChild(text);
            // Clicking a danmaku jumps to the second it belongs to.
            row.addEventListener('click', () => seekTo(Number(item.time || 0)));
            list.appendChild(row);
        });
    }

    /** Seconds as mm:ss. */
    function fmtTime(seconds) {
        const total = Math.max(0, Math.floor(Number(seconds || 0)));
        const minutes = Math.floor(total / 60);
        const rest = total % 60;
        return minutes + ':' + (rest < 10 ? '0' : '') + rest;
    }

    /** Jump to a second of the video. */
    function seekTo(seconds) {
        const videoEl = el('bp-video');
        if (!videoEl) return;
        try {
            videoEl.currentTime = Number(seconds || 0);
        } catch (err) { /* the video is not ready yet */ }
    }

    /** Read the danmaku of the video. */
    async function loadDanmaku() {
        if (!state.api || !state.bvid) return;
        try {
            const result = await state.api.get_bilibili_danmaku(state.bvid, 0);
            if (!result || !result.success) return;
            state.danmaku = result.items || [];
            state.danmakuCursor = 0;
            // The cursor sits at the second the video is at, otherwise a
            // burst of old danmaku lands on the picture when it starts.
            const videoEl = el('bp-video');
            const now = Number(videoEl && videoEl.currentTime || 0);
            while (state.danmakuCursor < state.danmaku.length) {
                if (Number(state.danmaku[state.danmakuCursor].time || 0) >= now) break;
                state.danmakuCursor += 1;
            }
            renderDanmakuList();
        } catch (err) {
            /* no danmaku */
        }
    }

    /** Send one danmaku. */
    async function sendDanmaku() {
        const input = el('bp-danmaku-input');
        const text = (input && input.value ? input.value : '').trim();
        if (!text || !state.api) return;
        const button = el('bp-danmaku-send');
        if (button) button.disabled = true;
        try {
            const result = await state.api.bili_send_danmaku(state.bvid, text, 0, 16777215, 25, 1);
            if (!result || !result.success) {
                el('bp-status').textContent = t('bili.danmaku_failed');
                return;
            }
            if (input) input.value = '';
            await loadDanmaku();
        } catch (err) {
            el('bp-status').textContent = t('bili.danmaku_failed');
        } finally {
            if (button) button.disabled = false;
        }
    }

    /* -------------------------------------------------------------- the comments */

    /**
     * The rpid of the thread a comment belongs to.
     *
     * The comment on top of a thread is its own root; a reply knows the
     * root it hangs on.  The root and the parent are strings, and the
     * string '0' means "there is none" -- reading them with their truth
     * would take the string '0' for a real id.
     */
    function commentRootRpid(comment, threadRoot) {
        if (!comment) return '';
        if (comment.root && comment.root !== '0') return comment.root;
        if (threadRoot) return threadRoot;
        return comment.rpid || '';
    }

    /** Whether the account has liked this comment. */
    function isCommentLiked(comment) {
        if (!comment || !comment.rpid) return false;
        if (Object.prototype.hasOwnProperty.call(state.likedComments, comment.rpid)) {
            return !!state.likedComments[comment.rpid];
        }
        return !!comment.liked;
    }

    /** Put the like of a comment into the state and move its counter. */
    function setCommentLiked(comment, liked) {
        if (!comment || !comment.rpid) return;
        const was = isCommentLiked(comment);
        state.likedComments[comment.rpid] = !!liked;
        comment.liked = !!liked;
        if (was !== !!liked) {
            comment.like = Math.max(0, Number(comment.like || 0) + (liked ? 1 : -1));
        }
    }

    /** The text of the like button: the word and the counter. */
    function commentLikeLabel(comment) {
        const word = isCommentLiked(comment) ? t('bili.comment_liked') : t('bili.comment_like');
        return word + ' ' + Number(comment.like || 0);
    }

    /**
     * The replies that are shown under a comment.
     *
     * A thread that was opened shows every reply the backend gave; the
     * other ones only the few the backend kept.
     */
    function commentChildren(comment, rootRpid, isRoot) {
        if (!comment) return [];
        if (isRoot && rootRpid && state.expandedReplies[rootRpid]) {
            return state.expandedReplies[rootRpid];
        }
        return comment.children || [];
    }

    /**
     * One comment.
     *
     * Under the text come the two buttons everybody expects -- like and
     * reply -- and under them the replies of the comment.
     */
    function commentElement(comment, isChild, threadRoot) {
        if (!comment) return null;
        const rpid = comment.rpid || '';
        // A reply that the backend gave twice is drawn once.
        if (rpid && state.drawnComments.has(rpid)) return null;
        if (rpid) state.drawnComments.add(rpid);
        // A comment on top of a thread is its own root.
        const rootRpid = isChild ? commentRootRpid(comment, threadRoot) : rpid;
        const isRoot = !isChild;
        const row = document.createElement('div');
        row.className = isChild ? 'bp-comment is-child' : 'bp-comment';
        const head = document.createElement('div');
        head.className = 'bp-comment-head';
        if (comment.face) {
            const face = document.createElement('img');
            face.className = 'bp-comment-face';
            face.alt = '';
            face.loading = 'lazy';
            face.src = imageSrc(comment.face);
            face.addEventListener('error', () => { face.remove(); });
            head.appendChild(face);
        }
        const name = document.createElement('span');
        name.className = 'bp-comment-name';
        name.textContent = comment.uname || '';
        head.appendChild(name);
        if (comment.pinned) {
            const pin = document.createElement('span');
            pin.className = 'bp-comment-pin';
            pin.textContent = t('bili.comment_pinned');
            head.appendChild(pin);
        }
        if (comment.level) {
            const level = document.createElement('span');
            level.className = 'bp-comment-level';
            level.textContent = t('bili.level', { level: comment.level });
            head.appendChild(level);
        }
        row.appendChild(head);
        const body = document.createElement('div');
        body.className = 'bp-comment-body';
        body.textContent = comment.content || '';
        row.appendChild(body);
        const meta = document.createElement('div');
        meta.className = 'bp-comment-meta';
        if (comment.location) {
            const place = document.createElement('span');
            place.textContent = comment.location;
            meta.appendChild(place);
        }
        const like = document.createElement('button');
        like.className = 'bp-comment-like';
        like.type = 'button';
        like.textContent = commentLikeLabel(comment);
        like.classList.toggle('is-liked', isCommentLiked(comment));
        like.addEventListener('click', () => likeComment(comment, like));
        meta.appendChild(like);
        const reply = document.createElement('button');
        reply.className = 'bp-comment-reply';
        reply.type = 'button';
        reply.textContent = t('bili.comment_reply');
        reply.addEventListener('click', () => startReply(comment));
        meta.appendChild(reply);
        row.appendChild(meta);
        const children = commentChildren(comment, rootRpid, isRoot);
        if (children.length) {
            const box = document.createElement('div');
            box.className = 'bp-comment-children';
            children.forEach((child) => {
                const node = commentElement(child, true, rootRpid);
                if (node) box.appendChild(node);
            });
            row.appendChild(box);
        }
        const more = repliesButton(comment, rootRpid);
        if (more) row.appendChild(more);
        return row;
    }

    /**
     * The button that opens a thread.
     *
     * The backend keeps three replies of a comment at most; the rest is
     * behind the button, and the button is gone once the thread is open.
     */
    function repliesButton(comment, rootRpid) {
        const count = Number(comment.reply_count || 0);
        if (!count || count <= (comment.children || []).length) return null;
        if (rootRpid && state.expandedReplies[rootRpid]) return null;
        const button = document.createElement('button');
        button.className = 'bp-comment-replies';
        button.type = 'button';
        const loading = !!(rootRpid && state.expandingReplies[rootRpid]);
        button.disabled = loading;
        button.textContent = loading
            ? t('bili.comment_replies_loading')
            : t('bili.comment_replies', { count: count });
        button.addEventListener('click', () => expandReplies(rootRpid));
        return button;
    }

    /**
     * Load every reply of a thread and show them all.
     *
     * The replies are kept under the rpid of the comment on top of the
     * thread, so the list that is drawn again keeps them and does not
     * show them twice.
     */
    async function expandReplies(rootRpid) {
        if (!state.api || !state.bvid) return;
        if (typeof state.api.get_bilibili_comment_replies !== 'function') {
            el('bp-status').textContent = t('bili.comment_failed');
            return;
        }
        if (!rootRpid || state.expandingReplies[rootRpid]) return;
        state.expandingReplies[rootRpid] = true;
        renderComments();
        const seen = new Set();
        try {
            const replies = [];
            let page = 1;
            let more = true;
            while (more && page <= 5) {
                const result = await state.api.get_bilibili_comment_replies(
                    state.bvid, rootRpid, page);
                if (!result || !result.success) {
                    el('bp-status').textContent = t('bili.comment_failed');
                    return;
                }
                const items = result.comments || [];
                items.forEach((item) => {
                    if (!item) return;
                    const id = item.rpid || '';
                    if (id && seen.has(id)) return;
                    if (id) seen.add(id);
                    replies.push(item);
                });
                more = !!result.has_more && items.length > 0;
                page += 1;
            }
            if (replies.length) state.expandedReplies[rootRpid] = replies;
        } catch (err) {
            el('bp-status').textContent = t('bili.comment_failed');
        } finally {
            delete state.expandingReplies[rootRpid];
            renderComments();
        }
    }

    /** Like a comment, or take the like back. */
    async function likeComment(comment, button) {
        if (!state.api || !comment || !comment.rpid) return;
        const liked = isCommentLiked(comment);
        if (button) button.disabled = true;
        try {
            // 要带上视频号：点赞接口靠它认出是哪条视频的评论。
            const result = await state.api.bili_like_comment(
                comment.rpid, !liked, state.bvid || '');
            if (!result || !result.success) {
                el('bp-status').textContent = t('bili.comment_failed');
                return;
            }
            setCommentLiked(comment, !liked);
            if (button) {
                button.textContent = commentLikeLabel(comment);
                button.classList.toggle('is-liked', isCommentLiked(comment));
            }
            el('bp-status').textContent = liked
                ? t('bili.unlike_done') : t('bili.like_done');
        } catch (err) {
            el('bp-status').textContent = t('bili.comment_failed');
        } finally {
            if (button) button.disabled = false;
        }
    }

    /**
     * The bar that says who is being answered.
     *
     * It sits above the input, so the user always sees what the next
     * comment will be attached to.
     */
    function ensureReplyBar() {
        return el('bp-comment-reply');
    }

    /** Show (or hide) the bar that says who is being answered. */
    function renderReplyBar() {
        const bar = ensureReplyBar();
        if (!bar) return;
        const target = el('bp-comment-reply-target');
        const cancel = el('bp-comment-reply-cancel');
        if (target) {
            target.textContent = state.replyTo
                ? t('bili.comment_reply_to', { name: state.replyTo.name })
                : '';
        }
        if (cancel) cancel.textContent = t('bili.comment_reply_cancel');
        bar.hidden = !state.replyTo;
    }

    /**
     * Remember which comment the next message answers.
     *
     * A reply hangs on the comment it answers; the thread it belongs to is
     * the one of the comment on top.
     */
    function startReply(comment) {
        if (!comment || !comment.rpid) return;
        const root = comment.root && comment.root !== '0' ? comment.root : comment.rpid;
        state.replyTo = {
            parent: comment.rpid,
            root: root,
            name: comment.uname || ''
        };
        renderReplyBar();
        const input = el('bp-comment-input');
        if (input) input.focus();
    }

    /** Forget the comment the next message would answer. */
    function cancelReply() {
        state.replyTo = null;
        renderReplyBar();
    }

    /** Which group of the list a comment belongs to: pinned, own, the rest. */
    function commentRank(comment) {
        if (!comment) return 3;
        if (comment.pinned) return 0;
        if (comment.is_owner) return 1;
        return 2;
    }

    /** The comments in the order the list wants them: 置顶 > 自己的 > 其他. */
    function orderedComments(comments) {
        return (comments || []).filter(Boolean).slice().sort(
            (left, right) => commentRank(left) - commentRank(right));
    }

    /** Draw the comments that are read. */
    function renderComments() {
        const list = el('bp-comment-list');
        if (!list) return;
        list.innerHTML = '';
        state.drawnComments = new Set();
        if (!state.comments.length) {
            const empty = document.createElement('div');
            empty.className = 'bp-empty';
            empty.textContent = t('bili.comment_empty');
            list.appendChild(empty);
        } else {
            orderedComments(state.comments).forEach((comment) => {
                const node = commentElement(comment, false, '');
                if (node) list.appendChild(node);
            });
        }
        const more = el('bp-comment-more');
        if (more) {
            more.hidden = !state.commentHasMore || state.commentLoading;
            more.disabled = state.commentLoading;
            more.textContent = state.commentLoading
                ? t('common.loading') : t('bili.load_more');
        }
        renderReplyBar();
    }

    /** Read the comments of the video. */
    async function loadComments(reset) {
        if (!state.api || !state.bvid) return;
        if (state.commentLoading) return;
        state.commentLoading = true;
        renderComments();
        try {
            const page = reset ? 1 : state.commentPage + 1;
            const result = await state.api.get_bilibili_comments(state.bvid, page, 'hot');
            if (!result || !result.success) return;
            if (reset) state.comments = [];
            (result.comments || []).forEach((comment) => {
                if (comment) state.comments.push(comment);
            });
            state.commentPage = page;
            state.commentHasMore = !!result.has_more;
        } catch (err) {
            /* no comments */
        } finally {
            state.commentLoading = false;
            renderComments();
        }
    }

    /**
     * Write a comment, or a reply to the comment that was picked.
     *
     * A reply hangs on the comment it answers and belongs to the thread of
     * the comment on top; a comment of its own hangs on nothing.
     */
    async function sendComment() {
        const input = el('bp-comment-input');
        const text = (input && input.value ? input.value : '').trim();
        if (!text || !state.api) return;
        const button = el('bp-comment-send');
        if (button) button.disabled = true;
        const target = state.replyTo;
        const parent = target ? target.parent : 0;
        const root = target ? target.root : 0;
        try {
            const result = await state.api.bili_post_comment(
                state.bvid, text, parent, root);
            if (!result || !result.success) {
                el('bp-status').textContent = t('bili.comment_failed');
                return;
            }
            if (input) input.value = '';
            cancelReply();
            await loadComments(true);
            // 刚发出去的评论如果不在热评第一页里，也要留在顶部；
            // 已经在列表里（rpid 相同）就保持接口返回的那一条。
            const comment = result.comment;
            if (!parent && comment && comment.rpid
                && !state.comments.some((item) => item && item.rpid === comment.rpid)) {
                state.comments.unshift(comment);
                renderComments();
            }
        } catch (err) {
            el('bp-status').textContent = t('bili.comment_failed');
        } finally {
            if (button) button.disabled = false;
        }
    }

    /* --------------------------------------------------------- the interactions */

    /** 12345 becomes 1.2万, the way the site writes it. */
    function formatCount(value) {
        const count = Number(value || 0);
        if (count >= 100000000) return (count / 100000000).toFixed(1) + '亿';
        if (count >= 10000) return (count / 10000).toFixed(1) + '万';
        return String(count);
    }

    /** The counters of the video. */
    function renderStats() {
        const row = el('bp-stats');
        if (!row) return;
        const stat = state.stat || {};
        row.innerHTML = '';
        const items = [
            { key: 'bili.plays', value: stat.view },
            { key: 'bili.stat_danmaku', value: stat.danmaku },
            { key: 'bili.stat_reply', value: stat.reply },
            { key: 'bili.stat_like', value: stat.like }
        ];
        items.forEach((item) => {
            const node = document.createElement('span');
            node.textContent = t(item.key, { count: formatCount(item.value) });
            row.appendChild(node);
        });
        const like = el('bp-like');
        if (like) {
            like.textContent = state.liked ? t('bili.liked') : t('bili.like');
            like.classList.toggle('is-liked', !!state.liked);
            like.setAttribute('aria-pressed', state.liked ? 'true' : 'false');
        }
    }

    /** Read the counters of the video. */
    async function loadStat() {
        if (!state.api || !state.bvid) return;
        try {
            const result = await state.api.get_bilibili_video_stat(state.bvid);
            if (!result || !result.success) return;
            state.stat = result.stat || {};
            // 没登录或关系接口没答上来时后端不带 liked，保持当前状态。
            if (typeof result.liked === 'boolean') state.liked = result.liked;
            renderStats();
        } catch (err) {
            /* the counters are not important */
        }
    }

    /** Like the video, or take the like back. */
    async function toggleLike() {
        if (!state.api || !state.bvid) return;
        const next = !state.liked;
        const button = el('bp-like');
        if (button) button.disabled = true;
        try {
            const result = await state.api.bili_like_video(state.bvid, next);
            if (!result || !result.success) {
                el('bp-status').textContent = t('bili.like_failed');
                return;
            }
            state.liked = next;
            renderStats();
        } catch (err) {
            el('bp-status').textContent = t('bili.like_failed');
        } finally {
            if (button) button.disabled = false;
        }
    }

    /** The coin panel: the balance, what is already given, and the buttons. */
    async function openCoinPanel() {
        const panel = el('bp-coin-panel');
        if (!panel) return;
        panel.hidden = false;
        const balance = el('bp-coin-balance');
        if (balance) balance.textContent = t('bili.coin_balance', { count: '' });
        try {
            const result = await state.api.get_bilibili_coin_balance();
            if (result && result.success && balance) {
                balance.textContent = t('bili.coin_balance', {
                    count: Number(result.balance || result.coin || 0)
                });
            }
        } catch (err) {
            /* the balance stays empty */
        }
        await refreshCoinState();
    }

    /**
     * How many coins this account already gave the video.
     *
     * B站 allows two coins per submission; throwing more is refused by the
     * server.  The buttons follow the number that is left instead of letting
     * the user find out through an error message.
     */
    async function refreshCoinState() {
        if (!state.api || !state.bvid) return;
        let given = Number(state.coinGiven || 0);
        try {
            const result = await state.api.get_bilibili_coins_given(state.bvid);
            if (result && result.success) given = Number(result.given || 0);
        } catch (err) {
            /* keep the last known number */
        }
        state.coinGiven = given;
        const left = Math.max(0, 2 - given);
        const one = el('bp-coin-one');
        const two = el('bp-coin-two');
        if (one) one.disabled = left < 1;
        if (two) two.disabled = left < 2;
        const panel = el('bp-coin-panel');
        const tip = el('bp-coin-hint');
        if (tip) {
            tip.textContent = left > 0
                ? t('bili.coin_left', { count: left })
                : t('bili.coin_maxed');
        }
        if (panel && left === 0) {
            // Nothing left to throw; the panel stays with the explanation.
            if (one) one.hidden = true;
            if (two) two.hidden = true;
        }
    }

    /** Throw coins at the video. */
    async function throwCoins(count) {
        if (!state.api || !state.bvid) return;
        const panel = el('bp-coin-panel');
        const left = Math.max(0, 2 - Number(state.coinGiven || 0));
        if (count > left) {
            // Asking for more than the server allows is the one thing that must
            // not even be attempted: it answers with an error that reads like a
            // failure of the app.
            el('bp-status').textContent = t('bili.coin_maxed');
            return;
        }
        try {
            const result = await state.api.bili_coin_video(state.bvid, count, false);
            if (!result || !result.success) {
                el('bp-status').textContent = t('bili.coin_failed');
                return;
            }
            if (panel) panel.hidden = true;
            // The balance and the counters both changed: redraw them instead of
            // leaving the old numbers on screen.
            await loadStat();
            await refreshCoinState();
        } catch (err) {
            el('bp-status').textContent = t('bili.coin_failed');
        }
    }

    /** Close the coin dialog. */
    function closeCoinPanel() {
        const panel = el('bp-coin-panel');
        if (panel) panel.hidden = true;
    }

    /**
     * Create a folder from the bottom of the pick list and tick it.
     *
     * 和主窗口的收藏弹窗一样：建好就勾上，点保存时跟着进
     * ``add_media_ids``，不用再自己找一遍刚建的那个夹子。
     */
    async function createFavoriteFolder() {
        if (!state.api) return;
        const input = el('bp-fav-new-title');
        const title = (input && input.value ? input.value : '').trim();
        if (!title) {
            el('bp-status').textContent = t('bili.folder_name_empty');
            return;
        }
        if (typeof state.api.bili_create_favorite_folder !== 'function') {
            el('bp-status').textContent = t('error.unknown');
            return;
        }
        const privateBox = el('bp-fav-new-private');
        const privacy = privateBox && privateBox.checked ? 1 : 0;
        const button = el('bp-fav-new-create');
        if (button) button.disabled = true;
        try {
            const result = await state.api.bili_create_favorite_folder(title, '', privacy);
            if (!result || !result.success) {
                el('bp-status').textContent = t('bili.folder_create');
                return;
            }
            const list = el('bp-fav-list');
            if (list) {
                const placeholder = list.querySelector('.bp-empty');
                if (placeholder) placeholder.remove();
                const row = document.createElement('label');
                row.className = 'bp-fav-check';
                const check = document.createElement('input');
                check.type = 'checkbox';
                check.dataset.folder = String(result.id || '');
                check.checked = true;
                check.dataset.was = '0';
                const text = document.createElement('span');
                text.textContent = title;
                row.appendChild(check);
                row.appendChild(text);
                list.appendChild(row);
            }
            if (input) input.value = '';
            if (privateBox) privateBox.checked = false;
            el('bp-status').textContent = t('bili.folder_created');
        } catch (err) {
            el('bp-status').textContent = t('bili.folder_create');
        } finally {
            if (button) button.disabled = false;
        }
    }

    /** Close the favourite dialog; an open pick list is simply dropped. */
    function closeFavoritePanel() {
        const panel = el('bp-fav-panel');
        if (panel) panel.hidden = true;
    }

    /** The favourite folders as a tick list: ticked means "already in it". */
    async function openFavoritePanel() {
        const panel = el('bp-fav-panel');
        const list = el('bp-fav-list');
        if (!panel || !list) return;
        panel.hidden = false;
        list.innerHTML = '';
        const save = el('bp-fav-save');
        if (save) save.textContent = t('bili.favorite_save');
        const loading = document.createElement('div');
        loading.className = 'bp-empty';
        loading.textContent = t('common.loading');
        list.appendChild(loading);
        try {
            // 带状态的这条才知道哪些收藏夹里已经有它；后端没有就退回普通列表。
            const result = (typeof state.api.get_bilibili_favorite_states === 'function')
                ? await state.api.get_bilibili_favorite_states(state.bvid)
                : await state.api.get_bilibili_favorites();
            list.innerHTML = '';
            const folders = (result && result.folders) || [];
            if (!folders.length) {
                const empty = document.createElement('div');
                empty.className = 'bp-empty';
                empty.textContent = t('bili.no_folders');
                list.appendChild(empty);
                return;
            }
            folders.forEach((folder) => {
                if (!folder) return;
                const row = document.createElement('label');
                row.className = 'bp-fav-check';
                const check = document.createElement('input');
                check.type = 'checkbox';
                check.dataset.folder = String(folder.id || '');
                check.checked = !!folder.favoured;
                check.dataset.was = check.checked ? '1' : '0';
                const text = document.createElement('span');
                text.textContent = folder.title || '';
                row.appendChild(check);
                row.appendChild(text);
                list.appendChild(row);
            });
        } catch (err) {
            list.innerHTML = '';
            const empty = document.createElement('div');
            empty.className = 'bp-empty';
            empty.textContent = t('bili.no_folders');
            list.appendChild(empty);
        }
    }

    /**
     * Save the tick list.
     *
     * 网页播放器就是这么做的：新勾上的进 add_media_ids，取消勾选的进
     * del_media_ids，一条请求改完。旧后端只有单个收藏夹的接口时，退化成
     * 一个一个发。
     */
    async function saveFavorites() {
        if (!state.api || !state.bvid) return;
        const list = el('bp-fav-list');
        if (!list) return;
        const add = [];
        const remove = [];
        list.querySelectorAll('input[data-folder]').forEach((check) => {
            const id = check.dataset.folder;
            if (!id) return;
            if (check.checked && check.dataset.was !== '1') add.push(id);
            else if (!check.checked && check.dataset.was === '1') remove.push(id);
        });
        if (!add.length && !remove.length) {
            closeFavoritePanel();
            return;
        }
        try {
            if (typeof state.api.bili_favorite_video_multi === 'function') {
                const result = await state.api.bili_favorite_video_multi(state.bvid, add, remove);
                if (!result || !result.success) {
                    el('bp-status').textContent = t('bili.favorite_failed');
                    return;
                }
            } else {
                for (const folderId of add) {
                    await state.api.bili_favorite_video(state.bvid, folderId, false);
                }
                for (const folderId of remove) {
                    await state.api.bili_favorite_video(state.bvid, folderId, true);
                }
            }
            closeFavoritePanel();
            await loadStat();
        } catch (err) {
            el('bp-status').textContent = t('bili.favorite_failed');
        }
    }

    /* ------------------------------------------------------------------ the tabs */
    /** Show one of the two lists of the sidebar. */
    function switchTab(name) {
        const isComments = name !== 'danmaku';
        el('bp-tab-comments').className = 'bp-tab' + (isComments ? ' is-active' : '');
        el('bp-tab-danmaku').className = 'bp-tab' + (isComments ? '' : ' is-active');
        el('bp-panel-comments').hidden = !isComments;
        el('bp-panel-danmaku').hidden = isComments;
    }

    /* ------------------------------------------------------------------- boot */

    /** The video id and the page, taken from the URL of the window. */
    function readQuery() {
        const params = new URLSearchParams(window.location.search || '');
        return {
            bvid: (params.get('bvid') || '').trim(),
            page: parseInt(params.get('page') || '1', 10) || 1
        };
    }

    /** The settings of the Bilibili part. */
    function applySettings(settings) {
        const bili = (settings && settings.bili) || {};
        state.danmakuOn = bili.danmaku_enabled !== false;
        state.danmakuSize = Number(bili.danmaku_font_size || 18);
        state.danmakuOpacity = Number(bili.danmaku_opacity ?? 0.9);
        const color = Number(bili.danmaku_color);
        state.danmakuColor = Number.isFinite(color) && color >= 0 ? color : -1;
        state.danmakuSpeed = Number(bili.danmaku_speed || 8);
        state.danmakuArea = ['full', 'top', 'bottom'].indexOf(bili.danmaku_display_area) >= 0
            ? bili.danmaku_display_area : 'full';
        state.danmakuMode = ['normal', 'block', 'precise'].indexOf(bili.danmaku_display_mode) >= 0
            ? bili.danmaku_display_mode : 'normal';
        state.quality = Number(bili.quality || 0);
        // Whether a video continues from where it was left off.  This has to
        // be remembered here: the window has no settings object of its own.
        state.resumePlayback = bili.resume_playback !== false;
        state.hiresDefault = bili.hires_enabled === true;
        const on = el('bp-danmaku-on');
        if (on) on.checked = state.danmakuOn;
        const size = el('bp-danmaku-size');
        if (size) size.value = String(state.danmakuSize);
        const opacity = el('bp-danmaku-opacity');
        if (opacity) opacity.value = String(Math.round(state.danmakuOpacity * 100));
        const sizeValue = el('bp-danmaku-size-value');
        if (sizeValue) sizeValue.textContent = state.danmakuSize + 'px';
        const opacityValue = el('bp-danmaku-opacity-value');
        if (opacityValue) opacityValue.textContent = Math.round(state.danmakuOpacity * 100) + '%';
        applyDanmakuStyle();
    }

    /** The window cannot work without the bridge; say so and stop. */
    function showFatal(message) {
        const fatal = el('bp-fatal');
        if (!fatal) return;
        fatal.hidden = false;
        // An empty text means the translations never arrived either -- which is
        // the same failure.  Say something rather than leave a blank window.
        fatal.textContent = message || 'SkycMedia 窗口没能连上后台，请关掉这个窗口再打开一次。';
    }

    async function boot() {
        applyStaticText();
        // The backend is not there yet; say so instead of showing a black
        // rectangle that looks like a broken video.
        showOverlay('connecting');
        const api = await waitForApi();
        if (!api) {
            showFatal(t('bili.window_only_desktop'));
            return;
        }
        state.api = api;
        try {
            state.translations = await api.get_translations() || {};
        } catch (err) {
            state.translations = {};
        }
        applyStaticText();
        try {
            const info = await api.get_app_info();
            state.mediaBase = (info && info.media_base_url) || '';
        } catch (err) {
            state.mediaBase = '';
        }
        try {
            applySettings(await api.get_settings());
        } catch (err) {
            applySettings(null);
        }

        const query = readQuery();
        state.bvid = query.bvid;
        state.page = query.page;
        if (!state.bvid) {
            showFatal(t('bili.window_only_desktop'));
            return;
        }

        bindEvents();
        renderComments();
        renderDanmakuList();
        await loadStreams(state.quality);
        // The danmaku and the comments do not have to wait for the video.
        loadDanmaku();
        loadComments(true);
        loadStat();
    }

    /* -------------------------------------------------------------- 播放数据 */

    /**
     * Tell B站 what is playing, once every 15 seconds.
     *
     * This is what fills the Bilibili watch history and what the recommendation
     * feed learns from.  It writes to the account, so the backend refuses it
     * unless the user turned "report playback" on in the settings -- the player
     * can call it blindly.
     */
    const playbackReport = { timer: null, session: '', startTs: 0 };

    function reportOnce(playType) {
        const videoEl = el('bp-video');
        if (!state.api || !state.bvid || !videoEl) return;
        if (typeof state.api.bili_report_playback !== 'function') return;
        const played = Math.max(0, Math.floor(Number(videoEl.currentTime) || 0));
        const duration = Math.floor(Number(videoEl.duration)
            || Number(state.streams && state.streams.duration) || 0);
        try {
            state.api.bili_report_playback(
                state.bvid,
                Number((state.streams && state.streams.cid) || 0),
                played, duration,
                Number(state.quality || 0), playbackReport.startTs,
                playbackReport.session, Number(playType || 0)
            ).catch(() => {});
        } catch (err) {
            /* the report must never break the picture */
        }
    }

    function startPlaybackReport() {
        if (!state.api || !state.bvid) return;
        if (!playbackReport.session) {
            playbackReport.session = Math.random().toString(16).slice(2)
                + Date.now().toString(16);
            playbackReport.startTs = Math.floor(Date.now() / 1000);
        }
        reportOnce(1);
        if (playbackReport.timer) return;
        playbackReport.timer = setInterval(() => reportOnce(0), 15000);
    }

    function stopPlaybackReport(playType) {
        if (playbackReport.timer) {
            clearInterval(playbackReport.timer);
            playbackReport.timer = null;
        }
        if (playType) reportOnce(playType);
        if (playType === 4) playbackReport.session = '';
    }

    function bindEvents() {
        const videoEl = el('bp-video');
        if (videoEl) {
            videoEl.addEventListener('timeupdate', () => {
                updateLiveDanmaku(videoEl.currentTime);
            });
            videoEl.addEventListener('playing', () => startPlaybackReport());
            videoEl.addEventListener('pause', () => stopPlaybackReport(2));
            videoEl.addEventListener('ended', () => stopPlaybackReport(4));
            videoEl.addEventListener('seeked', () => {
                clearLiveDanmaku();
                const now = Number(videoEl.currentTime || 0);
                state.danmakuCursor = 0;
                while (state.danmakuCursor < state.danmaku.length) {
                    if (Number(state.danmaku[state.danmakuCursor].time || 0) >= now) break;
                    state.danmakuCursor += 1;
                }
            });
        }

        const pageSelect = el('bp-page');
        if (pageSelect) {
            pageSelect.addEventListener('change', () => changePage(pageSelect.value));
        }
        const quality = el('bp-quality');
        if (quality) {
            quality.addEventListener('change', () => changeQuality(quality.value));
        }
        const hiresOn = el('bp-hires-on');
        if (hiresOn) {
            hiresOn.addEventListener('change', () => changeHires(hiresOn.checked));
        }
        const danmakuOn = el('bp-danmaku-on');
        if (danmakuOn) {
            danmakuOn.addEventListener('change', () => {
                state.danmakuOn = danmakuOn.checked;
                if (!state.danmakuOn) clearLiveDanmaku();
                else saveDanmakuSettings();
            });
        }
        const size = el('bp-danmaku-size');
        if (size) {
            size.addEventListener('input', () => {
                state.danmakuSize = Number(size.value) || 18;
                const value = el('bp-danmaku-size-value');
                if (value) value.textContent = state.danmakuSize + 'px';
                applyDanmakuStyle();
            });
            size.addEventListener('change', () => saveDanmakuSettings());
        }
        const opacity = el('bp-danmaku-opacity');
        if (opacity) {
            opacity.addEventListener('input', () => {
                state.danmakuOpacity = Number(opacity.value) / 100;
                const value = el('bp-danmaku-opacity-value');
                if (value) value.textContent = Math.round(state.danmakuOpacity * 100) + '%';
                applyDanmakuStyle();
            });
            opacity.addEventListener('change', () => saveDanmakuSettings());
        }
        const like = el('bp-like');
        if (like) {
            like.addEventListener('click', toggleLike);
        }
        const coin = el('bp-coin');
        if (coin) {
            coin.addEventListener('click', openCoinPanel);
        }
        const coinOne = el('bp-coin-one');
        if (coinOne) {
            coinOne.addEventListener('click', () => throwCoins(1));
        }
        const coinTwo = el('bp-coin-two');
        if (coinTwo) {
            coinTwo.addEventListener('click', () => throwCoins(2));
        }
        const favorite = el('bp-favorite');
        if (favorite) {
            favorite.addEventListener('click', openFavoritePanel);
        }
        // 两个弹窗的关闭：× 和点背景都关，Esc 先关弹窗再退出窗口。
        const coinClose = el('bp-coin-close');
        if (coinClose) coinClose.addEventListener('click', closeCoinPanel);
        const coinBackdrop = el('bp-coin-backdrop');
        if (coinBackdrop) coinBackdrop.addEventListener('click', closeCoinPanel);
        const favClose = el('bp-fav-close');
        if (favClose) favClose.addEventListener('click', closeFavoritePanel);
        const favBackdrop = el('bp-fav-backdrop');
        if (favBackdrop) favBackdrop.addEventListener('click', closeFavoritePanel);
        const favSave = el('bp-fav-save');
        if (favSave) favSave.addEventListener('click', saveFavorites);
        const favNewCreate = el('bp-fav-new-create');
        if (favNewCreate) favNewCreate.addEventListener('click', createFavoriteFolder);
        const favNewTitle = el('bp-fav-new-title');
        if (favNewTitle) {
            favNewTitle.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') createFavoriteFolder();
            });
        }
        const sendDanmakuButton = el('bp-danmaku-send');
        if (sendDanmakuButton) {
            sendDanmakuButton.addEventListener('click', sendDanmaku);
        }
        const danmakuInput = el('bp-danmaku-input');
        if (danmakuInput) {
            danmakuInput.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') sendDanmaku();
            });
        }
        const sendCommentButton = el('bp-comment-send');
        if (sendCommentButton) {
            sendCommentButton.addEventListener('click', sendComment);
        }
        const cancelReplyButton = el('bp-comment-reply-cancel');
        if (cancelReplyButton) {
            cancelReplyButton.addEventListener('click', cancelReply);
        }
        const commentInput = el('bp-comment-input');
        if (commentInput) {
            commentInput.addEventListener('keydown', (event) => {
                if (event.key === 'Enter') sendComment();
            });
        }
        const more = el('bp-comment-more');
                if (more) {
                    more.addEventListener('click', () => loadComments(false))
                }
                // Cancel the reply-to target when the cancel button is clicked.
                const commentsPanel = el('bp-panel-comments');
                if (commentsPanel) {
                    commentsPanel.addEventListener('click', (event) => {
                        const btn = event.target.closest ? event.target.closest('.bp-reply-cancel') : null;
                        if (btn) cancelReply();
                    });
                }
                const tabComments = el('bp-tab-comments');
        if (tabComments) {
            tabComments.addEventListener('click', () => switchTab('comments'));
        }
        const tabDanmaku = el('bp-tab-danmaku');
        if (tabDanmaku) {
            tabDanmaku.addEventListener('click', () => switchTab('danmaku'));
        }
        const close = el('bp-close');
        if (close) {
            close.addEventListener('click', () => {
                if (window.stopBiliVideo) window.stopBiliVideo();
                window.close();
            });
        }
        // The keys people reach for without thinking: escape leaves, space
        // pauses, the arrows jump.  Typing in a comment box must not do any
        // of that, so the text fields keep their own keys.
        document.addEventListener('keydown', (event) => {
            const tag = (event.target && event.target.tagName) || '';
            const typing = tag === 'INPUT' || tag === 'TEXTAREA';
            if (event.key === 'Escape') {
                // 有弹窗先关弹窗；两层都关完了才退出播放窗口。
                const coinPanel = el('bp-coin-panel');
                const favPanel = el('bp-fav-panel');
                if (coinPanel && !coinPanel.hidden) {
                    closeCoinPanel();
                    return;
                }
                if (favPanel && !favPanel.hidden) {
                    closeFavoritePanel();
                    return;
                }
                if (window.stopBiliVideo) window.stopBiliVideo();
                window.close();
                return;
            }
            if (typing) return;
            const videoEl = el('bp-video');
            if (!videoEl) return;
            if (event.key === ' ') {
                event.preventDefault();
                if (videoEl.paused) videoEl.play().catch(() => {});
                else videoEl.pause();
            } else if (event.key === 'ArrowRight') {
                event.preventDefault();
                const end = videoEl.duration || 0;
                videoEl.currentTime = Math.min(end, (videoEl.currentTime || 0) + 10);
            } else if (event.key === 'ArrowLeft') {
                event.preventDefault();
                videoEl.currentTime = Math.max(0, (videoEl.currentTime || 0) - 10);
            }
        });
        window.addEventListener('beforeunload', () => {
            if (window.stopBiliVideo) window.stopBiliVideo();
        });
    }

    /** Keep the danmaku settings of the window in the settings of the app. */
    async function saveDanmakuSettings() {
        if (!state.api) return;
        try {
            const settings = await state.api.get_settings() || {};
            const bili = Object.assign({}, settings.bili || {}, {
                danmaku_enabled: state.danmakuOn,
                danmaku_font_size: state.danmakuSize,
                danmaku_opacity: state.danmakuOpacity
            });
            await state.api.update_settings('bili', bili);
        } catch (err) {
            /* the settings stay as they are */
        }
    }

    document.addEventListener('DOMContentLoaded', boot);
})();
