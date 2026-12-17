"""
ウィンドウの記録を「研究・開発・ゲーム」に分ける決まり。

上から順に当てはめ、最初に合ったもので決める。
    1. ゲーム … ゲームとそのランチャー
    2. 数えない … YouTube、授業の .ipynb、何も動いていないターミナル、日記の編集
    3. 研究 … 研究の会話をしている Claude Code、PowerPoint、ウィンドウ名に研究の語があるもの
    4. 開発 … 残りのターミナルと開発ツール、ブラウザは開発の語があるとき
    5. 数えない … それ以外

研究室やリポジトリの名前のような個人の語は、公開リポジトリに載せないため、
commit しない activity_words.json に置く（形は activity_words.example.json）。
"""

import json
import logging
import re
from collections.abc import Collection
from dataclasses import dataclass
from pathlib import Path

logger = logging.getLogger(__name__)

WORDS_PATH = Path(__file__).parent / "activity_words.json"

RESEARCH = "研究"
DEVELOPMENT = "開発"
GAME = "ゲーム"

# Win は「.exe」付き、Mac は表示名で届く。小文字にして .exe を外した名前で比べる
_GAME_APPS = re.compile(
    r"minecraft|^javaw$|rocketleague|monsterhunter|^steam|epicgameslauncher|modrinth"
    r"|valorant|summerpockets|^siglusengine|^starrail$|^noita$|^genshinimpact$|fortnite"
)
_TERMINAL_APPS = frozenset({"ghostty", "windowsterminal", "wezterm", "wezterm-gui"})
_DEVELOPMENT_APPS = frozenset(
    {"code", "xcode", "unity", "rider64", "antigravity", "antigravity ide"}
)
_BROWSER_APPS = frozenset({"google chrome", "chrome", "safari"})
# 開いているのが研究のスライドだけなので、名前を見ずに研究とする（2026-12-17 決定）
_RESEARCH_APPS = frozenset({"microsoft powerpoint", "powerpnt"})

_RESEARCH_WORDS = (
    "研究", "卒論", "卒業論文", "中間報告", "中間発表", "進捗報告",
    "Overleaf", "arXiv", "Google Scholar", "ORCID",
)
_DEVELOPMENT_WORDS = (
    "GitHub", "Pull Request", "Notion開発者", "localhost", "127.0.0.1", "Cloudflare",
    "docker", "systemd", "Forgejo", "Stack Overflow", "Qiita", "Zenn",
)
_NOT_COUNTED_WORDS = re.compile(r"YouTube|\.ipynb")
_IDLE_TERMINAL = re.compile(
    r"^(~|claude|claude code|finder|(windows )?powershell|(windows )?terminal|)$"
    r"|^/Volumes|notes/daily",
    re.IGNORECASE,
)

# Claude Code は会話名の前に、状態を表す記号（✳ や、回っている間の ◐ ⠂ など）を付ける
_STATUS_MARK = re.compile(r"^[✳◐-◓⠀-⣿·*\s]+")


@dataclass(frozen=True)
class ActivityWords:
    """
    種類の判定に使う語。大文字と小文字は区別しない。

    Attributes:
        research: ウィンドウ名にあれば研究とする語
        development: ブラウザのウィンドウ名にあれば開発とする語
        research_paths: Claude Code の操作に出てきたら研究のフォルダとみなす語
    """

    research: tuple[str, ...] = _RESEARCH_WORDS
    development: tuple[str, ...] = _DEVELOPMENT_WORDS
    research_paths: tuple[str, ...] = ()


def contains_any(text: str, words: Collection[str]) -> bool:
    """語のどれかが、大文字と小文字を区別せずに含まれているかを返す。"""
    lowered = text.lower()
    return any(word.lower() in lowered for word in words)


def load_words(path: Path = WORDS_PATH) -> ActivityWords:
    """
    共通の語に、手元の activity_words.json の語を足して返す。

    Raises:
        ValueError: ファイルの形が違うとき
    """
    if not path.exists():
        logger.warning(f"{path.name} が無いため、研究と開発を共通の語だけで分けます。")
        return ActivityWords()
    data = json.loads(path.read_text(encoding="utf-8"))
    extra: dict[str, tuple[str, ...]] = {}
    for name in ("research", "development", "research_paths"):
        words = data.get(name, []) if isinstance(data, dict) else None
        if not isinstance(words, list) or not all(isinstance(w, str) and w for w in words):
            raise ValueError(f"{path.name} の {name} は、空でない文字列の配列にしてください")
        extra[name] = tuple(words)
    return ActivityWords(
        research=_RESEARCH_WORDS + extra["research"],
        development=_DEVELOPMENT_WORDS + extra["development"],
        research_paths=extra["research_paths"],
    )


def normalize_title(title: str) -> str:
    """ウィンドウ名の先頭に付く、Claude Code の状態の記号を外す。"""
    return _STATUS_MARK.sub("", title).strip()


def classify(
    app: str, title: str, research_titles: Collection[str], words: ActivityWords
) -> str | None:
    """
    ウィンドウ1つの種類を決める。

    Args:
        app: アプリ名（例: 'Ghostty'、'Code.exe'）
        title: ウィンドウ名
        research_titles: 研究の会話と分かっている Claude Code の会話名
        words: 判定に使う語

    Returns:
        RESEARCH・DEVELOPMENT・GAME のどれか。数えないものはNone
    """
    app = app.lower().removesuffix(".exe")
    title = normalize_title(title)

    if _GAME_APPS.search(app):
        return GAME
    if _NOT_COUNTED_WORDS.search(title):
        return None
    if app in _TERMINAL_APPS and _IDLE_TERMINAL.search(title):
        return None
    if (
        app in _RESEARCH_APPS
        or title in research_titles
        or contains_any(title, words.research)
    ):
        return RESEARCH
    if app in _TERMINAL_APPS or app in _DEVELOPMENT_APPS:
        return DEVELOPMENT
    if app in _BROWSER_APPS and contains_any(title, words.development):
        return DEVELOPMENT
    return None
