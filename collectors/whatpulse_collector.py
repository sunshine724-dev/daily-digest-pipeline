"""
WhatPulse収集モジュール
WhatPulseクライアントがローカルに持つ SQLite DB（whatpulse.db）を、対象日の分だけ集計する。

Client API の /v1/unpulsed は「最後のパルス以降の累計」で日付を指定できず、
補完で複数日をまとめて作るとどの日にも同じ値が入るため、DB の日別・時間別の記録を読む（DLY-45）。
DB の day / hour 列は端末のローカル時刻（JST）で記録されている。
"""

import logging
import sqlite3
from contextlib import closing
from pathlib import Path
from typing import Literal, TypedDict

import config

logger = logging.getLogger(__name__)

_BYTES_PER_MB = 1024 * 1024
_SQLITE_BUSY_TIMEOUT_SECONDS = 10


class WhatPulseStats(TypedDict):
    """WhatPulse統計データ（対象日 0:00〜24:00 の合計）"""
    keys: int                # キーボード打鍵数
    clicks: int              # マウスクリック数
    scrolls: int             # スクロール数
    download_mb: float       # ダウンロード量（MB）
    upload_mb: float         # アップロード量（MB）


class WhatPulseResult(TypedDict):
    """
    WhatPulse の収集結果。

    status:
        ok      … stats に対象日の値が入っている
        no_data … DB は読めたが対象日のキー入力・クリックが無い（PC を使っていない日）
        error   … DB を読めなかった。error に理由が入る
    """
    status: Literal["ok", "no_data", "error"]
    stats: WhatPulseStats | None
    error: str


def collect(target_date_str: str) -> WhatPulseResult:
    """
    WhatPulse のローカル DB から対象日の統計を集計する。

    Args:
        target_date_str: YYYY-MM-DD 形式の対象日（JST）

    Returns:
        WhatPulseResult。DB が見つからない・読めないときも例外にせず status="error" で返す
    """
    db_path = config.WHATPULSE_DB_PATH
    if db_path is None:
        return _error("WHATPULSE_DB_PATH が設定されていません")
    if not db_path.exists():
        return _error(f"DB が見つかりません: {db_path}")

    try:
        with closing(_connect_read_only(db_path)) as conn:
            stats = _aggregate(conn, target_date_str)
    except sqlite3.Error as e:
        return _error(f"DB を読めませんでした: {e}")

    if stats is None:
        logger.info(f"WhatPulse: {target_date_str} の記録はありません。")
        return WhatPulseResult(status="no_data", stats=None, error="")

    logger.info(
        f"WhatPulse: keys={stats['keys']}, clicks={stats['clicks']}, "
        f"scrolls={stats['scrolls']}, DL={stats['download_mb']:.1f}MB, "
        f"UL={stats['upload_mb']:.1f}MB"
    )
    return WhatPulseResult(status="ok", stats=stats, error="")


def _error(message: str) -> WhatPulseResult:
    logger.error(f"WhatPulse: {message}")
    return WhatPulseResult(status="error", stats=None, error=message)


def _connect_read_only(db_path: Path) -> sqlite3.Connection:
    return sqlite3.connect(
        f"{db_path.as_uri()}?mode=ro",
        uri=True,
        timeout=_SQLITE_BUSY_TIMEOUT_SECONDS,
    )


def _sum_for_day(conn: sqlite3.Connection, sql: str, day: str) -> tuple[int, ...]:
    row = conn.execute(sql, (day,)).fetchone()
    return tuple(value or 0 for value in row)


def _aggregate(conn: sqlite3.Connection, day: str) -> WhatPulseStats | None:
    keys, key_rows = _sum_for_day(
        conn, "SELECT SUM(count), COUNT(*) FROM keypresses WHERE day = ?", day
    )
    clicks, click_rows = _sum_for_day(
        conn, "SELECT SUM(count), COUNT(*) FROM mouseclicks WHERE day = ?", day
    )
    (scrolls,) = _sum_for_day(
        conn, "SELECT SUM(count) FROM mousescrolls WHERE day = ?", day
    )
    download, upload = _sum_for_day(
        conn,
        "SELECT SUM(download), SUM(upload) FROM network_interface_bandwidth WHERE day = ?",
        day,
    )

    # uptime_hour はスリープ中に自動で起きた時間も数えるので、使ったかどうかは入力の有無で決める
    if key_rows == 0 and click_rows == 0:
        return None

    return WhatPulseStats(
        keys=keys,
        clicks=clicks,
        scrolls=scrolls,
        download_mb=round(download / _BYTES_PER_MB, 2),
        upload_mb=round(upload / _BYTES_PER_MB, 2),
    )
