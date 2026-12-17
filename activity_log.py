"""
PC での研究・開発・ゲームを、いつからいつまでかの行にして活動ログDB に書く。

ウィンドウ名は種類の判定にだけ使い、Notion には送らない。
"""

import logging
import time
from collections.abc import Collection
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from typing import Any

import requests

import activity_rules
import claude_sessions
import config
from collectors import activitywatch_collector

logger = logging.getLogger(__name__)

_JST = timezone(timedelta(hours=9))
_SLOT = timedelta(minutes=15)
_MIN_MINUTES_PER_SLOT = 5
# 間がこの時間以内なら、同じ種類の続きとみなす
_MAX_GAP = timedelta(minutes=30)

_API = "https://api.notion.com/v1"
_NOTION_VERSION = "2022-06-28"
_TIMEOUT_SECONDS = 30
_MAX_ATTEMPTS = 3
_RETRY_DELAY_SECONDS = 2


@dataclass(frozen=True)
class ActivityBlock:
    """同じ種類の作業が続いた時間。minutes は実際に操作していた分数。"""

    kind: str
    start: datetime
    end: datetime
    minutes: int


def build_blocks(
    events: list[dict],
    target_date: date,
    research_titles: Collection[str],
    words: activity_rules.ActivityWords,
) -> list[ActivityBlock]:
    """
    ウィンドウイベントを、種類ごとのまとまりにする。

    15分ごとに一番長い種類を選び、同じ種類が30分以内の間で続けば1つにつなげる。
    日をまたぐ作業は 0 時で分ける（日ごとに書き直すため）。

    Args:
        events: ActivityWatch のウィンドウイベント
        target_date: 対象日（JST）。はみ出した分は数えない
        research_titles: 研究の会話と分かっている Claude Code の会話名
        words: 判定に使う語

    Returns:
        開始時刻の順に並んだまとまり
    """
    day_start = datetime(target_date.year, target_date.month, target_date.day, tzinfo=_JST)
    day_end = day_start + timedelta(days=1)

    seconds: dict[datetime, dict[str, float]] = {}
    for event in events:
        data = event.get("data", {})
        kind = activity_rules.classify(
            data.get("app", ""), data.get("title", ""), research_titles, words
        )
        timestamp = event.get("timestamp")
        if kind is None or not timestamp:
            continue
        raw_start = datetime.fromisoformat(timestamp).astimezone(_JST)
        start = max(raw_start, day_start)
        end = min(raw_start + timedelta(seconds=event.get("duration", 0)), day_end)
        while start < end:
            slot = day_start + _SLOT * ((start - day_start) // _SLOT)
            piece_end = min(slot + _SLOT, end)
            kinds = seconds.setdefault(slot, {})
            kinds[kind] = kinds.get(kind, 0) + (piece_end - start).total_seconds()
            start = piece_end

    merged: list[tuple[str, datetime, datetime, float]] = []
    for slot, kinds in sorted(seconds.items()):
        if sum(kinds.values()) < _MIN_MINUTES_PER_SLOT * 60:
            continue
        kind = max(kinds, key=kinds.get)
        if merged and merged[-1][0] == kind and slot - merged[-1][2] <= _MAX_GAP:
            _, start, _, total = merged.pop()
            merged.append((kind, start, slot + _SLOT, total + kinds[kind]))
        else:
            merged.append((kind, slot, slot + _SLOT, kinds[kind]))
    return [
        ActivityBlock(kind, start, end, round(total / 60)) for kind, start, end, total in merged
    ]


def collect_blocks(target_date: date) -> list[ActivityBlock] | None:
    """
    対象日のまとまりを ActivityWatch から作る。

    Returns:
        まとまりの一覧。ウィンドウの記録が無い端末ではNone

    Raises:
        requests.RequestException: ActivityWatch に接続できないとき
        ValueError: activity_words.json の形が違うとき
    """
    events = activitywatch_collector.fetch_day_events(target_date)
    if events is None:
        return None
    day_start = datetime(target_date.year, target_date.month, target_date.day, tzinfo=_JST)
    words = activity_rules.load_words()
    research_titles = claude_sessions.find_research_titles(day_start, words.research_paths)
    return build_blocks(events, target_date, research_titles, words)


def build_properties(key: str, block: ActivityBlock) -> dict[str, Any]:
    """活動ログDB の1行分のプロパティを組み立てる。"""
    title = f"{block.kind} {block.start.month}/{block.start.day} {block.start:%H:%M}"
    return {
        "名前": {"title": [{"text": {"content": title}}]},
        "種類": {"select": {"name": block.kind}},
        "時間": {"date": {"start": block.start.isoformat(), "end": block.end.isoformat()}},
        "実時間分": {"number": block.minutes},
        "記録元": {"select": {"name": config.DEVICE_NAME}},
        "キー": {"rich_text": [{"text": {"content": key}}]},
    }


def _request(method: str, path: str, body: dict[str, Any]) -> dict[str, Any]:
    headers = {
        "Authorization": f"Bearer {config.NOTION_API_TOKEN}",
        "Notion-Version": _NOTION_VERSION,
        "Content-Type": "application/json",
    }
    for attempt in range(1, _MAX_ATTEMPTS + 1):
        resp = requests.request(
            method, _API + path, headers=headers, json=body, timeout=_TIMEOUT_SECONDS
        )
        if resp.status_code != 429 or attempt == _MAX_ATTEMPTS:
            break
        time.sleep(_RETRY_DELAY_SECONDS * attempt)
    if not resp.ok:
        # 列名の違いや未接続など、原因は本文にしか書かれていないので例外に含める
        raise requests.HTTPError(
            f"{resp.status_code} {method} {path}: {resp.text[:500]}", response=resp
        )
    return resp.json()


def replace_day(target_date: date, blocks: list[ActivityBlock]) -> None:
    """
    この端末の対象日の行を、渡した一覧と同じにする。

    足りない行は作り、ある行は上書きし、余った行はゴミ箱へ入れる。
    ほかの端末の行や、睡眠・バイトの行には触らない。

    Raises:
        requests.RequestException: Notion API への書き込みに失敗したとき
    """
    prefix = f"pc:{config.DEVICE_NAME}:{target_date.isoformat()}:"
    wanted = {
        f"{prefix}{number}": build_properties(f"{prefix}{number}", block)
        for number, block in enumerate(blocks, start=1)
    }
    found = _request(
        "POST",
        f"/databases/{config.ACTIVITY_DB_ID}/query",
        {"filter": {"property": "キー", "rich_text": {"starts_with": prefix}}, "page_size": 100},
    )
    for page in found.get("results", []):
        key = "".join(part["plain_text"] for part in page["properties"]["キー"]["rich_text"])
        properties = wanted.pop(key, None)
        body = {"archived": True} if properties is None else {"properties": properties}
        _request("PATCH", f"/pages/{page['id']}", body)
    for properties in wanted.values():
        _request(
            "POST",
            "/pages",
            {"parent": {"database_id": config.ACTIVITY_DB_ID}, "properties": properties},
        )


def update(target_date: date, dry_run: bool = False) -> bool:
    """
    対象日の研究・開発・ゲームを活動ログDB に書く。

    ActivityWatch から読めなかったときは、前に書いた行を消さずに残す。

    Args:
        target_date: 対象日（JST）
        dry_run: Trueの場合、Notion には書かずログに出すだけにする

    Returns:
        成功した場合True。失敗してもほかの処理を止めないよう、例外は投げない
    """
    try:
        blocks = collect_blocks(target_date)
        if blocks is None:
            return False
        if dry_run:
            for block in blocks:
                logger.info(
                    f"活動: {block.kind} {block.start:%m/%d %H:%M}〜{block.end:%H:%M}"
                    f"（操作 {block.minutes}分）"
                )
        else:
            replace_day(target_date, blocks)
        logger.info(f"活動ログ: {target_date} は {len(blocks)}件")
        return True
    except (requests.RequestException, ValueError) as e:
        logger.error(f"活動ログを書けませんでした（{target_date}）: {e}")
        return False
