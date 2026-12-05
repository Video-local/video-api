"""세트 영상 /games 엔드포인트 (스펙 시트 spec_sheet_lol 1~5번)."""

from django.test import TestCase

from domain.common.models import Video
from tests import bundles

RUNS = [
    {"tag": "team", "slot": "blue", "kind": "team", "text": "T1", "raw": "T1", "start_sec": 0, "end_sec": 100, "conf": 0.9, "samples": 200},
    {"tag": "player_name", "slot": "red_support", "kind": "player", "text": "ON", "raw": "ON", "start_sec": 0, "end_sec": 90, "conf": 0.9, "samples": 180},
    {"tag": "player_name", "slot": "red_support", "kind": "player", "text": "JON", "raw": "JON", "start_sec": 90, "end_sec": 91, "conf": 0.6, "samples": 2},
    {"tag": "team_kills", "slot": "red", "kind": "score", "text": "3", "raw": "3", "start_sec": 40, "end_sec": 60, "conf": 1.0, "samples": 40},
    {"tag": "kda", "slot": "blue_top", "kind": "score", "text": "10/0/0", "raw": "10/0/0", "start_sec": 45, "end_sec": 45.5, "conf": 0.5, "samples": 1},
]
LINES = [
    {"id": 1, "start_sec": 10.0, "end_sec": 12.0, "speaker": None, "language": "ko", "text": "온 선수"},
    {"id": 2, "start_sec": 50.0, "end_sec": 52.0, "speaker": None, "language": "ko", "text": "캐리아"},
]


class GamesTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.v = Video.objects.create(
            title="테스트 세트", work_name="t", duration=100.0, analyze_status="done",
            results=bundles.lol(runs=RUNS, lines=LINES, elapsed={"asr": 5.0}))

    def test_list_and_detail(self):
        self.assertEqual(self.client.get("/games").json()[0]["title"], "테스트 세트")
        d = self.client.get(f"/games/{self.v.id}").json()
        self.assertIsNone(d["match"])
        status = {s["stage"]: (s["status"], s["elapsed_sec"]) for s in d["stages"]}
        self.assertEqual(status["asr"], ("done", 5.0))
        self.assertEqual(status["roi_ocr"], ("done", None))
        self.assertIsNone(d["video_url"])  # 원본 파일 이름을 모르면 재생 주소 없음

    def test_video_url(self):
        v = Video.objects.create(title="원본 있음", work_name="lck_900-1500s", video_name="lck final.mp4")
        with self.settings(API_PUBLIC_URL="http://localhost:8002/"):  # 원본 재생은 api (12-04 analyzer 에서 옮김)
            d = self.client.get(f"/games/{v.id}").json()
            self.assertEqual(d["video"], "lck final.mp4")
            self.assertEqual(d["video_url"], "http://localhost:8002/videos/lck%20final.mp4/file")
            part = Video.objects.create(title="구간", work_name="lck_final_900-1500s", playback_name="lck_final.mp4")
            d = self.client.get(f"/games/{part.id}").json()
        self.assertEqual((d["video"], d["video_url"]), (None, "http://localhost:8002/videos/lck_final.mp4/file"))

    def test_video_file_range(self):
        """GET /videos/{name}/file: 원본 영상 그대로, Range 요청, ui 출처만 CORS (12-04 analyzer 에서 옮김)."""
        import tempfile
        from pathlib import Path
        from unittest import mock

        with tempfile.TemporaryDirectory() as d:
            (Path(d) / "a.mp4").write_bytes(b"0123456789")
            (Path(d) / "notes.txt").write_text("x")
            with mock.patch.dict("os.environ", {"VIDEOS_ROOT": d}), self.settings(VIDEO_ALLOW_ORIGIN="http://localhost:8000"):
                r = self.client.get("/videos/a.mp4/file", HTTP_RANGE="bytes=2-4")
                self.assertEqual((r.status_code, b"".join(r.streaming_content)), (206, b"234"))
                self.assertEqual(r["Content-Range"], "bytes 2-4/10")
                self.assertEqual(r["Access-Control-Allow-Origin"], "http://localhost:8000")
                r = self.client.get("/videos/a.mp4/file")
                self.assertEqual((r.status_code, b"".join(r.streaming_content)), (200, b"0123456789"))
                self.assertEqual(self.client.get("/videos/a.mp4/file", HTTP_RANGE="bytes=20-").status_code, 416)
                for bad in ("b.mp4", "notes.txt", "..%2Fa.mp4"):
                    self.assertEqual(self.client.get(f"/videos/{bad}/file").status_code, 404, bad)

    def test_screen_endpoint_removed(self):
        self.assertEqual(self.client.get(f"/games/{self.v.id}/screen").status_code, 404)  # 3번은 12-01 뺌

    def test_lines_with_screen(self):
        lines = self.client.get(f"/games/{self.v.id}/lines").json()
        self.assertEqual(lines[0]["screen"]["player_name"]["red_support"], "ON")  # 가장 오래 뜬 이름
        self.assertNotIn("team_kills", lines[0]["screen"])
        self.assertEqual(lines[1]["screen"]["team_kills"], {"red": "3"})
        self.assertNotIn("translations", lines[1])  # 번역은 쓰지 않음
        self.assertEqual(len(self.client.get(f"/games/{self.v.id}/lines?from_sec=20").json()), 1)

    def test_analysis_and_errors(self):
        d = self.client.get(f"/games/{self.v.id}/analysis").json()  # analyzer.json 통째로
        self.assertEqual((d["schema_version"], d["header"]["genre"]), ("2.2.0", "lol"))
        empty = Video.objects.create(title="빈", work_name="e")
        r = self.client.get(f"/games/{empty.id}/analysis")
        self.assertEqual((r.status_code, r.json()), (404, {"error": "분석 결과가 없습니다"}))
        old = Video.objects.create(title="옛", work_name="o", results={"asr": {"schema_version": 1, "result": {"lines": LINES}}})
        self.assertEqual(self.client.get(f"/games/{old.id}/analysis").status_code, 404)  # 옛 형식은 결과 없음
        self.assertEqual(self.client.get(f"/games/{old.id}/lines").status_code, 404)
        self.assertEqual(self.client.get("/games/999").json(), {"error": "영상을 찾을 수 없습니다"})
