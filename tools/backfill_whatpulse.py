"""
作成済みの Daily Digest（この端末の分）を、ステップ1の新しい形にそろえる（DLY-45）。

書き換えるのは次の3か所だけで、ほかのブロックには触らない。
    - WhatPulse の表 … ローカル DB の日別集計で入れ直し、「稼働時間」の行を外す。
      キー入力・クリックが無い日は「記録なし（PC 未使用）」の1行にする
    - Highlights の「キー入力: ◯回 / クリック: ◯回」の行
    - Time Tracking の表 … 先頭に「合計（操作していた時間）」の行を足す（ActivityWatch の合計）

使い方（リポジトリ直下で）:
    python -m tools.backfill_whatpulse           # dry-run。変更点の一覧を出すだけ
    python -m tools.backfill_whatpulse --apply   # 全ページをバックアップしてから書き換える
    python -m tools.backfill_whatpulse --apply --date 2026-12-03   # 1日だけ
"""

import argparse
import json
import logging
import sys
import time
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path
from typing import Any

import requests
from notion_client import Client

import config
import formatter
import uploader
from collectors import activitywatch_collector, whatpulse_collector
from collectors.whatpulse_collector import WhatPulseResult

logger = logging.getLogger(__name__)

# uploader と同じ版にそろえる。新しい版では children の挿入位置の指定方法が変わっているため
_NOTION_VERSION = "2022-06-28"
_BACKUP_ROOT = Path(__file__).resolve().parent.parent / ".backup"
_REQUEST_INTERVAL_SECONDS = 0.35

WHATPULSE_HEADING = formatter.WHATPULSE_SECTION_HEADING.removeprefix("### ")
TIME_TRACKING_HEADING = "⏱ Time Tracking"
HIGHLIGHTS_HEADING = "🔖 Highlights"
HIGHLIGHT_PREFIX = "キー入力:"
TOTAL_ROW_LABEL = "合計（操作していた時間）"


@dataclass
class PagePlan:
    """1ページ分の書き換え内容。ops は Notion に送る順に並べる。"""

    date: str
    page_id: str
    ops: list[tuple[str, Any]] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)


def _plain(rich_text: list[dict[str, Any]]) -> str:
    return "".join(part.get("plain_text", "") for part in rich_text)


def _block_text(block: dict[str, Any]) -> str:
    body = block.get(block["type"], {})
    return _plain(body.get("rich_text", []))


def _table_rows(block: dict[str, Any]) -> list[list[str]]:
    return [
        [_plain(cell) for cell in row["table_row"]["cells"]]
        for row in block.get("children", [])
        if row["type"] == "table_row"
    ]


def _find_heading(blocks: list[dict[str, Any]], text: str) -> int | None:
    for i, block in enumerate(blocks):
        if block["type"] == "heading_3" and _block_text(block).strip() == text:
            return i
    return None


def _next_block(blocks: list[dict[str, Any]], index: int) -> dict[str, Any] | None:
    return blocks[index + 1] if index + 1 < len(blocks) else None


def _table_from_rows(rows: list[list[str]]) -> dict[str, Any]:
    lines = [f"| {' | '.join(rows[0])} |", "|---|---|"]
    lines += [f"| {' | '.join(row)} |" for row in rows[1:]]
    return uploader._table_block(lines)


def _whatpulse_body_blocks(result: WhatPulseResult) -> list[dict[str, Any]]:
    section = formatter.format_whatpulse_section(result)[1:]
    return uploader._markdown_to_notion_blocks("\n".join(section))


def _expected_whatpulse_rows(result: WhatPulseResult) -> list[list[str]]:
    lines = formatter.format_whatpulse_table(result["stats"])
    return [[cell.strip() for cell in line.strip("|").split("|")] for line in lines[:1] + lines[2:]]


def _describe_whatpulse_change(old_rows: list[list[str]], result: WhatPulseResult) -> str:
    old = {row[0]: row[1] for row in old_rows[1:] if len(row) >= 2}
    if result["status"] != "ok" or not result["stats"]:
        before = f"キー {old.get('キー入力', '-')}" if old else "表なし"
        return f"WhatPulse: {before} → 記録なし（PC 未使用）"
    new = {}
    for line in formatter.format_whatpulse_table(result["stats"])[2:]:
        label, value = (cell.strip() for cell in line.strip("|").split("|"))
        new[label] = value
    parts = [
        f"{label} {old.get(label, '-')}→{new[label]}"
        for label in ("キー入力", "クリック", "スクロール", "ダウンロード", "アップロード")
    ]
    if "稼働時間" in old:
        parts.append(f"稼働時間 {old['稼働時間']}→削除")
    return "WhatPulse: " + " / ".join(parts)


def plan_page(
    date: str,
    page_id: str,
    blocks: list[dict[str, Any]],
    whatpulse: WhatPulseResult,
    active_seconds: float,
) -> PagePlan:
    """
    取得済みのページのブロックから、書き換え内容を組み立てる（Notion には触らない）。

    Args:
        date: 対象日（YYYY-MM-DD）
        page_id: Digest ページの ID
        blocks: ページ直下のブロック。table には children に行を入れておく
        whatpulse: 対象日の WhatPulse の集計結果（status は ok か no_data）
        active_seconds: ActivityWatch の操作していた時間の合計（秒）

    Returns:
        PagePlan。ops が空なら書き換え不要
    """
    plan = PagePlan(date=date, page_id=page_id)
    has_stats = whatpulse["status"] == "ok" and whatpulse["stats"] is not None

    # --- WhatPulse の表 ---
    wp_index = _find_heading(blocks, WHATPULSE_HEADING)
    if wp_index is None:
        plan.notes.append("WhatPulse の節なし（触らない）")
    else:
        heading = blocks[wp_index]
        body = _next_block(blocks, wp_index)
        if body is not None and body["type"] == "table":
            old_rows = _table_rows(body)
            new_blocks = _whatpulse_body_blocks(whatpulse)
            if has_stats and old_rows == _expected_whatpulse_rows(whatpulse):
                plan.notes.append("WhatPulse: 変更なし")
            elif has_stats or old_rows:
                plan.ops.append(("insert_after", (heading["id"], new_blocks)))
                plan.ops.append(("delete", body["id"]))
                plan.notes.append(_describe_whatpulse_change(old_rows, whatpulse))
        elif body is not None and body["type"] == "paragraph" and not has_stats:
            plan.notes.append("WhatPulse: すでに表なし（触らない）")
        elif body is not None and body["type"] == "paragraph" and has_stats:
            plan.ops.append(("insert_after", (heading["id"], _whatpulse_body_blocks(whatpulse))))
            plan.ops.append(("delete", body["id"]))
            plan.notes.append(_describe_whatpulse_change([], whatpulse))
        else:
            plan.notes.append("WhatPulse: 見出しの次が表でも段落でもない（触らない）")

    # --- Highlights の1行 ---
    highlight = next(
        (
            b for b in blocks
            if b["type"] == "numbered_list_item"
            and _block_text(b).startswith(HIGHLIGHT_PREFIX)
        ),
        None,
    )
    if highlight is not None and has_stats:
        new_text = formatter.format_whatpulse_highlight(whatpulse["stats"])
        if _block_text(highlight) != new_text:
            plan.ops.append(("update_numbered", (highlight["id"], new_text)))
            plan.notes.append(f"Highlights: 「{_block_text(highlight)}」→「{new_text}」")
    elif highlight is not None:
        plan.ops.append(("delete", highlight["id"]))
        plan.notes.append(f"Highlights: 「{_block_text(highlight)}」を削除")
    elif has_stats:
        plan.notes.append("Highlights: WhatPulse の行なし（足さない）")

    # --- Time Tracking の合計行 ---
    tt_index = _find_heading(blocks, TIME_TRACKING_HEADING)
    if tt_index is not None:
        heading = blocks[tt_index]
        body = _next_block(blocks, tt_index)
        if body is not None and body["type"] == "table":
            rows = _table_rows(body)
            if any(row and row[0] == TOTAL_ROW_LABEL for row in rows):
                plan.notes.append("Time Tracking: 合計行あり（触らない）")
            elif active_seconds <= 0:
                plan.notes.append("Time Tracking: ActivityWatch の合計が 0（触らない）")
            else:
                total = formatter.format_duration(active_seconds)
                new_rows = [rows[0], [TOTAL_ROW_LABEL, total], *rows[1:]]
                plan.ops.append(("insert_after", (heading["id"], [_table_from_rows(new_rows)])))
                plan.ops.append(("delete", body["id"]))
                plan.notes.append(f"Time Tracking: 合計 {total} を追加")

    return plan


class NotionPages:
    """Daily Digest DB の読み書き（このツール用）。"""

    def __init__(self) -> None:
        self._client = Client(auth=config.NOTION_API_TOKEN, notion_version=_NOTION_VERSION)

    def _call(self, func, **kwargs) -> Any:
        time.sleep(_REQUEST_INTERVAL_SECONDS)
        return func(**kwargs)

    def list_pages(self, only_date: str | None) -> list[tuple[str, str]]:
        headers = {
            "Authorization": f"Bearer {config.NOTION_API_TOKEN}",
            "Notion-Version": _NOTION_VERSION,
            "Content-Type": "application/json",
        }
        url = f"https://api.notion.com/v1/databases/{config.MCP_LOG_DB_ID}/query"
        filters: list[dict[str, Any]] = [uploader._device_filter()]
        if only_date:
            filters.append({"property": "Date", "date": {"equals": only_date}})
        payload: dict[str, Any] = {
            "filter": {"and": filters},
            "sorts": [{"property": "Date", "direction": "ascending"}],
            "page_size": 100,
        }
        pages: list[tuple[str, str]] = []
        while True:
            resp = requests.post(url, headers=headers, json=payload, timeout=30)
            resp.raise_for_status()
            data = resp.json()
            for page in data["results"]:
                date = page["properties"]["Date"]["date"]["start"]
                pages.append((date, page["id"]))
            if not data.get("has_more"):
                return pages
            payload["start_cursor"] = data["next_cursor"]

    def children(self, block_id: str) -> list[dict[str, Any]]:
        blocks: list[dict[str, Any]] = []
        cursor: str | None = None
        while True:
            kwargs: dict[str, Any] = {"block_id": block_id, "page_size": 100}
            if cursor:
                kwargs["start_cursor"] = cursor
            data = self._call(self._client.blocks.children.list, **kwargs)
            blocks.extend(data["results"])
            if not data.get("has_more"):
                break
            cursor = data["next_cursor"]
        for block in blocks:
            if block["type"] == "table":
                block["children"] = self.children(block["id"])
        return blocks

    def apply(self, plan: PagePlan) -> None:
        for kind, arg in plan.ops:
            if kind == "insert_after":
                after_id, new_blocks = arg
                self._call(
                    self._client.blocks.children.append,
                    block_id=plan.page_id,
                    children=new_blocks,
                    after=after_id,
                )
            elif kind == "delete":
                self._call(self._client.blocks.delete, block_id=arg)
            elif kind == "update_numbered":
                block_id, text = arg
                self._call(
                    self._client.blocks.update,
                    block_id=block_id,
                    numbered_list_item={"rich_text": [uploader._text_obj(text)]},
                )
            else:
                raise ValueError(f"不明な操作: {kind}")


def _active_seconds(date: str) -> float:
    summary = activitywatch_collector.collect(date)
    return sum(entry["duration_seconds"] for entry in summary["app_times"])


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[1])
    parser.add_argument("--apply", action="store_true", help="バックアップを取ってから書き換える")
    parser.add_argument("--date", help="この日（YYYY-MM-DD）だけを対象にする")
    args = parser.parse_args()

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    logger.setLevel(logging.INFO)

    if not config.NOTION_API_TOKEN or not config.MCP_LOG_DB_ID:
        logger.error("NOTION_API_TOKEN または MCP_LOG_DB_ID が設定されていません。")
        return 1

    notion = NotionPages()
    pages = notion.list_pages(args.date)
    run_dir = _BACKUP_ROOT / f"whatpulse-{datetime.now().strftime('%Y%m%d-%H%M%S')}"
    run_dir.mkdir(parents=True, exist_ok=True)
    report_lines: list[str] = [f"端末: {config.DEVICE_NAME} / 対象ページ: {len(pages)}件 / apply={args.apply}"]
    changed = 0

    for date, page_id in pages:
        whatpulse = whatpulse_collector.collect(date)
        if whatpulse["status"] == "error":
            logger.error(f"{date}: WhatPulse を読めないため中止します（{whatpulse['error']}）")
            return 1
        blocks = notion.children(page_id)
        plan = plan_page(date, page_id, blocks, whatpulse, _active_seconds(date))

        report_lines.append(f"{date}  {'変更あり' if plan.ops else '変更なし'}")
        report_lines += [f"    {note}" for note in plan.notes]
        if not plan.ops:
            continue
        changed += 1

        if args.apply:
            backup = run_dir / f"{date}.json"
            backup.write_text(
                json.dumps({"page_id": page_id, "date": date, "blocks": blocks}, ensure_ascii=False, indent=1),
                encoding="utf-8",
            )
            notion.apply(plan)
            report_lines[-1 - len(plan.notes)] += "（書き換え済み）"

    report_lines.append(f"変更あり: {changed}件 / 全体: {len(pages)}件")
    report = "\n".join(report_lines)
    (run_dir / ("apply.txt" if args.apply else "dry-run.txt")).write_text(report, encoding="utf-8")
    print(report)
    print(f"\n記録: {run_dir}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
