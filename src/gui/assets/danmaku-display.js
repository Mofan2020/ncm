/**
 * SkycMedia - the danmaku display rules.
 *
 * The main window and the player window each draw their own danmaku, but
 * they must agree on how a danmaku is drawn: same font size, same colour,
 * same speed, same collision handling.  This file is that shared answer,
 * loaded by both index.html and bili-player.html.
 *
 * The rules themselves (which danmaku are shown at all) live in Python,
 * in src/core/danmaku_prefs.py -- they are applied to the list before it
 * reaches the frontend.  What is left here is what has to be decided
 * *while* the danmaku are on the picture: where a new one goes and how
 * long it takes to cross.
 */
'use strict';

/** How the scrolling danmaku deal with each other. */
const DanmakuDisplay = {
    /** Seconds a scrolling danmaku needs to cross the picture. */
    DEFAULT_SPEED: 8,

    /**
     * The display settings, read from the backend.
     *
     * `bili` is the `bili` block of get_settings().  Everything is
     * optional: an empty object means "everything as it was".
     */
    settings(bili) {
        const source = bili || {};
        const speed = Number(source.danmaku_speed);
        return {
            fontSize: Number(source.danmaku_font_size) || 18,
            opacity: source.danmaku_opacity === undefined
                ? 0.9 : Number(source.danmaku_opacity),
            // The crossing time.  Longer means slower, so the slider
            // value is the number of seconds, not a multiplier.
            speed: speed >= 4 && speed <= 20 ? speed : this.DEFAULT_SPEED,
            // "normal" lets them overlap, "block" keeps them apart,
            // "precise" keeps them apart and puts the fixed ones on
            // exact rows.
            mode: ['normal', 'block', 'precise'].indexOf(source.danmaku_display_mode) >= 0
                ? source.danmaku_display_mode : 'normal',
            areas: Array.isArray(source.danmaku_areas) ? source.danmaku_areas : [],
            merge: source.danmaku_merge_mode || 'none',
            density: Number(source.danmaku_density) || 0,
            maxCount: Number(source.danmaku_max_count) || 0
        };
    },

    /**
     * The mode a danmaku is drawn in: where it sits on the picture.
     *
     * 1 scrolling, 4 bottom, 5 top.  Anything else is treated as
     * scrolling, which is what B站 does with the exotic modes too.
     */
    position(mode) {
        const value = Number(mode) || 1;
        if (value === 4) return 'bottom';
        if (value === 5) return 'top';
        return 'scroll';
    },

    /**
     * Whether a danmaku may be shown at all.
     *
     * `areas` is the list the user picked.  An empty list means every
     * position is allowed.
     */
    allows(settings, item) {
        if (!item) return false;
        if (!settings.areas || !settings.areas.length) return true;
        return settings.areas.indexOf(DanmakuDisplay.position(item.mode)) >= 0;
    },

    /**
     * The rows the danmaku may use.
     *
     * A scrolling danmaku needs a free line: two of them on the same
     * line at the same time would sit on top of each other.  The rows
     * remember until when they are busy.
     *
     * `rows` is the array of "busy until" timestamps, `now` the current
     * playback time, `seconds` how long one danmaku stays on the
     * picture.
     */
    pickRow(rows, now, seconds) {
        const life = Number(seconds) > 0 ? Number(seconds) : this.DEFAULT_SPEED;
        for (let index = 0; index < rows.length; index += 1) {
            if (rows[index] <= now) {
                rows[index] = now + life;
                return index;
            }
        }
        rows.push(now + life);
        return rows.length - 1;
    },

    /**
     * The row a fixed (top / bottom) danmaku uses.
     *
     * The fixed ones do not scroll, so they are stacked: each one takes
     * the next line below the previous one.  `used` counts how many are
     * on the picture at the moment.
     */
    fixedRow(used) {
        return Math.max(0, Number(used) || 0);
    },

    /**
     * The colour of a danmaku.
     *
     * The user may pick one colour for all of them; without that the
     * colour the sender chose is kept.
     */
    color(item, forced) {
        if (forced !== undefined && forced !== null && forced !== '') {
            const value = Number(forced);
            if (Number.isFinite(value)) {
                return '#' + ('000000' + (value & 0xFFFFFF).toString(16)).slice(-6);
            }
        }
        const own = Number(item && item.color);
        const value = Number.isFinite(own) ? (own & 0xFFFFFF) : 0xFFFFFF;
        return '#' + ('000000' + value.toString(16)).slice(-6);
    },

    /**
     * The CSS class of a danmaku, given the display mode.
     *
     * "block" and "precise" both keep the danmaku off each other's
     * lines; "precise" additionally puts the fixed ones on exact rows
     * instead of a percentage of the picture.
     */
    classes(item, mode) {
        const position = this.position(item.mode);
        const out = [];
        if (position === 'bottom') out.push('is-bottom');
        else if (position === 'top') out.push('is-top');
        if (mode === 'block' || mode === 'precise') out.push('is-blocked');
        if (mode === 'precise') out.push('is-precise');
        return out;
    },

    /**
     * The pixel size of a danmaku.
     *
     * The user's font size is the base; a danmaku that asks for a
     * bigger or smaller one keeps the difference, scaled down so the
     * result stays around the base.
     */
    size(item, base) {
        const wanted = Number(base) || 18;
        const own = Number(item && item.size);
        if (!Number.isFinite(own) || !own) return wanted;
        // B站's own sizes are 12, 18, 25 and 29.  25 is the normal
        // one, so the ratio against it is what the user asked for.
        const ratio = own / 25;
        return Math.max(8, Math.round(wanted * ratio));
    },

    /**
     * The colours B站 offers for a danmaku.
     *
     * The value is the decimal number the API uses; the key is the
     * suffix of the i18n key that names it.
     */
    palette() {
        return [
            { value: 16777215, key: 'white' },
            { value: 16711680, key: 'red' },
            { value: 16744448, key: 'orange' },
            { value: 16776960, key: 'yellow' },
            { value: 65280, key: 'green' },
            { value: 52224, key: 'lime' },
            { value: 65535, key: 'cyan' },
            { value: 32896, key: 'sky' },
            { value: 255, key: 'blue' },
            { value: 6710886, key: 'indigo' },
            { value: 13369344, key: 'purple' },
            { value: 16711935, key: 'magenta' },
            { value: 16765260, key: 'pink' }
        ];
    },

    /** The colour as a hex string, for the colour picker. */
    hex(value) {
        const number = Number(value);
        if (!Number.isFinite(number)) return '#ffffff';
        return '#' + ('000000' + (number & 0xFFFFFF).toString(16)).slice(-6);
    },

    /** The colour from a hex string, for the colour picker. */
    decimal(hexValue) {
        const text = String(hexValue || '').replace('#', '').trim();
        if (!/^[0-9a-fA-F]{6}$/.test(text)) return 0;
        return parseInt(text, 16);
    }
};

if (typeof window !== 'undefined') {
    window.DanmakuDisplay = DanmakuDisplay;
}
