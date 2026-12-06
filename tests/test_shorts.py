"""숏폼 엔드포인트 (스펙 15~18번, 12-01 다시 살림). analyzer·저장소 호출은 바꿔 끼운다."""

from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from core.exceptions import ApiError
from domain.common import shorts as sh
from domain.common.models import Short, Video
from tests import bundles

EVENTS = [
    {"id": 1, "type": "kill", "team": "blue", "team_name": "T1", "start_sec": 100.0, "end_sec": 100.0, "game_time": "03:23",
     "players": {"killer": ["Doran"], "victims": ["Bin"]}},
    {"id": 2, "type": "kill", "team": "red", "team_name": "BLG", "start_sec": 105.0, "end_sec": 105.0, "game_time": "03:30",
     "players": {"killer": ["Xun"], "victims": ["Doran"]}},
]
MATCH = {"match": {"year": 2026, "league": "LCK", "name": "Grand final: GEN vs HLE", "set": 1}}
PLAYERS = {"red_jungle": {"team": "HLE", "name": "Kanavi", "champion": "나피리"}}


def state(key, status="queued", **kw):
    return {"key": key, "work_name": "t", "status": status, "output": None, "render_sec": None, "error": None, **kw}


def fake_create(key, *a):
    return state(key)


@mock.patch("domain.common.shorts.jobs.source_for", return_value="t.mp4")
class LolShortsTest(TestCase):
    @classmethod
    def setUpTestData(cls):
        cls.v = Video.objects.create(title="세트", work_name="t", duration=200.0, analyze_status="done",
                                     results={**bundles.lol(timeline_events=EVENTS, context=MATCH, players=PLAYERS),
                                              "created_at": "2026-12-01T00:00:00+00:00"})

    def post(self, body):
        return self.client.post(f"/games/{self.v.id}/shorts", body, content_type="application/json")

    def test_events_merge_and_reuse(self, _src):
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create) as cs:
            res = self.post({"event_ids": [2, 1]})
            self.assertEqual(res.status_code, 201)
            body = res.json()
            self.assertEqual(body["segments"], [{"start_sec": 94.0, "end_sec": 109.0}])  # 겹친 두 구간을 합침
            self.assertEqual((body["status"], body["attempts"], body["duration_sec"], body["layout"]), ("queued", 1, 15.0, "lol"))
            key, video, segments, title, title_lines, captions, layout = cs.call_args.args
            self.assertEqual((video, title, title_lines, captions, layout),
                             ("t.mp4", "킬 2", ["2026 LCK 결승 1세트", "킬 2"], [], "lol"))  # LoL 설명 자막은 꺼 둠
            again = self.post({"event_ids": [1, 2]})
        self.assertEqual((again.status_code, again.json()["id"], cs.call_count), (200, body["id"], 1))  # 같은 요청은 다시 안 맡김

    def test_segments_and_bad_requests(self, _src):
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create):
            res = self.post({"segments": [{"start_sec": 50, "end_sec": 60}, {"start_sec": 40, "end_sec": 55}], "title": "모음"})
        self.assertEqual((res.status_code, res.json()["segments"]), (201, [{"start_sec": 40.0, "end_sec": 60.0}]))
        for body, msg in [({}, "event_ids"), ({"event_ids": [99]}, "없는 이벤트"), ({"event_ids": [1], "pre_sec": 30}, "pre_sec"),
                          ({"segments": []}, "segments"), ({"segments": [{"start_sec": 10, "end_sec": 5}]}, "segments"),
                          ({"segments": [{"start_sec": 0, "end_sec": 5000}]}, "영상 길이"),
                          ({"segments": [{"start_sec": 0, "end_sec": 5}], "title": 3}, "title"),
                          ({"segments": [{"start_sec": 0, "end_sec": 5}], "event_ids": [1, "a"]}, "event_ids")]:  # 섞이면 500 이 아니라 400
            r = self.post(body)
            self.assertEqual(r.status_code, 400, body)
            self.assertIn(msg, r.json()["error"])
        self.assertEqual(self.client.get("/shorts/999").status_code, 404)

    def test_done_without_storage_key_fails(self, _src):
        """analyzer 에 저장소 설정이 없어 올리지 못했으면 실패로 남긴다."""
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create):
            sid = self.post({"event_ids": [1]}).json()["id"]
        key = Short.objects.get(pk=sid).key
        with mock.patch("domain.common.shorts.analyzer.get_short", return_value=state(key, "succeeded")):
            body = self.client.get(f"/shorts/{sid}").json()
        self.assertEqual(body["status"], "failed")

    def test_refresh_done_uploads_and_list(self, _src):
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create):
            sid = self.post({"event_ids": [1]}).json()["id"]
        short = Short.objects.get(pk=sid)
        # analyzer 가 렌더해 저장소에 올리고 storage_key 로 알려 준다 (12-04, api 는 파일을 옮기지 않음)
        done = state(short.key, "succeeded", output=f"t/shorts/{short.key}.mp4", render_sec=2.8,
                     storage_key=f"shorts/{short.key}.mp4")
        with mock.patch("domain.common.shorts.analyzer.get_short", return_value=done):
            body = self.client.get(f"/shorts/{sid}").json()
        self.assertEqual((body["status"], body["render_sec"]), ("done", 2.8))
        self.assertNotIn("bgm", body)  # BGM 은 12-01 뺐다
        self.assertTrue(body["video_url"].endswith(f"/shorts/{short.key}.mp4"))
        self.assertEqual(Short.objects.get(pk=sid).storage_key, f"shorts/{short.key}.mp4")
        self.assertEqual(self.client.get(f"/games/{self.v.id}/shorts").json()["shorts"][0]["id"], sid)

    def test_remove(self, _src):
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create):
            sid = self.post({"event_ids": [1]}).json()["id"]
        Short.objects.filter(pk=sid).update(status="done", storage_key="shorts/sx.mp4")
        with mock.patch("domain.common.shorts.storage.delete_file") as df:
            r = self.client.post(f"/shorts/{sid}/remove")
        self.assertEqual((r.status_code, r.json()), (200, {"id": sid, "removed": True}))
        self.assertEqual(df.call_args.args, ("shorts/sx.mp4",))
        self.assertFalse(Short.objects.filter(pk=sid).exists())
        self.assertEqual(self.client.post(f"/shorts/{sid}/remove").status_code, 404)
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create):
            sid = self.post({"event_ids": [2]}).json()["id"]
        Short.objects.filter(pk=sid).update(storage_key="shorts/sy.mp4")
        with mock.patch("domain.common.shorts.storage.delete_file", side_effect=OSError("저장소 꺼짐")):
            self.assertEqual(self.client.post(f"/shorts/{sid}/remove").status_code, 502)
        self.assertTrue(Short.objects.filter(pk=sid).exists())  # 저장소에서 못 지우면 기록은 남김

    def test_analyzer_restart_and_failed_retry(self, _src):
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create) as cs:
            sid = self.post({"event_ids": [1]}).json()["id"]
            with mock.patch("domain.common.shorts.analyzer.get_short", side_effect=ApiError("없음", 404)):
                body = self.client.get(f"/shorts/{sid}").json()  # analyzer 가 기록을 잃음 → 다시 맡김
            self.assertEqual((body["status"], body["attempts"], cs.call_count), ("queued", 2, 2))
            key = Short.objects.get(pk=sid).key
            with mock.patch("domain.common.shorts.analyzer.get_short", return_value=state(key, "failed", error="ffmpeg 실패")):
                self.assertEqual(self.client.get(f"/shorts/{sid}").json()["error"], "ffmpeg 실패")
            retry = self.post({"event_ids": [1]})  # 실패한 숏폼은 같은 요청으로 다시 렌더
        self.assertEqual((retry.status_code, retry.json()["attempts"], cs.call_count), (200, 3, 3))

    def test_analyzer_down_marks_failed(self, _src):
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=ApiError("analyzer 에 연결하지 못했습니다", 502)):
            self.assertEqual(self.post({"event_ids": [1]}).status_code, 502)
        self.assertEqual(Short.objects.get().status, "failed")

    def test_key_changes_with_analysis(self, _src):
        segs = [{"start_sec": 1.0, "end_sec": 2.0}]
        ov = sh.overlay(self.v, segs, "t")
        a = sh.make_key(self.v, segs, "t", [], ov)
        self.v.results = {**self.v.results, "created_at": "2026-12-02T00:00:00+00:00"}  # 분석을 다시 돌림 (analyzed_at 없는 옛 행)
        self.assertNotEqual(a, sh.make_key(self.v, segs, "t", [], ov))

    def test_key_same_when_only_review_fix_rebuilt(self, _src):
        """검수를 고쳐 적용본만 다시 만들면(results.created_at 만 바뀜) 같은 key: 같은 숏폼을 다시 렌더하지 않는다.
        분석을 다시 돌리면(원본 created_at = analyzed_at 이 바뀜) 다른 key."""
        segs = [{"start_sec": 1.0, "end_sec": 2.0}]
        ov = sh.overlay(self.v, segs, "t")
        self.v.analyzed_at = "2026-12-01T00:00:00+00:00"
        a = sh.make_key(self.v, segs, "t", [], ov)
        self.v.results = {**self.v.results, "created_at": "2026-12-06T00:00:00+00:00"}
        self.assertEqual(a, sh.make_key(self.v, segs, "t", [], ov))
        self.v.analyzed_at = "2026-12-07T00:00:00+00:00"
        self.assertNotEqual(a, sh.make_key(self.v, segs, "t", [], ov))


@mock.patch("domain.common.shorts.jobs.source_for", return_value="d.mp4")
class DramaShortsTest(TestCase):
    def setUp(self):
        lines = [{"id": 1, "start_sec": 10.0, "end_sec": 13.0, "language": "ko", "text": "그게 무슨 말이에요"}]
        self.v = Video.objects.create(title="드라마", work_name="d", genre="drama", duration=100.0, analyze_status="done",
                                      results=bundles.drama(lines=lines, show={"name": "100일의 거짓말", "episode": 1, "tmdb_id": 9}))

    def test_layout_title_and_no_captions(self, _src):
        with mock.patch("domain.common.shorts.analyzer.create_short", side_effect=fake_create) as cs:
            res = self.client.post(f"/games/{self.v.id}/shorts", {"segments": [{"start_sec": 9, "end_sec": 20}], "title": "첫 만남"},
                                   content_type="application/json")
        self.assertEqual((res.status_code, res.json()["layout"]), (201, "drama"))
        _, video, _, _, title_lines, captions, layout = cs.call_args.args
        self.assertEqual((video, title_lines, captions, layout), ("d.mp4", ["100일의 거짓말 1화", "첫 만남"], [], "drama"))  # 대사 자막 없음

    def test_event_mode_is_lol_only(self, _src):
        r = self.client.post(f"/games/{self.v.id}/shorts", {"event_ids": [1]}, content_type="application/json")
        self.assertEqual(r.status_code, 400)
