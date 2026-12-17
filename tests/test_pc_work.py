"""研究・開発・ゲームの判定と、PC作業DB への書き込みのテスト"""

import json
from datetime import date, datetime, timedelta, timezone
from unittest.mock import patch

import pytest
import requests

import pc_work_log
import activity_rules
import claude_sessions
from activity_rules import DEVELOPMENT, GAME, RESEARCH, ActivityWords

JST = timezone(timedelta(hours=9))
DAY = date(2026, 12, 16)
WORDS = ActivityWords(
    research=("研究", "Overleaf", "my-lab"),
    development=("GitHub",),
    research_paths=("thesis-repo",),
)


def _event(hhmm: str, minutes: float, app: str, title: str = "", day: int = 16) -> dict:
    hour, minute = map(int, hhmm.split(":"))
    return {
        "timestamp": datetime(2026, 12, day, hour, minute, tzinfo=JST).isoformat(),
        "duration": minutes * 60,
        "data": {"app": app, "title": title},
    }


def _build(*events: dict) -> list[tuple[str, str, str, int]]:
    blocks = pc_work_log.build_blocks(list(events), DAY, set(), WORDS)
    return [(b.kind, f"{b.start:%H:%M}", f"{b.end:%H:%M}", b.minutes) for b in blocks]


class TestClassify:
    @pytest.mark.parametrize(
        ("app", "title", "expected"),
        [
            ("javaw.exe", "Minecraft", GAME),
            ("MonsterHunterWilds.exe", "", GAME),
            ("VALORANT-Win64-Shipping.exe", "VALORANT", GAME),
            ("SummerPocketsRB.exe", "", GAME),
            ("SiglusEngine_Steam.exe", "", GAME),
            ("StarRail.exe", "", GAME),
            ("noita.exe", "", GAME),
            ("GenshinImpact.exe", "", GAME),
            ("FortniteClient-Win64-Shipping.exe", "", GAME),
            ("Ghostty", "✳ 先後関係", RESEARCH),
            ("Ghostty", "◐ サーバーの整理", DEVELOPMENT),
            ("WindowsTerminal.exe", "サーバーの整理", DEVELOPMENT),
            ("Microsoft PowerPoint", "2026_1216", RESEARCH),
            ("POWERPNT.EXE", "2026_1216", RESEARCH),
            ("Google Chrome", "deim - Online LaTeX Editor Overleaf", RESEARCH),
            ("Slack", "MY-LAB - Slack", RESEARCH),
            ("chrome.exe", "Pulls · GitHub", DEVELOPMENT),
            ("Code.exe", "main.py", DEVELOPMENT),
            ("rider64.exe", "Player.cs", DEVELOPMENT),
            ("Antigravity.exe", "main.py", DEVELOPMENT),
            ("Antigravity IDE.exe", "main.py", DEVELOPMENT),
            ("WindowsTerminal.exe", "terminal の設定を直す", DEVELOPMENT),
            ("WindowsTerminal.exe", "PowerShell のエラー調査", DEVELOPMENT),
            ("Google Chrome", "研究者の1日 - YouTube", None),
            ("Code", "Data_12.ipynb", None),
            ("Ghostty", "~", None),
            ("Ghostty", "✳ Claude Code", None),
            ("WindowsTerminal.exe", "Windows PowerShell", None),
            ("WindowsTerminal.exe", "powershell", None),
            ("WindowsTerminal.exe", "Terminal", None),
            ("WindowsTerminal.exe", "Windows Terminal", None),
            ("Ghostty", "2026-12-05.md + (~/notes/daily) - Nvim", None),
            ("Google Chrome", "天気", None),
            ("loginwindow", "", None),
        ],
    )
    def test_kind(self, app, title, expected):
        assert activity_rules.classify(app, title, {"先後関係"}, WORDS) == expected


class TestLoadWords:
    def test_local_words_are_added_to_common_words(self, tmp_path):
        path = tmp_path / "words.json"
        path.write_text(json.dumps({"research": ["my-lab"]}), encoding="utf-8")

        words = activity_rules.load_words(path)

        assert "研究" in words.research and "my-lab" in words.research
        assert words.research_paths == ()

    def test_missing_file_falls_back_to_common_words(self, tmp_path):
        assert activity_rules.load_words(tmp_path / "none.json") == ActivityWords()

    @pytest.mark.parametrize("content", ["[]", '{"research": "x"}', '{"research": [""]}', "{"])
    def test_wrong_shape_is_rejected(self, tmp_path, content):
        path = tmp_path / "words.json"
        path.write_text(content, encoding="utf-8")

        with pytest.raises(ValueError):
            activity_rules.load_words(path)


class TestResearchSessions:
    @staticmethod
    def _write(directory, name, title, tool_inputs, skill=None):
        uses = [{"type": "tool_use", "name": "Bash", "input": i} for i in tool_inputs]
        if skill:
            uses.append({"type": "tool_use", "name": "Skill", "input": {"skill": skill}})
        lines = [
            {"type": "ai-title", "aiTitle": title},
            {"type": "assistant", "message": {"content": uses}},
        ]
        directory.mkdir(exist_ok=True)
        text = "\n".join(json.dumps(line, ensure_ascii=False) for line in lines)
        (directory / f"{name}.jsonl").write_text(text + '\n{"type": "assi', encoding="utf-8")

    def test_titles_are_found_by_skill_or_by_touched_folders(self, tmp_path):
        project = tmp_path / "project"
        other = {"command": "ls ~/app"}
        research = {"command": "ls ~/thesis-repo"}
        self._write(project, "a", "skill を使った", [other], skill="research")
        self._write(project, "b", "1割触った", [research] + [other] * 9)
        self._write(project, "c", "少しだけ触った", [research] + [other] * 19)
        self._write(project, "d", "操作なし", [])

        since = datetime.now(JST) - timedelta(days=1)
        titles = claude_sessions.find_research_titles(since, ("thesis-repo",), tmp_path)

        assert titles == {"skill を使った", "1割触った"}

    def test_sessions_finished_before_the_day_are_not_read(self, tmp_path):
        self._write(tmp_path / "project", "a", "研究", [], skill="research")

        since = datetime.now(JST) + timedelta(days=1)

        assert claude_sessions.find_research_titles(since, (), tmp_path) == set()


class TestBuildBlocks:
    def test_longest_kind_wins_each_slot(self):
        assert _build(
            _event("10:00", 9, "Ghostty", "作業"), _event("10:09", 6, "javaw.exe")
        ) == [(DEVELOPMENT, "10:00", "10:15", 9)]

    def test_gap_up_to_30_minutes_is_joined(self):
        assert _build(
            _event("10:00", 15, "Ghostty", "作業"), _event("10:45", 15, "Ghostty", "作業")
        ) == [(DEVELOPMENT, "10:00", "11:00", 30)]

    def test_longer_gap_is_split(self):
        assert len(_build(
            _event("10:00", 15, "Ghostty", "作業"), _event("11:00", 15, "Ghostty", "作業")
        )) == 2

    def test_short_use_is_not_counted(self):
        assert _build(_event("10:00", 4, "Ghostty", "作業")) == []

    def test_work_outside_the_day_is_cut_at_midnight(self):
        assert _build(_event("23:30", 60, "javaw.exe", day=15)) == [(GAME, "00:00", "00:30", 30)]
        assert _build(_event("23:30", 60, "javaw.exe")) == [(GAME, "23:30", "00:00", 30)]


class _Resp:
    def __init__(self, body, status=200):
        self._body, self.status_code, self.ok, self.text = body, status, status < 400, str(body)

    def json(self):
        return self._body


def _block(hour: int) -> pc_work_log.WorkBlock:
    start = datetime(2026, 12, 16, hour, tzinfo=JST)
    return pc_work_log.WorkBlock(DEVELOPMENT, start, start + timedelta(hours=1), 50)


class TestReplaceDay:
    def test_rows_are_updated_created_and_archived_to_match(self, monkeypatch):
        monkeypatch.setattr(pc_work_log.config, "DEVICE_NAME", "Mac")
        calls = []
        found = [
            {"id": f"page-{n}", "properties": {"キー": {"rich_text": [
                {"plain_text": f"pc:Mac:2026-12-16:{n}"}]}}}
            for n in (1, 3)
        ]

        def fake_request(method, url, headers, json, timeout):
            calls.append((method, url.rsplit("/v1", 1)[1], json))
            return _Resp({"results": found} if url.endswith("/query") else {})

        monkeypatch.setattr(pc_work_log.requests, "request", fake_request)
        pc_work_log.replace_day(DAY, [_block(10), _block(12)])

        query, update, archive, create = calls
        assert query[2]["filter"]["rich_text"] == {"starts_with": "pc:Mac:2026-12-16:"}
        assert update[1] == "/pages/page-1" and "properties" in update[2]
        assert archive[1:] == ("/pages/page-3", {"archived": True})
        properties = create[2]["properties"]
        assert properties["キー"]["rich_text"][0]["text"]["content"] == "pc:Mac:2026-12-16:2"
        assert properties["時間"]["date"] == {
            "start": "2026-12-16T12:00:00+09:00", "end": "2026-12-16T13:00:00+09:00",
        }

    def test_window_titles_are_not_sent(self):
        blocks = pc_work_log.build_blocks(
            [_event("10:00", 15, "Ghostty", "秘密の会話名")], DAY, set(), WORDS
        )

        sent = json.dumps(pc_work_log.build_properties("k", blocks[0]), ensure_ascii=False)

        assert "秘密の会話名" not in sent


class TestUpdate:
    @patch("pc_work_log.replace_day")
    def test_rows_are_kept_when_activitywatch_is_unreachable(self, replace_day):
        with patch(
            "pc_work_log.activitywatch_collector.fetch_day_events",
            side_effect=requests.ConnectionError(),
        ):
            assert pc_work_log.update(DAY) is False
        replace_day.assert_not_called()

    @patch("pc_work_log.replace_day")
    @patch("pc_work_log.collect_blocks", return_value=[])
    def test_dry_run_does_not_write(self, _collect, replace_day):
        assert pc_work_log.update(DAY, dry_run=True) is True
        replace_day.assert_not_called()


def test_pc_work_dates_include_the_days_before():
    from main import build_pc_work_dates

    assert build_pc_work_dates(["2026-12-16"]) == [
        date(2026, 12, 14), date(2026, 12, 15), date(2026, 12, 16),
    ]
