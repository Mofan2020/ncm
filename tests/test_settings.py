"""Tests for the settings singleton (platform paths, persistence, clamping)."""
from __future__ import annotations

import os
import sys
from pathlib import Path

import pytest

from src.config import default_download_dir, get_settings
from src.version import APP_NAME


def test_config_path_uses_app_data_dir(isolated_home):
    settings = get_settings()
    path = settings.config_path
    assert path.name == "settings.yaml"
    assert APP_NAME in str(path)
    if sys.platform == "darwin":
        assert str(path).startswith(str(isolated_home))
    assert path.parent.is_dir(), "the config directory is created on demand"


def test_defaults(isolated_home):
    settings = get_settings()
    assert settings.download.quality == "standard"
    assert settings.download.max_concurrent == 2
    assert settings.download.overwrite is False
    assert settings.ui.language == "zh_cn"
    assert settings.ui.theme == "system"
    # On by default: the session cookie is written to disk after a login,
    # so the app comes back with the account still signed in.
    assert settings.auth.remember_login is True
    assert settings.debug is False


def test_roundtrip_persistence(isolated_home):
    from src.config import settings as settings_module

    settings = get_settings()
    settings.update_download(quality="lossless", max_concurrent=3, overwrite=True,
                             hires_enabled=True, download_dir="/tmp/somewhere")
    settings.update_ui(language="en_us", theme="dark")
    settings.update_auth(remember_login=True, saved_cookie="MUSIC_U=abc")

    settings_module.Settings._instance = None
    reloaded = get_settings()
    assert reloaded.download.quality == "lossless"
    assert reloaded.download.max_concurrent == 3
    assert reloaded.download.overwrite is True
    assert reloaded.download.hires_enabled is True
    assert reloaded.download.download_dir == "/tmp/somewhere"
    assert reloaded.ui.language == "en_us"
    assert reloaded.ui.theme == "dark"
    assert reloaded.auth.remember_login is True
    assert reloaded.auth.saved_cookie == "MUSIC_U=abc"


def test_a_string_false_for_hires_does_not_turn_it_on(isolated_home):
    """界面传的是 JSON，布尔可能变成字符串 "false"。

    `bool("false")` 是 True——所以这里必须走 `_as_bool`，否则用户明明
    关掉了 Hi-Res，重启之后它自己又开了。
    """
    settings = get_settings()
    settings.update_download(hires_enabled="false")
    assert settings.download.hires_enabled is False
    settings.update_download(hires_enabled="true")
    assert settings.download.hires_enabled is True


def test_bili_settings_survive_a_restart(isolated_home):
    """B站的设置以前只写进内存，重启就回默认值。"""
    from src.config import settings as settings_module

    settings = get_settings()
    settings.update_bili(quality=80, danmaku_enabled=False, danmaku_font_size=24,
                         danmaku_opacity=0.5, download_audio=False,
                         separate_player_window=False)

    settings_module.Settings._instance = None
    reloaded = get_settings()
    assert reloaded.bili.quality == 80
    assert reloaded.bili.danmaku_enabled is False
    assert reloaded.bili.danmaku_font_size == 24
    assert reloaded.bili.danmaku_opacity == pytest.approx(0.5)
    assert reloaded.bili.download_audio is False
    assert reloaded.bili.separate_player_window is False


def test_max_concurrent_is_clamped_to_three(isolated_home):
    settings = get_settings()
    settings.update_download(max_concurrent=99)
    assert settings.download.max_concurrent == 3
    settings.update_download(max_concurrent=0)
    assert settings.download.max_concurrent == 1
    settings.update_download(max_concurrent="2")
    assert settings.download.max_concurrent == 2


def test_unknown_keys_are_ignored(isolated_home):
    settings = get_settings()
    settings.update_download(quality="exhigh", skip_url_check=True, nonsense=1)
    assert settings.download.quality == "exhigh"
    assert not hasattr(settings.download, "skip_url_check")


def test_legacy_settings_file_with_stale_keys_still_loads(isolated_home):
    """An older settings.yaml (with removed fields) must not wipe the config."""
    from src.config import settings as settings_module

    path = get_settings().config_path
    path.write_text(
        "download:\n  quality: hires\n  skip_url_check: true\n  max_concurrent: 7\n"
        "ui:\n  language: en_us\n  theme: dark\n  unknown_field: x\n"
        "auth:\n  remember_login: true\n"
        "debug: true\n",
        encoding="utf-8",
    )
    settings_module.Settings._instance = None
    reloaded = get_settings()
    assert reloaded.download.quality == "hires"
    assert reloaded.download.max_concurrent == 7
    assert reloaded.ui.language == "en_us"
    assert reloaded.debug is True


def test_reset_restores_defaults(isolated_home):
    settings = get_settings()
    settings.update_download(quality="hires", max_concurrent=3)
    settings.reset()
    assert settings.download.quality == "standard"
    assert settings.download.max_concurrent == 2


def test_corrupt_file_falls_back_to_defaults(isolated_home):
    from src.config import settings as settings_module

    get_settings().config_path.write_text("not: [valid: yaml", encoding="utf-8")
    settings_module.Settings._instance = None
    settings = get_settings()
    assert settings.download.quality == "standard"


def test_default_download_dir_is_under_home(isolated_home):
    path = Path(default_download_dir())
    assert str(path).startswith(str(isolated_home))
    assert "Downloads" in str(path)


@pytest.mark.skipif(os.name == "nt", reason="POSIX only")
def test_config_dir_permissions_are_default(isolated_home):
    mode = get_settings().config_path.parent.stat().st_mode
    assert mode & 0o700  # owner can read/write/traverse


def test_settings_is_marked_ready_only_after_it_is_usable(isolated_home):
    """Another thread may grab the singleton mid-init; it must not look ready."""
    from src.config.settings import Settings

    Settings._instance = None
    seen = {}
    original = Settings._config_path_for_platform

    def spy(self):
        seen["ready_during_init"] = getattr(self, "_initialized", False)
        return original(self)

    Settings._config_path_for_platform = spy
    try:
        settings = Settings()
    finally:
        Settings._config_path_for_platform = original

    assert seen["ready_during_init"] is False
    assert settings.config_path.name.endswith(".yaml")


# ------------------------------------------------------- lyrics scroll delay
def test_the_lyrics_scroll_delay_defaults_to_four_seconds(isolated_home):
    settings = get_settings()
    assert settings.playback.lyrics_scroll_idle_seconds == 4


def test_the_lyrics_scroll_delay_is_clamped(isolated_home):
    """1-30 seconds: below one the panel would snap back while the user is
    still reading, above thirty it would look broken."""
    settings = get_settings()
    settings.update_playback(lyrics_scroll_idle_seconds=99)
    assert settings.playback.lyrics_scroll_idle_seconds == 30
    settings.update_playback(lyrics_scroll_idle_seconds=0)
    assert settings.playback.lyrics_scroll_idle_seconds == 1
    settings.update_playback(lyrics_scroll_idle_seconds=-5)
    assert settings.playback.lyrics_scroll_idle_seconds == 1
    settings.update_playback(lyrics_scroll_idle_seconds="12")
    assert settings.playback.lyrics_scroll_idle_seconds == 12


def test_the_lyrics_scroll_delay_survives_a_restart(isolated_home):
    from src.config import settings as settings_module

    settings = get_settings()
    settings.update_playback(lyrics_scroll_idle_seconds=9)
    settings_module.Settings._instance = None
    reloaded = get_settings()
    assert reloaded.playback.lyrics_scroll_idle_seconds == 9


# ------------------------------------------------------- update switches
def test_the_update_switches_are_off_by_default(isolated_home):
    """A pre-release must not be offered and the certificate must be
    checked until the user says otherwise."""
    settings = get_settings()
    assert settings.ui.update_include_prerelease is False
    assert settings.ui.update_skip_ssl_verify is False


def test_the_update_switches_survive_a_restart(isolated_home):
    from src.config import settings as settings_module

    settings = get_settings()
    settings.update_ui(update_include_prerelease=True, update_skip_ssl_verify=True)

    settings_module.Settings._instance = None
    reloaded = get_settings()
    assert reloaded.ui.update_include_prerelease is True
    assert reloaded.ui.update_skip_ssl_verify is True


def test_the_update_switches_are_read_as_booleans(isolated_home):
    """The UI sends JSON, so a switch may arrive as the string "true"."""
    settings = get_settings()
    settings.update_ui(update_include_prerelease="true", update_skip_ssl_verify="false")
    assert settings.ui.update_include_prerelease is True
    assert settings.ui.update_skip_ssl_verify is False


def test_hidden_sections_are_normalized_and_persisted(isolated_home):
    from src.config import settings as settings_module

    settings = get_settings()
    assert settings.ui.hidden_sections == []
    settings.update_ui(hidden_sections=["youtube", "not-a-section", "bili", "youtube", 3])
    assert settings.ui.hidden_sections == ["youtube", "bili"]

    settings_module.Settings._instance = None
    reloaded = get_settings()
    assert reloaded.ui.hidden_sections == ["youtube", "bili"]

    reloaded.update_ui(hidden_sections="youtube")
    assert reloaded.ui.hidden_sections == []
