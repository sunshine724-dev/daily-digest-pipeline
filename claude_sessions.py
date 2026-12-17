"""
この端末に残っている Claude Code の会話の記録から、研究の会話の名前を集める。

会話名だけでは研究と分からないものがあるため、
会話の中で何をしたかで判定する。会話の中身はこの端末の外へ出さない。
"""

import json
import logging
from collections.abc import Collection, Iterable
from datetime import datetime
from pathlib import Path

import activity_rules

logger = logging.getLogger(__name__)

SESSIONS_DIR = Path.home() / ".claude" / "projects"

_RESEARCH_SKILL = "research"
# 研究でない会話は 1% 以下、研究の会話は 12% 以上だった（2026-12-17 に Mac の実データで確認）
_RESEARCH_RATIO = 0.1


def is_research_session(tool_uses: list[dict], research_paths: Collection[str]) -> bool:
    """
    会話の中の操作（tool_use）から、研究の会話かを判定する。

    research skill を使ったか、操作の1割以上が研究のフォルダに触れていれば研究とする。
    """
    if any(
        use.get("name") == "Skill" and use.get("input", {}).get("skill") == _RESEARCH_SKILL
        for use in tool_uses
    ):
        return True
    if not tool_uses:
        return False
    touched = sum(
        activity_rules.contains_any(
            json.dumps(use.get("input", {}), ensure_ascii=False), research_paths
        )
        for use in tool_uses
    )
    return touched / len(tool_uses) >= _RESEARCH_RATIO


def _read_session(lines: Iterable[str]) -> tuple[set[str], list[dict]]:
    """会話の記録1つから、付いたことのある会話名と、操作の一覧を取り出す。"""
    titles: set[str] = set()
    tool_uses: list[dict] = []
    for line in lines:
        try:
            record = json.loads(line)
        except json.JSONDecodeError:
            # 実行中の会話は、最後の行が書きかけのことがある
            continue
        if not isinstance(record, dict):
            continue
        title = record.get("aiTitle") or record.get("customTitle")
        if title:
            titles.add(title)
        message = record.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if record.get("type") == "assistant" and isinstance(content, list):
            tool_uses += [
                block
                for block in content
                if isinstance(block, dict) and block.get("type") == "tool_use"
            ]
    return titles, tool_uses


def find_research_titles(
    since: datetime, research_paths: Collection[str], sessions_dir: Path = SESSIONS_DIR
) -> set[str]:
    """
    指定時刻より後に動いた会話のうち、研究の会話の名前を返す。

    Args:
        since: この時刻より前に終わった会話は読まない
        research_paths: 研究のフォルダとみなす語
        sessions_dir: 会話の記録の置き場

    Returns:
        研究の会話の名前。記録が無ければ空
    """
    tool_uses_by_title: dict[str, list[dict]] = {}
    for path in sessions_dir.glob("*/*.jsonl"):
        try:
            if path.stat().st_mtime < since.timestamp():
                continue
            with path.open(encoding="utf-8", errors="ignore") as f:
                titles, tool_uses = _read_session(f)
        except OSError as e:
            logger.warning(f"会話の記録を読めませんでした: {path.name}: {e}")
            continue
        # 会話を引き継ぐと、同じ名前の記録が複数のファイルに分かれる
        for title in titles:
            tool_uses_by_title.setdefault(title, []).extend(tool_uses)
    return {
        title
        for title, uses in tool_uses_by_title.items()
        if is_research_session(uses, research_paths)
    }
