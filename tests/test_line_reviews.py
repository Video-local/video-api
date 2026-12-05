"""대사 검수 POST /games/{id}/lines/{line_id}/review (스펙 시트 13번)와 고친 문장(숏폼 자막)."""

from django.test import TestCase

from domain.common.models import Video, LineReview
from tests import bundles

LINES = [
    {"id": 1, "start_sec": 10.0, "end_sec": 12.0, "speaker": None, "language": "ko", "text": "캐리아 좋아요"},
    {"id": 2, "start_sec": 50.0, "end_sec": 52.0, "speaker": None, "language": "ko", "text": "티언 승리"},
]


def asr(lines):
    return bundles.lol(lines=lines)


class LineReviewTest(TestCase):
    def setUp(self):
        self.v = Video.objects.create(title="t", work_name="game_1080", video_name="game_1080.mp4",
                                          analyze_status="done", results=asr(LINES))

    def post(self, line_id, body):
        return self.client.post(f"/games/{self.v.id}/lines/{line_id}/review", body, content_type="application/json")

    def lines(self):
        return {x["id"]: x for x in self.client.get(f"/games/{self.v.id}/lines").json()}

    def test_edit_and_mark(self):
        self.assertIsNone(self.lines()[1]["review"])
        r = self.post(1, {"text": " 케리아 좋아요 ", "reviewed": True}).json()
        self.assertEqual(r["review"]["text"], "케리아 좋아요")
        self.assertTrue(r["review"]["reviewed"])
        line = self.lines()[1]
        self.assertEqual(line["text"], "캐리아 좋아요")  # 원문은 그대로
        self.assertEqual(line["review"]["text"], "케리아 좋아요")
        # 표시만 바꾸면 고친 문장은 남는다
        self.assertFalse(self.post(1, {"reviewed": False}).json()["review"]["reviewed"])
        self.assertEqual(self.lines()[1]["review"]["text"], "케리아 좋아요")
        # 원문과 같은 문장을 보내면 안 고친 것으로
        self.assertIsNone(self.post(1, {"text": "캐리아 좋아요"}).json()["review"]["text"])

    def test_verdict_pass_fail(self):
        """통과·불통 (12-04, 컷 검수와 같은 방식). 예전 O 는 통과, X 는 미검수."""
        r = self.post(1, {"verdict": "fail"}).json()["review"]
        self.assertEqual((r["verdict"], r["reviewed"]), ("fail", True))
        r = self.post(1, {"verdict": None}).json()["review"]
        self.assertEqual((r["verdict"], r["reviewed"]), (None, False))
        self.assertEqual(self.post(2, {"reviewed": True}).json()["review"]["verdict"], "pass")
        LineReview.objects.filter(line_id=2).update(verdict="")  # 12-04 전에 O 로 저장한 것
        self.assertEqual(self.lines()[2]["review"]["verdict"], "pass")
        self.assertEqual(self.post(1, {"verdict": "ok"}).status_code, 400)

    def test_errors(self):
        self.assertEqual(self.post(1, {}).status_code, 400)
        self.assertEqual(self.post(1, {"text": "  "}).status_code, 400)
        self.assertEqual(self.post(1, {"reviewed": "yes"}).status_code, 400)
        self.assertEqual(self.post(99, {"reviewed": True}).status_code, 404)
        self.assertEqual(self.client.post(f"/games/{self.v.id + 1}/lines/1/review", {"reviewed": True},
                                          content_type="application/json").status_code, 404)

    def test_asr_rerun_drops_stale_review(self):
        self.post(2, {"text": "티원 승리", "reviewed": True})
        self.v.results = asr([LINES[0], {**LINES[1], "text": "티원이 승리"}])
        self.v.save()
        self.assertIsNone(self.lines()[2]["review"])  # 원문이 바뀌어 쓰지 않음
        r = self.post(2, {"reviewed": True}).json()["review"]  # 다시 검수하면 새로 시작
        self.assertIsNone(r["text"])
        self.assertEqual(LineReview.objects.get(video=self.v, line_id=2).asr_text, "티원이 승리")


class LineAddedTest(TestCase):
    """ASR 가 놓친 대사를 사람이 추가 (26~28번, 12-04). 4번 /lines 에 id null · added_id 로 섞여 나온다."""

    def setUp(self):
        self.v = Video.objects.create(title="t", work_name="game_1080", video_name="game_1080.mp4",
                                      analyze_status="done", results=asr(LINES))
        self.url = f"/games/{self.v.id}/lines"

    def post(self, url, body):
        return self.client.post(url, body, content_type="application/json")

    def test_add_edit_remove(self):
        r = self.post(self.url, {"start_sec": 30.0, "text": " 빠진 대사 "})
        self.assertEqual(r.status_code, 201)
        a = r.json()
        self.assertEqual((a["id"], a["end_sec"], a["text"], a["review"]["verdict"]), (None, 32.0, "빠진 대사", "pass"))  # 끝 없으면 +2초
        got = self.client.get(self.url).json()
        self.assertEqual([(x["id"], x.get("added_id")) for x in got], [(1, None), (None, a["added_id"]), (2, None)])  # 시간순
        self.assertEqual(len(self.client.get(self.url + "?from_sec=40").json()), 1)  # 범위 거르기에도 같이
        u = f"{self.url}/added/{a['added_id']}"
        e = self.post(u, {"text": "고친 대사", "end_sec": 33.5, "verdict": "fail"}).json()
        self.assertEqual((e["text"], e["start_sec"], e["end_sec"], e["review"]["verdict"]), ("고친 대사", 30.0, 33.5, "fail"))
        self.assertEqual(self.post(u + "/remove", {}).json(), {"added_id": a["added_id"], "removed": True})
        self.assertEqual(len(self.client.get(self.url).json()), 2)
        self.assertEqual(self.post(u, {"text": "x"}).status_code, 404)

    def test_errors(self):
        for body in ({"text": "x"}, {"start_sec": -1, "text": "x"}, {"start_sec": 5, "end_sec": 4, "text": "x"},
                     {"start_sec": 5, "text": "  "}, {"start_sec": 5, "text": "x", "speaker": "char-9"}):
            self.assertEqual(self.post(self.url, body).status_code, 400, body)
        a = self.post(self.url, {"start_sec": 5, "text": "x"}).json()
        self.assertEqual(self.post(f"{self.url}/added/{a['added_id']}", {}).status_code, 400)
        self.assertEqual(self.post(f"{self.url}/added/{a['added_id']}", {"verdict": "ok"}).status_code, 400)

    def test_speaker_goes_to_voice_labels(self):
        from domain.common import bundle
        from domain.common.games import reviews
        from domain.drama.models import Cast

        Cast.objects.create(game=self.v, tmdb_person_id=7, actor="배우", role="역")
        self.post(self.url, {"start_sec": 30.0, "end_sec": 31.0, "text": "빠진 대사", "speaker": "char-7"})
        labels = reviews.speaker_labels(self.v, bundle.lines(self.v.results))
        self.assertEqual(labels, [{"start_sec": 30.0, "end_sec": 31.0, "speaker": "char-7"}])


class LineEditTest(TestCase):
    """대사 시간 고치기 · 지움 표시 (13번) · 다음 대사와 합치기 (29번), 12-04. ASR 결과는 그대로."""

    def setUp(self):
        self.v = Video.objects.create(title="t", work_name="game_1080", video_name="game_1080.mp4",
                                      analyze_status="done", results=asr(LINES))

    def post(self, url, body=None):
        return self.client.post(f"/games/{self.v.id}/lines/{url}", body or {}, content_type="application/json")

    def lines(self):
        return {x["id"]: x for x in self.client.get(f"/games/{self.v.id}/lines").json()}

    def test_time_and_remove(self):
        r = self.post("1/review", {"start_sec": 9.5, "end_sec": 12.5}).json()["review"]
        self.assertEqual((r["start_sec"], r["end_sec"], r["removed"]), (9.5, 12.5, False))
        self.assertEqual(self.lines()[1]["start_sec"], 10.0)  # ASR 시간은 그대로
        self.assertEqual(self.post("1/review", {"end_sec": 9.0}).status_code, 400)  # 끝이 시작보다 앞
        self.assertIsNone(self.post("1/review", {"start_sec": None}).json()["review"]["start_sec"])  # null 이면 되돌림
        self.assertTrue(self.post("2/review", {"removed": True}).json()["review"]["removed"])
        self.assertTrue(self.lines()[2]["review"]["removed"])
        self.assertEqual(self.post("2/review", {"removed": "yes"}).status_code, 400)

    def test_merge(self):
        self.post("1/review", {"text": "케리아 좋아요"})
        r = self.post("1/merge")
        self.assertEqual(r.status_code, 200)
        a, b = r.json()["line"]["review"], r.json()["merged"]["review"]
        self.assertEqual((a["text"], a["end_sec"]), ("케리아 좋아요 티언 승리", 52.0))
        self.assertEqual((r.json()["merged"]["id"], b["removed"], b["merged_into"]), (2, True, 1))
        self.assertEqual(self.post("1/merge").status_code, 400)  # 다음 대사가 없음 (2번은 지움)
        self.assertEqual(self.post("2/merge").status_code, 400)  # 지운 대사
        self.assertEqual(self.post("9/merge").status_code, 404)
        b = self.post("2/review", {"removed": False}).json()["review"]  # 되살려도 합친 기록은 남음 (되돌리기로 다시 지울 때)
        self.assertEqual((b["removed"], b["merged_into"]), (False, 1))

    def test_merge_follows_fixed_time(self):
        self.v.results = asr(LINES + [{"id": 3, "start_sec": 30.0, "end_sec": 31.0, "speaker": None, "language": "ko", "text": "셋"}])
        self.v.save()
        self.post("3/review", {"start_sec": 60.0, "end_sec": 61.0})  # 3번을 2번 뒤로 옮김 → 1번 다음은 2번
        self.assertEqual(self.post("1/merge").json()["merged"]["id"], 2)

    def test_merge_refused(self):
        from domain.drama.models import Cast

        Cast.objects.create(game=self.v, tmdb_person_id=7, actor="가", role="가")
        Cast.objects.create(game=self.v, tmdb_person_id=8, actor="나", role="나")
        self.post("1/review", {"speaker": "char-7"})
        self.post("2/review", {"speaker": "char-8"})
        self.assertEqual(self.post("1/merge").status_code, 400)  # 말한 사람이 다름
        self.post("2/review", {"speaker": ""})
        self.client.post(f"/games/{self.v.id}/lines", {"start_sec": 30.0, "text": "사이"}, content_type="application/json")
        self.assertEqual(self.post("1/merge").status_code, 400)  # 사이에 추가한 대사
        self.assertFalse(LineReview.objects.filter(video=self.v, line_id=2, removed=True).exists())

    def test_merge_takes_next_speaker(self):
        from domain.drama.models import Cast

        Cast.objects.create(game=self.v, tmdb_person_id=7, actor="가", role="가")
        self.post("2/review", {"speaker": "char-7"})
        self.assertEqual(self.post("1/merge").json()["line"]["review"]["speaker"], "char-7")

    def test_removed_and_moved_in_voice_labels(self):
        from domain.common import bundle
        from domain.common.games import reviews
        from domain.drama.models import Cast

        Cast.objects.create(game=self.v, tmdb_person_id=7, actor="배우", role="역")
        self.post("1/review", {"speaker": "char-7", "start_sec": 9.0})
        self.post("2/review", {"speaker": "char-7", "removed": True})
        labels = reviews.speaker_labels(self.v, bundle.lines(self.v.results))
        self.assertEqual(labels, [{"start_sec": 9.0, "end_sec": 12.0, "speaker": "char-7"}])
