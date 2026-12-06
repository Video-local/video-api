"""영상 등록·분석 실행 (analyzer 호출은 가짜로 바꾼다)."""

import tempfile
from pathlib import Path
from unittest import mock

from django.test import TestCase

from core.exceptions import ApiError
from domain.common.games import jobs
from domain.common import bundle
from domain.common.models import Video
from tests import bundles

SOURCES = [
    {"name": "game_1080.mp4", "size_bytes": 1, "duration_sec": 60.0, "width": 1920, "height": 1080,
     "has_audio": True, "selectable": True, "reason": None},
    {"name": "raw.mov", "size_bytes": 1, "duration_sec": 60.0, "width": 3420, "height": 2214,
     "has_audio": True, "selectable": False, "reason": "3420x2214 (1920x1080 만 가능)"},
]


class GameJobTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        bundles.write(Path(self.tmp.name) / "game_1080", bundles.lol(duration=60.0))
        patches = [mock.patch("domain.common.sources.list_videos", return_value=SOURCES),
                   mock.patch("domain.common.games.analyzer.start_job", return_value={"status": "running"}),
                   # 실제 analyzer 에 묻지 않게: 기본은 "진행 중"
                   mock.patch("domain.common.games.analyzer.get_job", return_value={"status": "running", "current_stage": None,
                                                                        "stages": [], "elapsed_sec": 0.0}),
                   # MinIO 대신 임시 폴더에서 읽는다 (결과 위치: raw/<영상>/manifest.json → analyzer.json)
                   mock.patch("domain.common.games.jobs.stored",
                              side_effect=lambda name: bundle.LocalSource(Path(self.tmp.name) / name))]
        self.mocks = [p.start() for p in patches]
        self.addCleanup(mock.patch.stopall)
        self.addCleanup(self.tmp.cleanup)

    def test_sources_and_reject_raw(self):
        rows = self.client.get("/sources").json()
        self.assertEqual([(r["name"], r["selectable"], r["game_id"]) for r in rows],
                         [("game_1080.mp4", True, None), ("raw.mov", False, None)])
        r = self.client.post("/games", {"video": "raw.mov"}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
        self.assertIn("고를 수 없는 영상", r.json()["error"])

    def test_create_with_match_runs_header_first(self):
        body = {"video": "game_1080.mp4", "match": 32706, "set": 2, "stages": ["asr"]}
        r = self.client.post("/games", body, content_type="application/json")
        self.assertEqual(r.status_code, 201)
        v = Video.objects.get()
        self.assertEqual((v.lol.opgg_match, v.lol.set_number), (32706, 2))
        args = self.mocks[1].call_args.args
        self.assertEqual((args[2], args[3]), (["header", "asr"], "lol"))  # LoL 요청
        self.assertEqual((args[4]["match"], args[4]["set"]), (32706, 2))
        extra = args[4]["terms_extra"]  # 받아쓰기 교정에 선수·팀 이름 사전
        self.assertIn({"text": "젠지", "kind": "team", "name": "GEN"}, extra)
        Video.objects.update(analyze_status="done")
        bad = self.client.post("/games", {**body, "set": "x"}, content_type="application/json")
        self.assertEqual(bad.status_code, 400)

    def test_header_dropped_without_match(self):
        v = Video.objects.create(title="t", work_name="game_1080", analyze_status="done")
        r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["header", "asr"]}, content_type="application/json")
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.mocks[1].call_args.args[2], ["asr"])  # 경기·세트를 모르면 header 는 뺀다
        Video.objects.filter(pk=v.pk).update(analyze_status="done")
        r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["header"]}, content_type="application/json")
        self.assertEqual(r.status_code, 400)

    def test_context_gets_cut_fixes(self):
        from domain.common.models import CutAdded, CutReview
        seg = [{"id": 1, "start_sec": 10.0, "end_sec": 10.0, "kind": "cut"}]
        v = Video.objects.create(title="t", work_name="game_1080", analyze_status="done", results=bundles.lol(transitions=seg))
        CutReview.objects.create(video=v, transition_id=1, start_sec=10.0, kind="cut", verdict="pass",
                                 fix_start_sec=10.5, fix_end_sec=10.5, fix_kind="cut")
        CutAdded.objects.create(video=v, start_sec=30.0, end_sec=30.0, kind="cut")
        r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["context", "shorts"]}, content_type="application/json")
        self.assertEqual(r.status_code, 202)
        context = self.mocks[1].call_args.args[4]
        self.assertEqual(context["review"]["cut_fixes"], [
            {"transition_id": 1, "orig_start_sec": 10.0, "orig_kind": "cut", "start_sec": 10.5, "end_sec": 10.5, "kind": "cut"},
            {"transition_id": None, "start_sec": 30.0, "end_sec": 30.0, "kind": "cut"}])

    def test_drama_highlights_gets_cut_fixes(self):
        """드라마도 고친 컷을 넘긴다. 12-06 부터 어떤 단계를 돌려도 검수 전체(review)를 넘긴다: analyzer.json 을 매번 다시 만들므로."""
        from domain.common.models import CutReview
        seg = [{"id": 1, "start_sec": 10.0, "end_sec": 10.0, "kind": "cut"}]
        v = bundles.save_drama("game_1080", "t", transitions=seg, video={"video_name": "game_1080.mp4"})
        self.assertEqual(v.transitions, seg)  # cuts.json tr-001 → 정수 번호로 저장
        CutReview.objects.create(video=v, transition_id=1, start_sec=10.0, kind="cut", removed=True)
        r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["highlights"]}, content_type="application/json")
        self.assertEqual(r.status_code, 202)
        context = self.mocks[1].call_args.args[4]
        self.assertEqual(context["review"]["cut_fixes"], [{"transition_id": 1, "orig_start_sec": 10.0, "orig_kind": "cut", "removed": True}])
        Video.objects.filter(pk=v.pk).update(analyze_status="done")
        self.client.post(f"/games/{v.id}/analyze", {"stages": ["asr"]}, content_type="application/json")
        self.assertEqual(len(self.mocks[1].call_args.args[4]["review"]["cut_fixes"]), 1)  # asr 만 돌려도 넘김 (analyzer.json 은 늘 검수 반영)

    def test_create_start_and_finish(self):
        r = self.client.post("/games", {"video": "game_1080.mp4", "title": "테스트", "language": "ko"},
                             content_type="application/json")
        self.assertEqual(r.status_code, 201)
        v = Video.objects.get(work_name="game_1080")
        self.assertEqual((v.title, v.video_name, v.analyze_status), ("테스트", "game_1080.mp4", "running"))
        args = self.mocks[1].call_args.args
        self.assertEqual((args[1], args[2]), ("game_1080.mp4", ["preprocess", "segments", "roi_ocr", "asr", "timeline", "context", "shorts"]))

        # 다시 시작하면 409
        r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["asr"]}, content_type="application/json")
        self.assertEqual(r.status_code, 409)

        with mock.patch("domain.common.games.analyzer.get_job", return_value={"status": "running", "current_stage": "asr",
                                                                  "stages": ["asr"], "elapsed_sec": 3.0}):
            d = self.client.get(f"/games/{v.id}").json()
        self.assertEqual((d["analyze_status"], d["progress"]["current_stage"]), ("running", "asr"))

        with mock.patch("domain.common.games.analyzer.get_job", return_value={"status": "succeeded"}):
            d = self.client.get(f"/games/{v.id}").json()
        self.assertEqual((d["analyze_status"], d["duration_sec"], d["error"]), ("done", 60.0, None))

    def test_failed_and_analyzer_restart(self):
        v = Video.objects.create(title="t", work_name="game_1080", video_name="game_1080.mp4",
                                     analyze_status="running", job_id="j1")
        with mock.patch("domain.common.games.analyzer.get_job", return_value={"status": "failed", "error": "오디오 트랙이 없어"}):
            d = self.client.get(f"/games/{v.id}").json()
        self.assertEqual((d["analyze_status"], d["error"]), ("failed", "오디오 트랙이 없어"))

        Video.objects.filter(pk=v.pk).update(analyze_status="running")
        with mock.patch("domain.common.games.analyzer.get_job", side_effect=ApiError("작업을 찾을 수 없습니다", 404)):
            d = self.client.get(f"/games/{v.id}").json()
        self.assertEqual(d["analyze_status"], "failed")
        self.assertIn("다시 시작", d["error"])

    def test_broken_result_file_fails_only_that_video(self):
        """결과 파일이 깨져 있으면 그 영상만 failed + 이유, 목록(1번)은 그대로 (코드 리뷰 12-02)."""
        (Path(self.tmp.name) / "game_1080" / "analyzer.json").write_text("{", encoding="utf-8")  # 쓰다 만 파일
        v = Video.objects.create(title="t", work_name="game_1080", video_name="game_1080.mp4", analyze_status="running", job_id="j1")
        with mock.patch("domain.common.games.analyzer.get_job", return_value={"status": "succeeded"}):
            r = self.client.get("/games")
        self.assertEqual(r.status_code, 200)
        v.refresh_from_db()
        self.assertEqual(v.analyze_status, "failed")
        self.assertIn("분석 결과를 저장하지 못했습니다", v.error)

    def test_analyze_stages(self):
        v = Video.objects.create(title="t", work_name="game_1080", analyze_status="done")
        r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["timeline"]}, content_type="application/json")
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.mocks[1].call_args.args[2], ["timeline"])
        self.assertEqual(Video.objects.get(pk=v.pk).video_name, "game_1080.mp4")  # work_name 으로 찾음
        Video.objects.filter(pk=v.pk).update(analyze_status="done")
        bad = self.client.post(f"/games/{v.id}/analyze", {"stages": ["translate"]}, content_type="application/json")
        self.assertEqual(bad.status_code, 400)  # 번역은 실행하지 않는다
        self.assertEqual(self.client.get(f"/games/{v.id}/estimate").status_code, 404)

    def test_source_for_missing(self):
        v = Video.objects.create(title="t", work_name="없는영상")
        with self.assertRaises(ApiError):
            jobs.source_for(v)


class GenreJobTest(TestCase):
    """장르별 기본 단계·다시 올리기·받아쓰기 사전 (코드 리뷰 1·2·3·6번)."""

    setUp = GameJobTest.setUp

    def post(self, **body):
        return self.client.post("/games", {"video": "game_1080.mp4", **body}, content_type="application/json")

    def test_drama_defaults_and_keeps_genre(self):
        start = self.mocks[1]
        r = self.post(genre="drama", episode=1, tmdb_query="작품")
        self.assertEqual(r.status_code, 201)
        drama_stages = ["header", "preprocess", "segments", "asr", "subtitles", "characters", "voice", "vlm", "highlights"]
        args = start.call_args.args
        self.assertEqual(args[2], drama_stages)
        # 드라마 요청: 작품 이름·회차만. 출연진·배우 사진·이름 교정·장면 나누기 설정은 analyzer 가 장르로 정한다
        self.assertEqual((args[3], args[4]), ("drama", {"tmdb_query": "작품", "episode": 1, "review": {"cut_fixes": [], "lines": [], "added": [], "faces": []}}))
        v = Video.objects.get()
        v.analyze_status = "done"
        v.save()
        self.client.post(f"/games/{v.id}/analyze", {}, content_type="application/json")
        self.assertEqual(start.call_args.args[2], drama_stages)  # 다시 실행도 드라마 단계
        v.refresh_from_db()
        v.analyze_status = "done"
        v.save()
        self.post()  # genre 없이 다시 올림 → 드라마 그대로
        v.refresh_from_db()
        self.assertEqual((v.genre, v.drama.episode, v.drama.tmdb_query), ("drama", 1, "작품"))

    def test_drama_without_title_skips_header(self):
        start = self.mocks[1]
        self.assertEqual(self.post(genre="drama", episode=2).status_code, 201)
        args = start.call_args.args
        self.assertEqual(args[2], ["preprocess", "segments", "asr", "subtitles", "characters", "voice", "vlm", "highlights"])  # 작품 이름을 모르면 header 는 뺀다
        self.assertEqual(args[4], {"tmdb_query": None, "episode": 2, "review": {"cut_fixes": [], "lines": [], "added": [], "faces": []}})

    def test_title_change_adds_header(self):  # 코드 리뷰 7번
        from domain.drama.models import DramaEpisode
        start = self.mocks[1]
        self.post(genre="drama", episode=1, tmdb_query="새 작품")
        v = Video.objects.get()
        DramaEpisode.objects.filter(video=v).update(tmdb={"id": 9, "name": "옛 작품", "query": "옛 작품"})
        Video.objects.filter(pk=v.pk).update(analyze_status="done")
        self.client.post(f"/games/{v.id}/analyze", {"stages": ["characters"]}, content_type="application/json")
        self.assertEqual(start.call_args.args[2], ["header", "characters"])  # 작품 이름이 바뀌어 출연진부터 다시
        DramaEpisode.objects.filter(video=v).update(tmdb={"id": 9, "name": "새 작품", "query": "새 작품"})
        Video.objects.filter(pk=v.pk).update(analyze_status="done")
        self.client.post(f"/games/{v.id}/analyze", {"stages": ["characters"]}, content_type="application/json")
        self.assertEqual(start.call_args.args[2], ["characters"])

    def test_unknown_genre_sent_as_lol(self):  # 코드 리뷰 2번 (예전 variety 영상)
        v = Video.objects.create(title="t", work_name="game_1080", genre="variety", analyze_status="done")
        r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["asr"]}, content_type="application/json")
        self.assertEqual(r.status_code, 202)
        self.assertEqual(self.mocks[1].call_args.args[3], "lol")

    def test_bad_drama_fields(self):
        for body in ({"episode": -1}, {"episode": 1.5}, {"tmdb_query": 123}, {"tmdb_query": "x" * 201}):
            self.assertEqual(self.post(genre="drama", **body).status_code, 400, body)

    def test_failed_start_keeps_genre_and_match(self):
        """다시 올릴 때 작업을 못 맡기면(400·502) 장르를 바꾸거나 LoL 경기 정보를 지우지 않는다 (코드 리뷰 12-02)."""
        from domain.esport.models import LolGame
        self.post(match=32706, set=2)
        v = Video.objects.get()
        Video.objects.filter(pk=v.pk).update(analyze_status="done")
        r = self.post(genre="drama", stages=["header"])  # 작품 이름 없이 header 만 → 400
        self.assertEqual(r.status_code, 400)
        self.assertEqual(Video.objects.get(pk=v.pk).genre, "lol")
        self.assertTrue(LolGame.objects.filter(video=v).exists())
        self.mocks[1].side_effect = ApiError("analyzer 연결 실패", 502)
        self.assertEqual(self.post(genre="drama").status_code, 502)
        self.assertTrue(LolGame.objects.filter(video=v).exists())
        self.assertEqual(Video.objects.get(pk=v.pk).analyze_status, "done")

    def test_lol_to_drama_drops_match(self):
        from domain.esport.models import LolGame
        self.post(match=32706, set=2)
        v = Video.objects.get()
        LolGame.objects.filter(video=v).update(header={"teams": {"blue": {"name": "T1"}, "red": {"name": "BLG"}},
                                                         "match": {"opgg_id": 32706}})
        Video.objects.filter(pk=v.pk).update(analyze_status="done")
        d = self.post(genre="drama").json()
        self.assertEqual((d["teams"], d["match"]), (None, None))
        self.assertFalse(LolGame.objects.filter(video=v).exists())
        self.assertIn("characters", [s["stage"] for s in d["stages"]])  # 드라마에만 보이는 단계
