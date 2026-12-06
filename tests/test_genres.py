"""장르 정의: analyzer 가 MinIO config/genres.json 에 쓴 것을 받아 둔 것 (domain/common/genres.py). GET /genres, 장르별 단계 목록·단계 검사."""

from unittest import mock

from django.test import TestCase

from domain.common import genres
from core.exceptions import ApiError
from domain.common.models import GenreDef, Video
from tests import bundles


class GenresTest(TestCase):
    def test_list(self):
        body = self.client.get("/genres").json()
        self.assertEqual([g["key"] for g in body], ["lol", "drama"])
        drama = body[1]
        self.assertEqual((drama["stages"], drama["runnable"], drama["default"]),
                         (["header", "preprocess", "segments", "asr", "subtitles", "characters", "voice", "vlm", "highlights"],) * 3)
        self.assertNotIn("evaluate", body[0]["stages"])  # 12-01 뺌
        # 12-04: 화면·저장에 쓰는 장르 정보도 analyzer 장르 정의 그대로 넘긴다
        self.assertEqual((body[0]["label"], drama["label"]), ("LoL 중계", "드라마"))
        self.assertEqual([f["name"] for f in drama["form"]["fields"]], ["tmdb_query", "episode"])
        self.assertEqual(drama["stage_info"]["header"]["label"], "작품·출연진")
        self.assertEqual(drama["apply_stages"], ["vlm", "highlights"])
        self.assertEqual(list(GenreDef.objects.values_list("key", flat=True)), ["lol", "drama"])  # 받아 둠

    def test_keeps_last_when_analyzer_down(self):
        genres.all()  # 한 번 받아 둠
        GenreDef.objects.update(updated_at="2000-01-01T00:00:00Z")  # 오래됨 → 다시 물음
        genres._last_try = 0.0
        with mock.patch("domain.common.genres._load", side_effect=ApiError("연결 안 됨", 502)):
            self.assertEqual(genres.of("drama").stages[-1], "highlights")  # 마지막 값
            GenreDef.objects.all().delete()
            with self.assertRaises(ApiError):
                genres.all()  # 받아 둔 것도 없으면 오류

    def test_empty_definition_refreshes_now(self):
        """0025 마이그레이션 전에 받은 줄(정의 칸이 빔)은 10분을 기다리지 않고 바로 다시 읽는다 (코드 리뷰 12-04)."""
        genres.all()
        GenreDef.objects.update(definition={})  # 방금 받았지만 정의가 빔
        genres._last_try, genres._last_failed = genres.time.monotonic(), False  # 방금 읽었어도(성공)
        self.assertEqual(genres.of("drama").definition["shorts"]["layout"], "drama")  # 10분·60초 기다리지 않고 바로
        self.assertTrue(all(GenreDef.objects.values_list("definition", flat=True)))
        # 저장소가 꺼졌으면 빈 정의라도 60초 안에는 다시 묻지 않는다 (요청마다 기다리지 않게)
        GenreDef.objects.update(definition={})
        genres._last_try = 0.0
        with mock.patch("domain.common.genres._load", side_effect=ApiError("연결 안 됨", 502)) as load:
            genres.all(); genres.all(); genres.all()
        self.assertEqual(load.call_count, 1)

    def test_empty_answer_keeps_last(self):
        """analyzer 가 빈 목록을 줘도 받아 둔 장르 정의를 지우지 않는다 (코드 리뷰 12-02)."""
        genres.all()
        with mock.patch("domain.common.genres._load", return_value=[]):
            genres.refresh()
        self.assertEqual(list(GenreDef.objects.values_list("key", flat=True)), ["lol", "drama"])

    def test_detail_stages_follow_genre(self):
        lol = Video.objects.create(title="a", work_name="a")
        drama = bundles.save_drama("b", "b", lines=[])
        self.assertEqual(len(self.client.get(f"/games/{lol.id}").json()["stages"]), 8)
        st = {s["stage"]: s["status"] for s in self.client.get(f"/games/{drama.id}").json()["stages"]}
        self.assertEqual(st, {"header": "pending", "preprocess": "pending", "segments": "pending", "asr": "done", "subtitles": "pending", "characters": "pending", "voice": "pending", "vlm": "pending",
                              "highlights": "pending"})

    def test_lol_only_stage_rejected_for_drama(self):
        v = Video.objects.create(title="b", work_name="b", genre="drama", video_name="b.mp4")
        with mock.patch("domain.common.games.jobs.start") as start:
            r = self.client.post(f"/games/{v.id}/analyze", {"stages": ["asr", "roi_ocr"]}, content_type="application/json")
            self.assertEqual(r.status_code, 400)
            self.assertIn("roi_ocr", r.json()["error"])
            self.assertEqual(self.client.post(f"/games/{v.id}/analyze", {"stages": []},
                                              content_type="application/json").status_code, 400)
            start.assert_not_called()
