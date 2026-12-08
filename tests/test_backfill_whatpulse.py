"""
過去分の書き換えツール（tools/backfill_whatpulse.py）の書き換え内容の組み立てのテスト
"""

from tools.backfill_whatpulse import plan_page

_STATS = {"keys": 13694, "clicks": 3405, "scrolls": 2378, "download_mb": 2741.7, "upload_mb": 826.5}
_OK = {"status": "ok", "stats": _STATS, "error": ""}
_NO_DATA = {"status": "no_data", "stats": None, "error": ""}


def _rt(text):
    return [{"plain_text": text}]


def _block(block_id, block_type, text=""):
    return {"id": block_id, "type": block_type, block_type: {"rich_text": _rt(text)}}


def _table(block_id, rows):
    return {
        "id": block_id,
        "type": "table",
        "table": {},
        "children": [
            {"type": "table_row", "table_row": {"cells": [_rt(c) for c in row]}} for row in rows
        ],
    }


def _page():
    return [
        _block("h-hl", "heading_3", "🔖 Highlights"),
        _block("hl-1", "numbered_list_item", "Code を最も使用（2h 00m）"),
        _block("hl-wp", "numbered_list_item", "キー入力: 228回 / クリック: 303回"),
        _block("h-tt", "heading_3", "⏱ Time Tracking"),
        _table("t-tt", [["アプリ", "時間"], ["Code", "2h 00m"]]),
        _block("h-wp", "heading_3", "⌨️ Input & Network (WhatPulse)"),
        _table(
            "t-wp",
            [
                ["項目", "値"], ["キー入力", "228 回"], ["クリック", "303 回"],
                ["スクロール", "152 回"], ["ダウンロード", "168.4 MB"],
                ["アップロード", "25.0 MB"], ["稼働時間", "1h 11m"],
            ],
        ),
        _block("p-footer", "paragraph", "自動生成"),
    ]


def _inserted_rows(plan, after_id):
    for kind, arg in plan.ops:
        if kind == "insert_after" and arg[0] == after_id:
            table = arg[1][0]["table"]
            return [
                [cell[0]["text"]["content"] for cell in row["table_row"]["cells"]]
                for row in table["children"]
            ]
    return None


class TestPlanPage:
    def test_ok_day_rewrites_three_places(self):
        plan = plan_page("2026-12-03", "page", _page(), _OK, 506 * 60)

        assert ("delete", "t-wp") in plan.ops
        wp_rows = _inserted_rows(plan, "h-wp")
        assert ["キー入力", "13,694 回"] in wp_rows
        assert all(row[0] != "稼働時間" for row in wp_rows)

        assert ("update_numbered", ("hl-wp", "キー入力: 13,694回 / クリック: 3,405回")) in plan.ops

        assert ("delete", "t-tt") in plan.ops
        assert _inserted_rows(plan, "h-tt") == [
            ["アプリ", "時間"], ["合計（操作していた時間）", "8h 26m"], ["Code", "2h 00m"],
        ]

    def test_insert_comes_before_delete(self):
        plan = plan_page("2026-12-03", "page", _page(), _OK, 60)

        kinds = [(kind, arg[0] if kind == "insert_after" else arg) for kind, arg in plan.ops]
        assert kinds.index(("insert_after", "h-wp")) < kinds.index(("delete", "t-wp"))

    def test_no_data_day_replaces_table_with_note_and_drops_highlight(self):
        plan = plan_page("2026-12-04", "page", _page(), _NO_DATA, 0)

        inserted = next(arg[1] for kind, arg in plan.ops if kind == "insert_after" and arg[0] == "h-wp")
        assert inserted[0]["type"] == "paragraph"
        assert ("delete", "t-wp") in plan.ops
        assert ("delete", "hl-wp") in plan.ops
        assert not any(kind == "insert_after" and arg[0] == "h-tt" for kind, arg in plan.ops)

    def test_already_converted_page_has_no_ops(self):
        blocks = [
            _block("h-tt", "heading_3", "⏱ Time Tracking"),
            _table("t-tt", [["アプリ", "時間"], ["合計（操作していた時間）", "1h 00m"]]),
            _block("h-wp", "heading_3", "⌨️ Input & Network (WhatPulse)"),
            _block("p-wp", "paragraph", "この日は WhatPulse の記録なし（PC 未使用）"),
        ]

        assert plan_page("2026-12-04", "page", blocks, _NO_DATA, 3600).ops == []

    def test_page_without_whatpulse_section_is_left_alone(self):
        blocks = [_block("h-hl", "heading_3", "🔖 Highlights")]

        plan = plan_page("2026-10-03", "page", blocks, _OK, 0)

        assert plan.ops == []
        assert "WhatPulse の節なし（触らない）" in plan.notes

    def test_rewritten_page_has_no_ops(self):
        blocks = [
            _block("h-hl", "heading_3", "🔖 Highlights"),
            _block("hl-wp", "numbered_list_item", "キー入力: 13,694回 / クリック: 3,405回"),
            _block("h-tt", "heading_3", "⏱ Time Tracking"),
            _table("t-tt", [["アプリ", "時間"], ["合計（操作していた時間）", "8h 26m"]]),
            _block("h-wp", "heading_3", "⌨️ Input & Network (WhatPulse)"),
            _table(
                "t-wp",
                [
                    ["項目", "値"], ["キー入力", "13,694 回"], ["クリック", "3,405 回"],
                    ["スクロール", "2,378 回"], ["ダウンロード", "2741.7 MB"],
                    ["アップロード", "826.5 MB"],
                ],
            ),
        ]

        assert plan_page("2026-12-03", "page", blocks, _OK, 506 * 60).ops == []
