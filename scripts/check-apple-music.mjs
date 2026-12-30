#!/usr/bin/env node
/**
 * The one-click "download + import to Apple Music" wiring.
 *
 * The backend method and the visible button are two separate halves; a
 * missing bridge call or a button that is shown on unsupported platforms is
 * invisible until someone clicks it.  The functions are pulled out of the
 * real app.js and run against a fake bridge.
 *
 * Run:  node scripts/check-apple-music.mjs
 */
import fs from 'node:fs';
import path from 'node:path';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';

const root = path.dirname(path.dirname(fileURLToPath(import.meta.url)));
const assets = path.join(root, 'src', 'gui', 'assets');
const app = fs.readFileSync(path.join(assets, 'app.js'), 'utf8');
const index = fs.readFileSync(path.join(assets, 'index.html'), 'utf8');
const css = fs.readFileSync(path.join(assets, 'style.css'), 'utf8');

function assert(condition, message) {
    if (!condition) throw new Error(message);
}

function extract(name) {
    const asyncStart = app.indexOf(`async function ${name}(`);
    const plainStart = app.indexOf(`function ${name}(`);
    const start = asyncStart >= 0 ? asyncStart : plainStart;
    if (start < 0) throw new Error(`${name} is not in app.js`);
    let depth = 0;
    let seen = false;
    for (let i = app.indexOf('{', start); i < app.length; i += 1) {
        const ch = app[i];
        if (ch === '{') { depth += 1; seen = true; }
        else if (ch === '}') {
            depth -= 1;
            if (seen && depth === 0) return app.slice(start, i + 1);
        }
    }
    throw new Error(`the end of ${name} was not found`);
}

// Static wiring: the button, the hidden-until-supported rule and the call.
assert(index.includes('id="pb-apple-music"'), 'the player bar has no Apple Music button');
assert(index.includes('data-i18n-title="apple_music.action"'), 'the player bar button has no title');
assert(/\.apple-music-only\s*\{\s*display:\s*none;/.test(css), 'Apple Music buttons are not hidden by default');
assert(/body\.apple-music-available\s+\.apple-music-only\s*\{[^}]*display:\s*inline-flex;/.test(css),
    'the body class does not reveal the Apple Music buttons');
assert(app.includes("state.api.apple_music_available()"), 'capability is never queried');
assert(app.includes("state.api.download_song_to_apple_music(song)"), 'the bridge method is never called');

// Functional check with the real functions and a fake bridge.
const code = [
    extract('loadAppleMusicCapability'),
    extract('downloadSongToAppleMusic'),
    extract('onAppleMusicImportStatus'),
    extract('onAppleMusicImportResult'),
].join('\n');

const calls = [];
const toasts = [];
let toggled = null;
const state = {
    appleMusicAvailable: false,
    api: {
        apple_music_available: async () => true,
        download_song_to_apple_music: async (song) => { calls.push(song); return { success: true, queued: true }; },
    },
};
const context = vm.createContext({
    state,
    bridgeHas: (name) => ['apple_music_available', 'download_song_to_apple_music'].includes(name),
    document: { body: { classList: { toggle: (name, on) => { toggled = [name, on]; } } } },
    t: (key, params = {}) => `${key} ${Object.values(params).join('|')}`,
    showToast: (kind, text) => toasts.push([kind, text]),
    bridgeFailure: (payload) => `ERR:${payload.error_key || ''}`,
    player: { current: null },
});
vm.runInContext(code, context);

await context.loadAppleMusicCapability();
assert(state.appleMusicAvailable === true, 'capability true did not stick');
assert(toggled && toggled[0] === 'apple-music-available' && toggled[1] === true,
    'body class was not toggled on');

await context.downloadSongToAppleMusic({
    id: 123, name: '夜曲', artists: '周杰伦', album: '十一月的萧邦',
    cover_url: 'https://example.invalid/a.jpg', source: 'online', duration: 1000,
});
assert(calls.length === 1, 'the bridge was not called exactly once');
assert(calls[0].id === '123' && calls[0].album === '十一月的萧邦' && calls[0].cover_url.includes('a.jpg'),
    'the track payload lost fields');
assert(toasts.some(([kind, text]) => kind === 'info' && text.startsWith('apple_music.queued')),
    'queuing produced no toast');

toasts.length = 0;
context.onAppleMusicImportResult({ success: true, name: '夜曲', metadata_status: 'partial' });
assert(toasts.some(([kind]) => kind === 'success'), 'a successful import showed no success toast');
assert(toasts.some(([kind]) => kind === 'warning'), 'a partial metadata result showed no warning');

toasts.length = 0;
context.onAppleMusicImportResult({ success: false, name: '夜曲', error_key: 'apple_music.error_permission' });
assert(toasts.some(([kind, text]) => kind === 'error' && text.includes('apple_music.error_permission')),
    'a failed import did not surface the error key');

console.log('apple music checks passed');
