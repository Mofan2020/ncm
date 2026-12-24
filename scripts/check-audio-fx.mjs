/* 音效前端（audio-fx.js）的无头检查：用假的 AudioContext 跑真实现。
 *
 * 验证的是实际接线：10 段 peaking 滤波器按频点排好、干湿两路都到 destination、
 * 3D 环绕的延迟反相交叉连接、以及在「效果全关」时绝不创建 AudioContext
 * 或把 <audio> 接进图里（那会让播放变成静音）。
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import {fileURLToPath} from 'node:url';

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), '..');
const fxSource = fs.readFileSync(
    path.join(root, 'src', 'gui', 'assets', 'audio-fx.js'), 'utf8');

let failures = 0;
function check(name, ok, detail) {
    if (ok) console.log(`[PASS] ${name} -- ${detail ?? ''}`);
    else {
        failures += 1;
        console.error(`[FAIL] ${name} -- ${detail ?? ''}`);
    }
}

class FakeParam {
    constructor(value = 0) {
        this.value = value;
        this.calls = [];
    }
    setTargetAtTime(value, start, timeConstant) {
        this.value = value;
        this.calls.push([value, start, timeConstant]);
    }
}

class FakeNode {
    constructor(ctx, kind) {
        this.ctx = ctx;
        this.kind = kind;
        this.gain = new FakeParam(1);
        this.frequency = new FakeParam(0);
        this.Q = new FakeParam(1);
        this.delayTime = new FakeParam(0);
        this.type = '';
        this.outputs = [];
    }
    connect(dest, outputIndex, inputIndex) {
        this.outputs.push([dest, outputIndex ?? 0, inputIndex ?? 0]);
        return dest;
    }
}

class FakeAudioContext {
    constructor() {
        this.state = 'suspended';
        this.currentTime = 0;
        this.destination = new FakeNode(this, 'destination');
        this.created = [];
        this.sourceCount = 0;
        sandbox.__ctxCount += 1;
        sandbox.__lastCtx = this;
    }
    make(kind) {
        const node = new FakeNode(this, kind);
        this.created.push(node);
        return node;
    }
    createGain() { return this.make('gain'); }
    createBiquadFilter() { return this.make('filter'); }
    createDelay() { return this.make('delay'); }
    createChannelSplitter() { return this.make('splitter'); }
    createChannelMerger() { return this.make('merger'); }
    createMediaElementSource(element) {
        if (element.__sourceTaken) throw new Error('already connected');
        element.__sourceTaken = true;
        this.sourceCount += 1;
        return this.make('source');
    }
    resume() {
        this.state = 'running';
        return Promise.resolve();
    }
}

const sandbox = {
    window: null,
    __ctxCount: 0,
    __lastCtx: null,
    AudioContext: FakeAudioContext,
    console,
};
sandbox.window = sandbox;
vm.createContext(sandbox);
vm.runInContext(fxSource, sandbox, {filename: 'audio-fx.js'});
const fx = sandbox.AudioFx;

// ---- pure helpers -------------------------------------------------------
check('AudioFx is exported', !!fx && typeof fx.attach === 'function');
check('10 band frequencies from 32 Hz to 16 kHz',
    fx.FREQUENCIES.length === 10 && fx.FREQUENCIES[0] === 32
    && fx.FREQUENCIES[9] === 16000, JSON.stringify(fx.FREQUENCIES));
check('every preset has 10 numeric gains',
    Object.values(fx.PRESETS).every((arr) => arr.length === 10
        && arr.every((v) => Number.isFinite(v))),
    Object.keys(fx.PRESETS).join(','));
check('needsGraph is false when nothing is on',
    !fx.needsGraph({eq_enabled: false, surround_level: 0}));
check('needsGraph is true for the equalizer alone',
    fx.needsGraph({eq_enabled: true, surround_level: 0}));
check('needsGraph is true for surround alone',
    fx.needsGraph({eq_enabled: false, surround_level: 20}));
check('normalizeBands pads and clamps',
    JSON.stringify(fx.normalizeBands([20, -20, 3])) === JSON.stringify(
        [12, -12, 3, 0, 0, 0, 0, 0, 0, 0]));

// ---- effects off: never touch the audio element ------------------------
const audio = {id: 'audio'};
const off = fx.sync(audio, {eq_enabled: false, eq_bands: [], surround_level: 0});
check('sync with everything off does not build a context',
    off === false && sandbox.__ctxCount === 0 && !audio.__sourceTaken,
    `ctxCount=${sandbox.__ctxCount}`);

// ---- turning the equalizer on builds the graph --------------------------
const bands = [6, 5, 4, 3, 2, 1, 0, -1, -2, -3];
const on = fx.sync(audio, {eq_enabled: true, eq_bands: bands, surround_level: 50});
const ctx = sandbox.__lastCtx;
check('sync attaches the element and resumes the context',
    on === true && audio.__sourceTaken === true && ctx.state === 'running');
const filters = ctx.created.filter((n) => n.kind === 'filter');
check('ten peaking filters at the band frequencies',
    filters.length === 10
    && filters.every((f) => f.type === 'peaking')
    && filters.every((f, i) => f.frequency.value === fx.FREQUENCIES[i]),
    filters.map((f) => f.frequency.value).join(','));
check('each filter gain follows eq_bands',
    filters.every((f, i) => f.gain.value === bands[i]),
    filters.map((f) => f.gain.value).join(','));

const gains = ctx.created.filter((n) => n.kind === 'gain');
const input = gains[0];
const preamp = gains[1];
const dry = gains[2];
const wet = gains[gains.length - 1];   // 两个反相增益之后最后建的那个
check('input feeds preamp, preamp feeds the first filter',
    input.outputs.some(([d]) => d === preamp)
    && preamp.outputs.some(([d]) => d === filters[0]));
check('filters are chained in order',
    filters.slice(0, -1).every((f, i) => f.outputs.some(([d]) => d === filters[i + 1])));
check('dry path goes to destination',
    dry && dry.outputs.some(([d]) => d === ctx.destination));
check('preamp is turned down when bands boost',
    preamp.gain.value < 1, String(preamp.gain.value));
check('surround wet gain follows the level (50% => 0.425)',
    Math.abs(wet.gain.value - 0.425) < 1e-6, String(wet.gain.value));

const splitter = ctx.created.find((n) => n.kind === 'splitter');
const merger = ctx.created.find((n) => n.kind === 'merger');
const delays = ctx.created.filter((n) => n.kind === 'delay');
check('last filter feeds the channel splitter and the dry gain',
    filters[9].outputs.some(([d]) => d === splitter)
    && filters[9].outputs.some(([d]) => d === dry));
check('splitter routes left/right straight through to the merger',
    splitter.outputs.some(([d, out, inp]) => d === merger && out === 0 && inp === 0)
    && splitter.outputs.some(([d, out, inp]) => d === merger && out === 1 && inp === 1));
check('cross feeds go through the two delays with inverted gain',
    delays.length === 2
    && delays.every((d) => d.delayTime.value === 0.012)
    && splitter.outputs.some(([d, out]) => d === delays[0] && out === 1)
    && splitter.outputs.some(([d, out]) => d === delays[1] && out === 0)
    && delays.every((d) => d.outputs.some(([next]) => next.kind === 'gain'
        && Math.abs(next.gain.value + 0.6) < 1e-9)));
check('the wet merger goes into the wet gain and destination',
    merger.outputs.some(([d]) => d === wet)
    && wet.outputs.some(([d]) => d === ctx.destination));

// ---- attaching the same element again is a no-op ------------------------
fx.sync(audio, {eq_enabled: true, eq_bands: bands, surround_level: 50});
check('re-sync does not create a second source',
    ctx.sourceCount === 1 && sandbox.__ctxCount === 1,
    `sources=${ctx.sourceCount} ctx=${sandbox.__ctxCount}`);

// ---- turning it off zeroes the graph -----------------------------------
fx.sync(audio, {eq_enabled: false, eq_bands: bands, surround_level: 0});
check('disabling the equalizer flattens every band',
    filters.every((f) => f.gain.value === 0));
check('preamp returns to unity and wet to zero',
    preamp.gain.value === 1 && wet.gain.value === 0,
    `${preamp.gain.value} / ${wet.gain.value}`);

// ---- preset helper ------------------------------------------------------
check('preset lookup returns the preset table',
    JSON.stringify(fx.settingsFromPreset('rock')) === JSON.stringify(fx.PRESETS.rock));
check('custom preset keeps the current bands',
    JSON.stringify(fx.settingsFromPreset('custom', [1, 2])) === JSON.stringify(
        [1, 2, 0, 0, 0, 0, 0, 0, 0, 0]));
check('unknown preset falls back to flat',
    JSON.stringify(fx.settingsFromPreset('nope')) === JSON.stringify(fx.PRESETS.flat));

if (failures) {
    console.error(`\n${failures} check(s) failed`);
    process.exit(1);
}
console.log('\nall audio-fx checks passed');
