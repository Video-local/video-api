"""analyzer.json 저장(header 포함)과 2번 응답의 경기 정보. api 는 op.gg 를 부르지 않는다."""

import tempfile
from pathlib import Path
from unittest import mock

from django.core.management import CommandError, call_command
from django.test import TestCase

from domain.common import bundle, outputs
from domain.common.models import Video
from domain.esport.models import LolGame
from tests import bundles

# analyzer.json header.context (analyzer header 단계 결과, pipeline/header.py)
HEADER = {
    "match": {"opgg_id": 32706, "name": "Semifinal 1: BLG vs T1", "league": "Worlds", "stage": "Playoffs",
              "year": 2026, "format": "BO5", "set": 2, "patch": "16.22.1", "begin_at": "2026-11-08T22:07:29.000Z",
              "score": {"BLG": 3, "T1": 1}, "source_url": "https://esports.op.gg/matches/32706",
              "video_url": "https://youtu.be/a"},
    "teams": {"blue": {"name": "T1", "full": "T1", "opgg_id": 385},
              "red": {"name": "BLG", "full": "Bilibili Gaming", "opgg_id": 632}},
    "players": [
        {"side": "blue", "team": "T1", "role": "support", "name": "Keria",
         "champion": {"name": "Poppy", "ko": "뽀삐", "skills": {"Q": "망치 강타"}}},
        {"side": "red", "team": "BLG", "role": "jungle", "name": "XUN",
         "champion": {"name": "Qiyana", "ko": "키아나", "skills": {}}},
    ],
    "bans": {"blue": [], "red": []}, "result": {"winner": "blue", "length_sec": 1935},
    "series": {"score_before": {"BLG": 1, "T1": 0}, "previous": [], "fearless": True, "fearless_unavailable": []},
    "source": {"opgg": "https://esports.op.gg/matches/32706", "ddragon_version": "16.22.1"}, "error": None,
}


class SaveVideoTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.out = Path(self.tmp.name) / "game_1080"
        self.write(bundles.lol())

    def write(self, data):
        bundles.write(self.out, data)

    def test_header_saved_as_is(self):
        self.write(bundles.lol(context=HEADER, duration=60.0, elapsed={"header": 1.5}))
        v = outputs.save_video(self.out, "game_1080", "t", "ko")
        self.assertEqual((v.lol.header, v.duration, v.run_log), (HEADER, 60.0, [{"stage": "header", "status": "done", "elapsed_sec": 1.5, "error": None}]))
        self.assertEqual(v.results["header"]["genre"], "lol")  # analyzer.json 통째로

        self.write(bundles.lol(context={}))  # op.gg 에서 못 받으면 analyzer.json 의 context 가 비어 있다
        v = outputs.save_video(self.out, "game_1080", "t", "ko")
        self.assertEqual(v.lol.header, HEADER)  # 이전 헤더를 둔다

    def test_storage_down_is_command_error(self):
        """MinIO 에 못 닿으면 traceback 대신 CommandError 한 줄 (코드 리뷰 12-04)."""
        with mock.patch("domain.esport.management.commands.import_outputs.stored", side_effect=ConnectionError("연결 안 됨")):
            with self.assertRaisesRegex(CommandError, "MinIO 를 읽지 못했습니다"):
                call_command("import_outputs", "game_1080", stdout=open("/dev/null", "w"))

    def test_old_version_rejected(self):
        self.write({"schema_version": 1, "header": {"genre": "lol"}, "segments": []})
        with self.assertRaises(bundle.UnsupportedBundle):
            outputs.save_video(self.out, "game_1080", "t", "ko")
        self.write(bundles.lol(version="3.0.0"))  # LoL 앞자리는 2
        with self.assertRaises(CommandError):
            call_command("import_outputs", "game_1080", stdout=open("/dev/null", "w"))
        self.assertFalse(Video.objects.exists())

    def stored(self):
        """import_outputs 가 MinIO 대신 임시 폴더를 읽게."""
        from domain.common import bundle
        return mock.patch("domain.esport.management.commands.import_outputs.stored",
                          side_effect=lambda name: bundle.LocalSource(Path(self.tmp.name) / name))

    def test_import_outputs_records_match_set(self):
        self.write(bundles.lol(context=HEADER))
        with self.stored():
            call_command("import_outputs", "game_1080", "--match", "32706", "--set", "2", stdout=open("/dev/null", "w"))
        v = Video.objects.get(work_name="game_1080")
        self.assertEqual((v.lol.opgg_match, v.lol.set_number, v.lol.header["match"]["set"]), (32706, 2, 2))

    def test_import_outputs_video_name(self):
        out = open("/dev/null", "w")
        self.enterContext(self.stored())
        call_command("import_outputs", "game_1080", "--video", "game.mp4", stdout=out)
        v = Video.objects.get(work_name="game_1080")
        self.assertEqual((v.playback_name, v.video_name), ("game.mp4", ""))  # 재분석 대상(video_name)은 그대로
        call_command("import_outputs", "game_1080", stdout=out)
        self.assertEqual(Video.objects.get(work_name="game_1080").playback_name, "game.mp4")  # 안 주면 그대로
        with self.assertRaises(CommandError):
            call_command("import_outputs", "game_1080", "--video", "../x.mp4", stdout=out)


class ImportFixTest(TestCase):
    """import_outputs 와 검수 적용본 (12-06): 적용본이 없는 예전 실행은 analyzer 에 만들게 하고, 넣은 뒤 DB 검수로 맞춘다."""

    def setUp(self):
        self.files = {"raw/g1/manifest.json": {"work_name": "g1", "bundle_key": "lol/g1/a1/analyzer.json", "raw_prefix": "raw/g1/a1/"},
                      "lol/g1/a1/analyzer.json": bundles.lol(lines=[])}
        self.enterContext(mock.patch("config.storage.get_json", side_effect=lambda k: self.files.get(k)))

    def make_fix(self, work_name, review):
        self.files["raw/g1/manifest.json"] = {**self.files["raw/g1/manifest.json"], "fix_key": "lol/g1/a1/analyzer_fix.json"}
        self.files["lol/g1/a1/analyzer_fix.json"] = {**bundles.lol(lines=[]), "created_at": "2026-12-06T00:00:00+00:00"}
        return {"work_name": work_name, "genre": "lol", "fix_key": "lol/g1/a1/analyzer_fix.json", "scene_index": False}

    def test_old_run_gets_fix(self):
        from domain.common.games import analyzer, fix
        with mock.patch.object(analyzer, "rebuild_bundle", side_effect=self.make_fix) as call, mock.patch.object(fix, "AUTO", True):
            call_command("import_outputs", "g1", stdout=open("/dev/null", "w"))
        v = Video.objects.get(work_name="g1")
        self.assertEqual(call.call_args_list[0].args, ("g1", {"cut_fixes": [], "lines": [], "added": [], "faces": []}))
        self.assertEqual(v.results["created_at"], "2026-12-06T00:00:00+00:00")  # 적용본을 읽음
        self.assertFalse(fix.stale(v))  # 넣은 뒤 DB 검수(빈 검수)로 맞춤

    def test_reimport_resets_fix_review(self):
        """다시 넣은 적용본은 어떤 검수로 만들었는지 모른다 → fix_review 를 비워 다음에 DB 검수로 다시 맞추게."""
        self.make_fix("g1", {})
        Video.objects.create(title="t", work_name="g1", fix_review="old")
        call_command("import_outputs", "g1", stdout=open("/dev/null", "w"))
        self.assertEqual(Video.objects.get(work_name="g1").fix_review, "")

    def test_analyzer_down_is_command_error(self):
        from core.exceptions import ApiError
        from domain.common.games import analyzer
        with mock.patch.object(analyzer, "rebuild_bundle", side_effect=ApiError("analyzer 에 연결하지 못했습니다", 502)):
            with self.assertRaisesRegex(CommandError, "검수 적용본을 만들지 못했습니다"):
                call_command("import_outputs", "g1", stdout=open("/dev/null", "w"))


class MatchInfoTest(TestCase):
    def test_detail_match_from_header(self):
        v = Video.objects.create(title="t", work_name="t")
        LolGame.objects.create(video=v, header=HEADER)
        d = self.client.get(f"/games/{v.id}").json()
        m = d["match"]
        self.assertEqual((m["tournament"], m["game"], m["score"], m["winner"], m["video_url"]),
                         ("Worlds 2026", 2, {"BLG": 3, "T1": 1}, "blue", "https://youtu.be/a"))
        self.assertEqual(m["blue"], {"team": "T1", "players": {
            "support": {"name": "Keria", "champion": "Poppy", "champion_ko": "뽀삐"}}})
        self.assertEqual(self.client.get("/games").json()[0]["teams"], {"blue": "T1", "red": "BLG"})

    def test_no_header(self):
        v = Video.objects.create(title="t", work_name="t")
        self.assertIsNone(self.client.get(f"/games/{v.id}").json()["match"])
