"""音效设置（均衡器 / 3D 环绕）的持久化与界面接线。

DSP 本身在 ``scripts/check-audio-fx.mjs`` 里用假 AudioContext 验；这里管
「设置存得下、读得回、界面控件齐、文案都有」。
"""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
ASSETS = ROOT / "src" / "gui" / "assets"
I18N = ROOT / "src" / "i18n"

HTML = (ASSETS / "index.html").read_text(encoding="utf-8")
APP_JS = (ASSETS / "app.js").read_text(encoding="utf-8")
STYLE = (ASSETS / "style.css").read_text(encoding="utf-8")
FX_JS = (ASSETS / "audio-fx.js").read_text(encoding="utf-8")


def _catalogue(name: str) -> dict:
    return json.loads((I18N / f"{name}.json").read_text(encoding="utf-8"))


def _flat(data: dict, prefix: str = "") -> dict:
    out: dict = {}
    for key, value in data.items():
        path = f"{prefix}{key}"
        if isinstance(value, dict):
            out.update(_flat(value, path + "."))
        else:
            out[path] = value
    return out


# ------------------------------------------------------------------ settings


def test_playback_settings_defaults_are_flat():
    from src.config.settings import PlaybackSettings

    playback = PlaybackSettings()
    assert playback.eq_enabled is False
    assert playback.eq_preset == "flat"
    assert playback.eq_bands == [0.0] * 10
    assert playback.surround_level == 0


def test_fill_settings_normalises_the_effects_fields(tmp_path):
    from src.config.settings import Settings

    settings = Settings()
    settings._config_path = tmp_path / "settings.yaml"
    settings._data.playback.eq_enabled = 1
    settings._data.playback.eq_preset = "bogus"
    settings._data.playback.eq_bands = [30, -30, 4]           # 短列表 + 越界
    settings._data.playback.surround_level = 500
    settings._normalize()
    playback = settings.playback
    assert playback.eq_enabled is True
    assert playback.eq_preset == "flat"
    assert playback.eq_bands == [12.0, -12.0, 4.0] + [0.0] * 7
    assert playback.surround_level == 100

    settings._data.playback.eq_bands = "not a list"
    settings._data.playback.surround_level = -5
    settings._normalize()
    assert settings.playback.eq_bands == [0.0] * 10
    assert settings.playback.surround_level == 0


def test_settings_round_trip_through_the_yaml_file(bridge):
    """设置弹窗保存的字段真的写进 yaml，重新 load 还在。"""
    from src.gui.bridge import GuiBridge

    saved = bridge.update_settings("playback", {
        "eq_enabled": True,
        "eq_preset": "rock",
        "eq_bands": [4, 3, 1, -1, -2, -1, 2, 3, 4, 4],
        "surround_level": 35,
        "exclusive_mode": "assisted",   # normalize 会把不认识的值改回 off
    })
    assert saved["success"] is True
    playback = saved["settings"]["playback"]
    assert playback["eq_enabled"] is True
    assert playback["eq_preset"] == "rock"
    assert playback["eq_bands"] == [4.0, 3.0, 1.0, -1.0, -2.0, -1.0, 2.0, 3.0, 4.0, 4.0]
    assert playback["surround_level"] == 35
    assert playback["exclusive_mode"] == "off"

    bridge.settings.load()
    assert bridge.settings.playback.eq_bands[0] == 4.0
    assert bridge.settings.playback.surround_level == 35

    # 清掉刚才的独立实例，别让别的测试挑到它
    del GuiBridge


def test_playback_whitelist_keeps_the_old_dead_settings_too(bridge):
    """crossfade / exclusive / sleep timer 以前不在白名单里，存不下来。"""
    saved = bridge.update_settings("playback", {
        "crossfade_duration": 4.0,
        "sleep_timer_minutes": 30,
    })
    playback = saved["settings"]["playback"]
    assert playback["crossfade_duration"] == 4.0
    assert playback["sleep_timer_minutes"] == 30


# ------------------------------------------------------------------- 界面


def test_the_sound_effect_controls_exist():
    for element_id in ("eq-enabled-check", "eq-preset-select", "eq-bands",
                       "surround-level", "surround-level-value", "btn-eq-reset"):
        assert f'id="{element_id}"' in HTML, element_id


def test_every_preset_has_an_option():
    for preset in ("flat", "pop", "rock", "jazz", "classical", "bass",
                   "vocal", "electronic", "custom"):
        assert f'<option value="{preset}"' in HTML, preset


def test_audio_fx_is_loaded_before_app_js():
    fx = HTML.find('<script src="audio-fx.js"></script>')
    app = HTML.find('<script src="app.js"></script>')
    assert fx != -1 and app != -1 and fx < app


def test_app_js_wires_the_effect_controls():
    assert "AudioFx.sync(audio, soundEffectSettings())" in APP_JS
    assert "AudioFx.resume()" in APP_JS
    assert "bindSoundEffects()" in APP_JS
    assert "applySoundEffects(playback);" in APP_JS
    assert "applySoundEffects(state.settings.playback);" in APP_JS
    assert "fillSoundEffectsForm(s.playback || {})" in APP_JS
    assert "eq_bands: readEqBands()" in APP_JS


def test_effect_state_survives_into_the_audio_fx_module():
    """app.js 用的字段名和 audio-fx.js 读的字段名要对得上。"""
    for field in ("eq_enabled", "eq_bands", "surround_level"):
        assert field in FX_JS
        assert field in APP_JS


def test_effect_styles_exist():
    assert ".eq-bands" in STYLE
    assert ".eq-band" in STYLE


def test_effect_i18n_keys_exist_in_both_languages():
    zh = _flat(_catalogue("zh_cn"))
    en = _flat(_catalogue("en_us"))
    used = set(re.findall(r'data-i18n="(settings\.[^"]*(?:eq|surround|sound_effects)[^"]*)"', HTML))
    assert used, "the settings page should reference the sound effect keys"
    missing_zh = sorted(k for k in used if k not in zh)
    missing_en = sorted(k for k in used if k not in en)
    assert missing_zh == [], missing_zh
    assert missing_en == [], missing_en


def test_exclusive_mode_offers_only_the_mode_that_works():
    """设备级独占（wasapi/coreaudio）浏览器内核做不到，下拉里不再提供。"""
    assert '<option value="wasapi"' not in HTML
    assert '<option value="coreaudio"' not in HTML
    assert '<option value="off"\n                            data-i18n="player.exclusive_mode_off">' in HTML \
        or 'value="off" data-i18n="player.exclusive_mode_off"' in HTML
    assert 'value="auto" data-i18n="player.exclusive_mode_auto"' in HTML


def test_legacy_exclusive_values_are_mapped_to_auto(tmp_path):
    from src.config.settings import Settings

    settings = Settings()
    settings._config_path = tmp_path / "settings.yaml"
    for legacy in ("wasapi", "coreaudio"):
        settings._data.playback.exclusive_mode = legacy
        settings._normalize()
        assert settings.playback.exclusive_mode == "auto"
    settings._data.playback.exclusive_mode = "nonsense"
    settings._normalize()
    assert settings.playback.exclusive_mode == "off"


def test_audio_focus_pauses_the_other_players_when_enabled():
    assert "function initAudioFocus()" in APP_JS
    assert "initAudioFocus();" in APP_JS
    assert "document.addEventListener('play'" in APP_JS
    assert "playback.exclusive_mode === 'off'" in APP_JS
    assert "document.querySelectorAll('audio, video')" in APP_JS
