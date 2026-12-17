"""
過去の研究・開発・ゲームを、この端末の ActivityWatch の記録から活動ログDB に入れる。

判定の決まり（activity_rules.py）を変えたときに、過去の分を書き直すのにも使う。

使い方（リポジトリ直下で）:
    python -m tools.backfill_activity --from 2026-10-03            # dry-run。書く行を出すだけ
    python -m tools.backfill_activity --from 2026-10-03 --apply    # 活動ログDB に書く
    python -m tools.backfill_activity --from 2026-12-16 --to 2026-12-16 --apply   # 1日だけ
"""

import argparse
import logging
import sys
from datetime import date, datetime, timedelta, timezone

import activity_log

_JST = timezone(timedelta(hours=9))


def build_dates(first: date, last: date) -> list[date]:
    """first から last まで（両端を含む）の日付を返す。"""
    return [first + timedelta(days=n) for n in range((last - first).days + 1)]


def main() -> int:
    yesterday = datetime.now(_JST).date() - timedelta(days=1)
    parser = argparse.ArgumentParser(description="過去の研究・開発・ゲームを活動ログDB に入れる")
    parser.add_argument("--from", dest="first", type=date.fromisoformat, required=True)
    parser.add_argument("--to", dest="last", type=date.fromisoformat, default=yesterday)
    parser.add_argument("--apply", action="store_true", help="実際に活動ログDB へ書く")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(message)s")
    failed = [
        day
        for day in build_dates(args.first, args.last)
        if not activity_log.update(day, dry_run=not args.apply)
    ]
    if failed:
        logging.error("書けなかった日: %s", ", ".join(day.isoformat() for day in failed))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
