"""
config モジュールのテスト
端末名と収集対象の既定値を検証する。
"""

import config


class TestDeviceDefaults:
    """端末ごとの既定値のテスト"""

    def test_mac_platform_is_mac(self):
        assert config.default_device_name("darwin") == "Mac"

    def test_windows_platform_is_win(self):
        assert config.default_device_name("win32") == "Win"

    def test_mac_collects_only_pc_local_sources(self):
        assert config.default_collectors("Mac") == ("activitywatch", "whatpulse")

    def test_win_collects_everything(self):
        assert config.default_collectors("Win") == config.ALL_COLLECTORS


class TestParseCollectors:
    """COLLECTORS の解釈のテスト"""

    def test_strips_spaces_and_empty_items(self):
        assert config.parse_collectors(" activitywatch, ,whatpulse ") == (
            "activitywatch",
            "whatpulse",
        )

    def test_empty_string_is_empty(self):
        assert config.parse_collectors("") == ()


class TestWhatPulseDbPath:
    """WhatPulse の DB の既定の場所のテスト"""

    def test_mac_has_default_path(self):
        path = config.default_whatpulse_db_path("darwin")
        assert path is not None
        assert path.parts[-3:] == ("Application Support", "WhatPulse", "whatpulse.db")

    def test_win_has_no_default_until_confirmed(self):
        assert config.default_whatpulse_db_path("win32") is None
