/* 播放音效：10 段均衡器 + 3D 环绕（Web Audio）。
 *
 * 音乐、B 站、YouTube 都是 `<audio>`/`<video>` 元素在放，独占输出之类
 * 的设备级东西浏览器内核不给做，但 Web Audio 的音效链是现成的：
 *
 *   source → preamp → 10 × peaking biquad → ┬→ dry ─────────────────→ master
 *                                            └→ 立体声展宽（延迟反相）→ wet → master
 *
 * **效果全关时不碰音频元素**（不建 MediaElementSource）：一旦把元素接进
 * AudioContext，声音就只能从图里出来，上下文被挂起时整首歌都是静的。
 * 所以只有「均衡器开了或 3D 强度 > 0」才建立连接，并保证每次播放前
 * resume() 一下上下文。
 *
 * 设置来自 settings.playback 的 eq_enabled / eq_bands / surround_level。
 */
'use strict';

const AudioFx = (function () {
    /** 10 个频点（Hz），和设置里的 eq_bands 一一对应。 */
    const FREQUENCIES = [32, 64, 125, 250, 500, 1000, 2000, 4000, 8000, 16000];

    /** 预设：每个 10 个 dB 值。custom 不在这里，用户拉动滑块时用它。 */
    const PRESETS = {
        flat: [0, 0, 0, 0, 0, 0, 0, 0, 0, 0],
        pop: [-1, 2, 4, 4, 1, -1, -1, 1, 2, 2],
        rock: [4, 3, 1, -1, -2, -1, 2, 3, 4, 4],
        jazz: [3, 2, 1, 2, -1, -1, 0, 1, 2, 3],
        classical: [4, 3, 2, 0, -1, -1, 0, 2, 3, 4],
        bass: [7, 6, 4, 2, 0, 0, 0, 0, 0, 0],
        vocal: [-2, -1, 0, 2, 4, 4, 3, 1, 0, -1],
        electronic: [5, 4, 1, 0, -2, 1, 0, 2, 4, 5]
    };

    const state = {
        ctx: null,
        input: null,
        preamp: null,
        bands: [],
        dry: null,
        wet: null,
        sources: new Map(),
        settings: { eq_enabled: false, eq_bands: PRESETS.flat.slice(), surround_level: 0 }
    };

    function clamp(value, low, high) {
        const number = Number(value);
        if (!Number.isFinite(number)) return low;
        return Math.min(high, Math.max(low, number));
    }

    /** 把任意输入收成 10 个 -12..12 的数。 */
    function normalizeBands(values) {
        const raw = Array.isArray(values) ? values : [];
        const out = [];
        for (let i = 0; i < FREQUENCIES.length; i += 1) {
            out.push(clamp(raw[i] === undefined ? 0 : raw[i], -12, 12));
        }
        return out;
    }

    /** 频点要不要真的接进图里：均衡器开了或 3D 有强度。 */
    function needsGraph(settings) {
        const opts = settings || {};
        return !!opts.eq_enabled || clamp(opts.surround_level || 0, 0, 100) > 0;
    }

    /** 多段一起提增益时把前级拉低一点，避免削波。 */
    function preampFor(bands) {
        const peak = Math.max(0, ...bands);
        if (!peak) return 1;
        return Math.pow(10, -(peak * 0.6) / 20);
    }

    function buildGraph() {
        if (state.ctx) return state.ctx;
        const Ctx = window.AudioContext || window.webkitAudioContext;
        if (!Ctx) return null;
        let ctx;
        try {
            ctx = new Ctx();
        } catch (err) {
            return null;
        }
        state.ctx = ctx;
        state.input = ctx.createGain();
        state.preamp = ctx.createGain();
        state.preamp.gain.value = 1;

        state.bands = FREQUENCIES.map((freq) => {
            const filter = ctx.createBiquadFilter();
            filter.type = 'peaking';
            filter.frequency.value = freq;
            filter.Q.value = 1.1;
            filter.gain.value = 0;
            return filter;
        });

        state.input.connect(state.preamp);
        let node = state.preamp;
        state.bands.forEach((filter) => {
            node.connect(filter);
            node = filter;
        });

        // 干声：EQ 之后的原样输出
        state.dry = ctx.createGain();
        state.dry.gain.value = 1;
        node.connect(state.dry);
        state.dry.connect(ctx.destination);

        // 3D 环绕：左右声道互相加到对方（反相、延迟 12ms），拉开声场。
        const splitter = ctx.createChannelSplitter(2);
        const merger = ctx.createChannelMerger(2);
        node.connect(splitter);
        splitter.connect(merger, 0, 0);
        splitter.connect(merger, 1, 1);

        const delayL = ctx.createDelay(0.05);
        const delayR = ctx.createDelay(0.05);
        delayL.delayTime.value = 0.012;
        delayR.delayTime.value = 0.012;
        const invL = ctx.createGain();
        const invR = ctx.createGain();
        invL.gain.value = -0.6;
        invR.gain.value = -0.6;
        // 右声道延迟反相后送进左声道，左声道同理送进右声道。
        splitter.connect(delayL, 1);
        delayL.connect(invL);
        invL.connect(merger, 0, 0);
        splitter.connect(delayR, 0);
        delayR.connect(invR);
        invR.connect(merger, 0, 1);

        state.wet = ctx.createGain();
        state.wet.gain.value = 0;
        merger.connect(state.wet);
        state.wet.connect(ctx.destination);
        return ctx;
    }

    /** 把一个 <audio>/<video> 接进音效链；重复调用无害。 */
    function attach(element) {
        if (!element) return false;
        const ctx = buildGraph();
        if (!ctx) return false;
        if (state.sources.has(element)) return true;
        let source = null;
        try {
            source = ctx.createMediaElementSource(element);
        } catch (err) {
            return false;
        }
        source.connect(state.input);
        state.sources.set(element, source);
        return true;
    }

    /** 用户手势/播放时叫一下：被挂起的上下文不会出声。 */
    function resume() {
        if (!state.ctx) return;
        try {
            if (state.ctx.state === 'suspended' && typeof state.ctx.resume === 'function') {
                const pending = state.ctx.resume();
                if (pending && typeof pending.catch === 'function') pending.catch(() => {});
            }
        } catch (err) { /* 上下文被关掉了 */ }
    }

    /** 按设置改图里的增益（不会创建上下文）。返回有没有接上图。 */
    function apply(settings) {
        const opts = settings || {};
        const enabled = !!opts.eq_enabled;
        const bands = normalizeBands(opts.eq_bands);
        const surround = clamp(opts.surround_level || 0, 0, 100);
        state.settings = { eq_enabled: enabled, eq_bands: bands, surround_level: surround };
        if (!state.ctx) return false;
        const now = state.ctx.currentTime || 0;
        state.bands.forEach((filter, index) => {
            filter.gain.setTargetAtTime(enabled ? bands[index] : 0, now, 0.02);
        });
        state.preamp.gain.setTargetAtTime(preampFor(enabled ? bands : PRESETS.flat), now, 0.02);
        state.wet.gain.setTargetAtTime(surround > 0 ? (surround / 100) * 0.85 : 0, now, 0.02);
        return true;
    }

    /**
     * 把音频元素接到音效链并按设置生效。
     *
     * 没有开任何效果时什么都不做（不建立 MediaElementSource）；开了的话
     * attach + resume + apply 一起做，返回是否接上了。
     */
    function sync(element, settings) {
        const opts = settings || state.settings;
        if (!needsGraph(opts)) {
            apply(opts);
            return false;
        }
        const attached = element ? attach(element) : true;
        resume();
        apply(opts);
        return attached;
    }

    /** 设置表单里读出来的东西（预设 / 滑块）-> 设置对象。 */
    function settingsFromPreset(name, currentBands) {
        const key = String(name || 'flat').toLowerCase();
        if (key === 'custom') return normalizeBands(currentBands);
        const preset = PRESETS[key] || PRESETS.flat;
        return preset.slice();
    }

    return {
        FREQUENCIES: FREQUENCIES,
        PRESETS: PRESETS,
        normalizeBands: normalizeBands,
        settingsFromPreset: settingsFromPreset,
        needsGraph: needsGraph,
        preampFor: preampFor,
        attach: attach,
        resume: resume,
        apply: apply,
        sync: sync,
        state: state
    };
})();

window.AudioFx = AudioFx;
