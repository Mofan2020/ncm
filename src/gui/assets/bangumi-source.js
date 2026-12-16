/* 番剧播放源那一栏的增强：ECH 开关、批量下载、弹幕。
 *
 * 单独一个文件，不跟 app.js 的大块代码混在一起——这一栏的功能跟主应用
 * 其余部分没有耦合，改起来互不干扰。
 *
 * 三件事：
 *   1. ECH —— 加密 ClientHello，藏起服务器名，用来连被 SNI 墙挡住的
 *      规则仓库和镜像。开关默认关；本机没有支持 ECH 的 curl 时，界面
 *      会说清楚为什么用不了。
 *   2. 批量下载 —— 勾选几集，一次入队。队列一次只下一个，不轰炸那些站点。
 *   3. 弹幕 —— 番剧的弹幕在 B 站上，按番名和集数找过去，播的时候盖在
 *      画面上。
 */

const bgmDanmaku = {
    items: [],
    cursor: 0,
    live: [],
    rows: [],
    on: true,
    /* 一条弹幕从右边走到左边要多久（秒）。 */
    seconds: 8,

    /** 清掉画面上的，并把待播的清零。 */
    reset() {
        this.clear();
        this.items = [];
        this.cursor = 0;
    },

    /** 只清画面上的弹幕，待播的留着。 */
    clear() {
        this.live.forEach((entry) => {
            if (entry.el && entry.el.parentNode) entry.el.parentNode.removeChild(entry.el);
        });
        this.live = [];
        this.rows = [];
    },

    /** 换上这一集的弹幕。 */
    setItems(items) {
        const list = Array.isArray(items) ? items.slice() : [];
        list.sort((a, b) => Number(a.time || 0) - Number(b.time || 0));
        this.items = list;
        this.cursor = 0;
    },

    /**
     * 找一条空行。
     *
     * 两条弹幕在同一条线上同时走会叠在一起，所以每条线记着自己到什么时候
     * 才空出来。
     */
    pickRow(now) {
        for (let index = 0; index < this.rows.length; index += 1) {
            if (this.rows[index] <= now) {
                this.rows[index] = now + this.seconds / 2;
                return index;
            }
        }
        this.rows.push(now + this.seconds / 2);
        return this.rows.length - 1;
    },

    /** 把到点的弹幕画上去。 */
    tick() {
        const layer = document.getElementById('bgm-source-danmaku');
        const video = document.getElementById('bgm-source-video');
        if (!layer || !video) return;
        if (!this.on) {
            this.clear();
            return;
        }
        const now = Number(video.currentTime || 0);

        for (let index = this.live.length - 1; index >= 0; index -= 1) {
            if (this.live[index].start + this.seconds < now) {
                const entry = this.live[index];
                if (entry.el && entry.el.parentNode) entry.el.parentNode.removeChild(entry.el);
                this.live.splice(index, 1);
            }
        }

        while (this.cursor < this.items.length) {
            const item = this.items[this.cursor];
            if (!item) {
                this.cursor += 1;
                continue;
            }
            if (Number(item.time || 0) > now) break;   // 还没到，等下一拍
            this.cursor += 1;

            const node = document.createElement('div');
            node.className = 'bgm-danmaku';
            const color = Number(item.color || 16777215);
            node.style.color = '#' + ('000000' + color.toString(16)).slice(-6);
            const mode = Number(item.mode || 1);
            if (mode === 4 || mode === 5) {
                node.classList.add('is-fixed');
                node.style.top = (mode === 4 ? 68 : 8) + '%';
            } else {
                const row = this.pickRow(now);
                node.style.top = (8 + row * 24) + 'px';
                node.style.setProperty('--bgm-start', (layer.clientWidth || 640) + 'px');
            }
            node.textContent = item.text || '';
            layer.appendChild(node);
            this.live.push({ el: node, start: now });
        }
    },

    /** 往回拖了：把指针挪回该播的那一条。 */
    seek(time) {
        const now = Number(time || 0);
        let index = 0;
        while (index < this.items.length && Number(this.items[index].time || 0) <= now) {
            index += 1;
        }
        this.cursor = index;
        this.clear();
    }
};

const bgmSourceEnhance = {
    wired: false,

    /** 现在打开的是哪一部番。弹幕要靠它去 B 站找。 */
    animeTitle() {
        const source = (typeof bangumiSource !== 'undefined') ? bangumiSource : null;
        const hit = source && source.hit ? source.hit : null;
        return hit && hit.name ? String(hit.name) : '';
    },

    /** 第一次进来时把线接上。 */
    init() {
        if (this.wired) return;
        this.wired = true;

        const toggle = document.getElementById('bgm-source-ech');
        if (toggle) {
            toggle.addEventListener('change', async () => {
                await saveBangumiSourceSettings({ ech_enabled: !!toggle.checked });
                this.renderEchStatus();
            });
        }
        const path = document.getElementById('bgm-source-ech-curl');
        if (path) {
            path.addEventListener('change', async () => {
                await saveBangumiSourceSettings({
                    ech_curl: String(path.value || '').trim()
                });
                this.renderEchStatus();
            });
        }
        const check = document.getElementById('btn-bgm-source-ech-check');
        if (check) {
            check.addEventListener('click', () => this.renderEchStatus(true));
        }

        const dohToggle = document.getElementById('bgm-source-doh');
        if (dohToggle) {
            dohToggle.addEventListener('change', async () => {
                await saveBangumiSourceSettings({ doh_enabled: !!dohToggle.checked });
                this.renderEchStatus();
            });
        }
        const dohUrl = document.getElementById('bgm-source-doh-url');
        if (dohUrl) {
            dohUrl.addEventListener('change', async () => {
                await saveBangumiSourceSettings({
                    doh_url: String(dohUrl.value || '').trim()
                });
                this.renderEchStatus();
            });
        }
        const sniToggle = document.getElementById('bgm-source-sni');
        if (sniToggle) {
            sniToggle.addEventListener('change', async () => {
                await saveBangumiSourceSettings({ sni_spoof_enabled: !!sniToggle.checked });
                this.renderEchStatus();
            });
        }
        const sniHost = document.getElementById('bgm-source-sni-host');
        if (sniHost) {
            sniHost.addEventListener('change', async () => {
                await saveBangumiSourceSettings({
                    sni_spoof: String(sniHost.value || '').trim()
                });
                this.renderEchStatus();
            });
        }

        const selectAll = document.getElementById('bgm-source-select-all');
        if (selectAll) {
            selectAll.addEventListener('change', () => {
                document.querySelectorAll('#bgm-source-chapters input[type="checkbox"]')
                    .forEach((box) => { box.checked = selectAll.checked; });
            });
        }
        const batch = document.getElementById('btn-bgm-source-batch-download');
        if (batch) {
            batch.addEventListener('click', () => this.batchDownload());
        }

        const danmakuOn = document.getElementById('bgm-source-danmaku-on');
        if (danmakuOn) {
            danmakuOn.addEventListener('change', () => {
                bgmDanmaku.on = !!danmakuOn.checked;
                if (!bgmDanmaku.on) bgmDanmaku.clear();
            });
        }

        const video = document.getElementById('bgm-source-video');
        if (video) {
            video.addEventListener('timeupdate', () => bgmDanmaku.tick());
            video.addEventListener('seeked', () => {
                bgmDanmaku.seek(video.currentTime);
            });
        }
    },

    /** 设置回显。 */
    renderSettings(settings) {
        this.init();
        const cfg = settings || {};
        const toggle = document.getElementById('bgm-source-ech');
        if (toggle) toggle.checked = !!cfg.ech_enabled;
        const path = document.getElementById('bgm-source-ech-curl');
        if (path && document.activeElement !== path) {
            path.value = cfg.ech_curl || '';
        }
        const dohToggle = document.getElementById('bgm-source-doh');
        if (dohToggle) dohToggle.checked = !!cfg.doh_enabled;
        const dohUrl = document.getElementById('bgm-source-doh-url');
        if (dohUrl && document.activeElement !== dohUrl) {
            dohUrl.value = cfg.doh_url || '';
        }
        const sniToggle = document.getElementById('bgm-source-sni');
        if (sniToggle) sniToggle.checked = !!cfg.sni_spoof_enabled;
        const sniHost = document.getElementById('bgm-source-sni-host');
        if (sniHost && document.activeElement !== sniHost) {
            sniHost.value = cfg.sni_spoof || '';
        }
        this.renderEchStatus();
    },

    /** 网络绕行（ECH / DoH / SNI 欺骗）现在能不能用。 */
    async renderEchStatus(force) {
        const box = document.getElementById('bgm-source-ech-status');
        if (!box) return;
        if (force) box.textContent = t('common.loading');
        try {
            const result = await state.api.get_bangumi_ech_status();
            if (!result) {
                box.textContent = t('error.unknown');
                return;
            }
            if (!result.enabled) {
                box.textContent = t('bangumi.source_net_off');
                return;
            }
            if (result.available) {
                box.textContent = t('bangumi.source_net_on', { detail: result.detail || '' });
                return;
            }
            box.textContent = t('bangumi.source_net_unavailable', { detail: result.detail || '' });
        } catch (err) {
            box.textContent = t('error.network');
        }
    },

    /** 给一集加一个勾选框。 */
    decorateChapter(row, chapter, index) {
        const wrap = document.createElement('div');
        wrap.className = 'bgm-chapter-row';
        const box = document.createElement('input');
        box.type = 'checkbox';
        box.className = 'bgm-chapter-check';
        box.dataset.index = String(index);
        wrap.appendChild(box);
        wrap.appendChild(row);
        row.parentNode.insertBefore(wrap, row);
        row.classList.add('is-in-row');
    },

    /** 播完一集：把弹幕找出来。 */
    async afterPlay(chapter, index) {
        bgmDanmaku.reset();
        const title = this.animeTitle();
        if (!title) return;
        try {
            const result = await state.api.get_bangumi_episode_danmaku(
                title, chapter.title || '', index);
            if (!result || !result.success || !(result.items || []).length) {
                const message = (result && result.message) || '';
                bgmSay(message ? t('bangumi.source_danmaku_none_detail', { detail: message })
                    : t('bangumi.source_danmaku_none'));
                return;
            }
            bgmDanmaku.setItems(result.items);
            bgmSay(t('bangumi.source_danmaku_count', { count: result.count || 0 }));
        } catch (err) {
            bgmSay(t('bangumi.source_danmaku_none'));
        }
    },

    /** 把勾上的几集放进下载队列。 */
    async batchDownload() {
        const stateBox = document.getElementById('bgm-source-batch-state');
        const picked = [];
        document.querySelectorAll('#bgm-source-chapters input[type="checkbox"]')
            .forEach((box) => {
                if (!box.checked) return;
                const index = Number(box.dataset.index || 0);
                const chapter = (typeof bangumiSource !== 'undefined' &&
                    bangumiSource.chapters) ? bangumiSource.chapters[index] : null;
                if (!chapter) return;
                picked.push({
                    url: chapter.url,
                    title: chapter.title || '',
                    index: index
                });
            });
        if (!picked.length) {
            if (stateBox) stateBox.textContent = t('bangumi.source_batch_none');
            return;
        }
        const withDanmaku = document.getElementById('bgm-source-with-danmaku');
        if (stateBox) stateBox.textContent = t('common.loading');
        try {
            const result = await state.api.enqueue_bangumi_source_episodes(
                picked,
                bangumiSource.active || '',
                '',
                this.animeTitle(),
                !withDanmaku || withDanmaku.checked
            );
            if (!result || !result.success) {
                if (stateBox) {
                    stateBox.textContent = t((result && result.error_key) || 'error.unknown');
                }
                return;
            }
            if (stateBox) {
                stateBox.textContent = t('bangumi.source_batch_result', {
                    added: result.added || 0,
                    failed: result.failed || 0,
                    danmaku: result.danmaku || 0
                });
            }
            const problems = result.problems || [];
            if (problems.length) {
                bgmSay(problems.join('\n'));
            }
        } catch (err) {
            if (stateBox) stateBox.textContent = t('error.network');
        }
    }
};

window.bgmSourceEnhance = bgmSourceEnhance;
