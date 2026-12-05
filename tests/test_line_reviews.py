"""대사 검수 POST /games/{id}/lines/{line_id}/review (스펙 시트 13번)와 고친 문장(숏폼 자막)."""

from django.test import TestCase

from domain.common.models import Video, LineReview
from tests import bundles

LINES = [
    {"id": 1, "start_sec": 10.0, "end_sec": 12.0, "speaker": None, "language": "ko", "text": "캐리아 좋아요"},
    {"id": 2, "start_sec": 50.0, "end_sec": 52.0, "speaker": None, "language": "ko", "text": "티언 승리"},
]


def bundle_lines(data):
    from domain.common import bundle
    return bundle.lines(data)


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

    def test_lines_are_asr_originals_of_reviewed_bundle(self):
        """analyzer.json 은 검수를 적용한 결과 (12-06): 검수 화면 대사는 ASR 원래 값으로 (고친 문장·시간 → asr, 지운 대사 → header.review,
        사람이 추가한 대사는 DB 에서만)."""
        from domain.common import bundle

        data = asr([{**LINES[0], "text": "캐리아 좋아요 티언 승리", "end_sec": 52.0,
                     "asr": {"text": LINES[0]["text"], "from_sec": 10.0, "to_sec": 12.0}},
                    {"id": -3, "start_sec": 60.0, "end_sec": 61.0, "language": None, "text": "추가", "source": "human", "added_id": 3}])
        data["header"]["review"] = {"removed_lines": [{"id": 2, "from_sec": 50.0, "to_sec": 52.0, "language": "ko",
                                                       "text": LINES[1]["text"], "merged_into": 1}]}
        got = bundle.lines(data)
        self.assertEqual([(x["id"], x["text"], x["start_sec"], x["end_sec"]) for x in got],
                         [(1, LINES[0]["text"], 10.0, 12.0), (2, LINES[1]["text"], 50.0, 52.0)])

    def test_reads_fix_file_first(self):
        """원본 analyzer.json 은 그대로, 사람 검수 적용본 analyzer_fix.json(MinIO fix_key)이 있으면 그것을 읽는다."""
        import json
        import tempfile
        from pathlib import Path
        from domain.common import bundle

        orig, fix = asr(LINES), asr(LINES[:1])
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "analyzer.json").write_text(json.dumps(orig))
            only_orig = bundle.read(tmp)
            (Path(tmp) / "analyzer_fix.json").write_text(json.dumps(fix))
            with_fix = bundle.read(tmp)
        self.assertEqual((len(bundle.lines(only_orig)), len(bundle.lines(with_fix))), (2, 1))

        class Storage:
            def __init__(self, objs):
                self.objs = objs

            def get_json(self, key):
                return self.objs.get(key)
        src = bundle.StoredSource.__new__(bundle.StoredSource)
        src.storage = Storage({"a/analyzer.json": orig, "a/analyzer_fix.json": fix})
        src.manifest = {"bundle_key": "a/analyzer.json", "fix_key": "a/analyzer_fix.json"}
        self.assertEqual(src.json("analyzer"), fix)
        self.assertEqual(src.json(bundle.ORIGINAL), orig)
        src.manifest = {"bundle_key": "a/analyzer.json", "fix_key": None, "work_name": "ep"}  # 적용본이 없는 예전 실행
        with self.assertRaisesRegex(bundle.MissingFix, "rebuild_fix ep"):
            src.json("analyzer")

    def test_review_screen_reads_original_lines(self):
        """적용본(analyzer_fix.json)이 있으면 Video.original_lines 에 원본 대사(지운 대사의 화면 정보 포함)를 두고 4번이 그것을 쓴다."""
        import json
        import tempfile
        from pathlib import Path
        from domain.common.outputs import save_video

        orig = asr([{**LINES[0]}, {**LINES[1], "subtitle": {"text": "자막", "score": 0.9}}])
        fix = asr(LINES[:1])  # 적용본에서는 2번을 지움
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "analyzer.json").write_text(json.dumps(orig))
            (Path(tmp) / "analyzer_fix.json").write_text(json.dumps(fix))
            v = save_video(Path(tmp), "fixrun", "t", "ko", video_name="fixrun.mp4")
        self.assertEqual(len(bundle_lines(v.results)), 1)            # 숏폼 등은 적용본
        self.assertEqual([x["id"] for x in v.original_lines], [1, 2])  # 검수 화면은 원본
        got = {x["id"]: x for x in self.client.get(f"/games/{v.id}/lines").json()}
        self.assertEqual(got[2]["subtitle"], "자막")  # 지운 대사도 화면 자막이 남음

    def test_edit_and_mark(self):
        self.assertIsNone(self.lines()[1]["review"])
        r = self.post(1, {"text": " 케리아 좋아요 ", "verdict": "pass"}).json()
        self.assertEqual(r["review"]["text"], "케리아 좋아요")
        self.assertTrue(r["review"]["reviewed"])
        line = self.lines()[1]
        self.assertEqual(line["text"], "캐리아 좋아요")  # 원문은 그대로
        self.assertEqual(line["review"]["text"], "케리아 좋아요")
        # 판정만 지우면 고친 문장은 남는다
        self.assertFalse(self.post(1, {"verdict": None}).json()["review"]["reviewed"])
        self.assertEqual(self.lines()[1]["review"]["text"], "케리아 좋아요")
        # 원문과 같은 문장을 보내면 안 고친 것으로
        self.assertIsNone(self.post(1, {"text": "캐리아 좋아요"}).json()["review"]["text"])

    def test_verdict_pass_fail(self):
        """통과·불통 (12-04, 컷 검수와 같은 방식). 예전 O 는 통과로 읽고, reviewed 는 12-06 부터 받지 않는다."""
        r = self.post(1, {"verdict": "fail"}).json()["review"]
        self.assertEqual((r["verdict"], r["reviewed"]), ("fail", True))
        r = self.post(1, {"verdict": None}).json()["review"]
        self.assertEqual((r["verdict"], r["reviewed"]), (None, False))
        self.assertEqual(self.post(2, {"reviewed": True}).status_code, 400)  # 예전 O/X 는 안 받음 (보낸 칸 없음)
        self.post(2, {"verdict": "pass"})
        LineReview.objects.filter(line_id=2).update(verdict="")  # 12-04 전에 O 로 저장한 것
        self.assertEqual(self.lines()[2]["review"]["verdict"], "pass")
        self.assertEqual(self.post(1, {"verdict": "ok"}).status_code, 400)

    def test_errors(self):
        self.assertEqual(self.post(1, {}).status_code, 400)
        self.assertEqual(self.post(1, {"text": "  "}).status_code, 400)
        self.assertEqual(self.post(1, {"removed": "yes"}).status_code, 400)
        self.assertEqual(self.post(99, {"verdict": "pass"}).status_code, 404)
        self.assertEqual(self.client.post(f"/games/{self.v.id + 1}/lines/1/review", {"verdict": "pass"},
                                          content_type="application/json").status_code, 404)

    def test_asr_rerun_drops_stale_review(self):
        self.post(2, {"text": "티원 승리", "verdict": "pass"})
        self.v.results = asr([LINES[0], {**LINES[1], "text": "티원이 승리"}])
        self.v.save()
        self.assertIsNone(self.lines()[2]["review"])  # 원문이 바뀌어 쓰지 않음
        r = self.post(2, {"verdict": "pass"}).json()["review"]  # 다시 검수하면 새로 시작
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

    def test_added_goes_to_job_review(self):
        from domain.common.games import reviews
        from domain.drama.models import Cast

        Cast.objects.create(game=self.v, tmdb_person_id=7, actor="배우", role="역")
        a = self.post(self.url, {"start_sec": 30.0, "end_sec": 31.0, "text": "빠진 대사", "speaker": "char-7"}).json()
        self.assertEqual(reviews.job_review(self.v)["added"],
                         [{"added_id": a["added_id"], "start_sec": 30.0, "end_sec": 31.0, "text": "빠진 대사", "speaker": "char-7"}])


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
        b = self.post("2/review", {"removed": False}).json()["review"]  # 그냥 되살리면 합친 기록도 지움 (앞 대사는 그대로)
        self.assertEqual((b["removed"], b["merged_into"]), (False, None))
        self.assertEqual(self.lines()[1]["review"]["end_sec"], 52.0)

    def test_unmerge_restores_before(self):
        self.post("1/review", {"text": "케리아 좋아요", "end_sec": 13.0})  # 합치기 전에 사람이 끝을 고쳐 둠
        self.post("1/merge")
        r = self.post("2/unmerge")
        self.assertEqual(r.status_code, 200)
        a, b = r.json()["line"]["review"], r.json()["merged"]["review"]
        self.assertEqual((a["text"], a["end_sec"], a["speaker"]), ("케리아 좋아요", 13.0, None))
        self.assertEqual((b["removed"], b["merged_into"]), (False, None))
        self.assertEqual(self.post("2/unmerge").status_code, 400)  # 이미 풂
        self.assertEqual(self.post("1/unmerge").status_code, 400)  # 합쳐진 대사가 아님
        self.assertEqual(self.post("9/unmerge").status_code, 404)

    def test_unmerge_keeps_later_edits(self):
        self.post("1/merge")
        self.post("1/review", {"text": "고친 문장"})  # 합친 뒤 문장을 또 고침
        a = self.post("2/unmerge").json()["line"]["review"]
        self.assertEqual((a["text"], a["end_sec"]), ("고친 문장", None))  # 문장은 그대로, 늘린 끝만 되돌림

    def test_unmerge_takes_back_speaker(self):
        from domain.drama.models import Cast

        Cast.objects.create(game=self.v, tmdb_person_id=7, actor="가", role="가")
        self.post("2/review", {"speaker": "char-7"})
        self.post("1/merge")
        self.assertIsNone(self.post("2/unmerge").json()["line"]["review"]["speaker"])

    def test_unmerge_later_first(self):
        self.v.results = asr(LINES + [{"id": 3, "start_sec": 60.0, "end_sec": 61.0, "speaker": None, "language": "ko", "text": "셋"}])
        self.v.save()
        self.post("1/merge")
        self.post("1/merge")  # 1 ← 2 ← 3
        self.assertEqual(self.post("2/unmerge").status_code, 400)  # 3 부터
        self.assertEqual(self.post("3/unmerge").json()["line"]["review"]["text"], "캐리아 좋아요 티언 승리")
        a = self.post("2/unmerge").json()["line"]["review"]
        self.assertEqual((a["text"], a["end_sec"]), (None, None))  # 처음 그대로

    def test_unmerge_chain_refused(self):
        self.v.results = asr(LINES + [{"id": 3, "start_sec": 60.0, "end_sec": 61.0, "speaker": None, "language": "ko", "text": "셋"}])
        self.v.save()
        self.post("2/merge")  # 2 ← 3
        self.post("1/merge")  # 1 ← 2
        r = self.post("3/unmerge")
        self.assertEqual(r.status_code, 400)  # 바깥 1 ← 2 부터
        self.assertIn("0:50", r.json()["error"])
        self.assertEqual(self.post("2/unmerge").status_code, 200)
        self.assertEqual(self.post("3/unmerge").json()["line"]["review"]["text"], None)

    def test_unmerge_same_start_uses_merge_order(self):
        self.v.results = asr(LINES + [{"id": 3, "start_sec": 50.0, "end_sec": 51.0, "speaker": None, "language": "ko", "text": "셋"}])
        self.v.save()
        self.post("1/merge")  # 1 ← 2 (같은 시작이면 id 순)
        self.post("1/merge")  # 1 ← 3
        self.assertEqual(self.post("2/unmerge").status_code, 400)
        self.assertEqual(self.post("3/unmerge").status_code, 200)

    def test_unmerge_front_gone(self):
        self.post("1/merge")
        self.v.results = asr([LINES[1]])  # asr 를 다시 돌려 1번이 없어짐
        self.v.save()
        r = self.post("2/unmerge").json()
        self.assertIsNone(r["line"])
        self.assertFalse(r["merged"]["review"]["removed"])

    def test_unmerge_follows_merge_order(self):
        self.v.results = asr(LINES + [{"id": 3, "start_sec": 30.0, "end_sec": 31.0, "speaker": None, "language": "ko", "text": "셋"}])
        self.v.save()
        self.post("3/review", {"removed": True})  # 3 을 그냥 지움
        self.post("1/merge")  # 1 ← 2
        self.post("3/review", {"removed": False})
        self.post("1/merge")  # 1 ← 3 (시작은 3 이 2 보다 앞이지만 나중에 합침)
        r = self.post("2/unmerge")
        self.assertEqual(r.status_code, 400)
        self.assertIn("0:30", r.json()["error"])
        self.assertEqual(self.post("3/unmerge").json()["line"]["review"]["text"], "캐리아 좋아요 티언 승리")
        self.assertIsNone(self.post("2/unmerge").json()["line"]["review"]["text"])

    def test_unmerge_never_leaves_end_before_start(self):
        self.post("1/merge")  # 1 은 10~52
        self.post("1/review", {"start_sec": 30.0})  # 합친 뒤 시작을 ASR 끝(12) 뒤로
        a = self.post("2/unmerge").json()["line"]["review"]
        self.assertEqual((a["start_sec"], a["end_sec"]), (30.0, 52.0))  # ASR 끝 12 로 돌리면 끝 < 시작이라 합친 뒤 끝 그대로

    def test_reviewed_rejected_even_with_other_field(self):
        self.assertEqual(self.post("1/review", {"text": "x", "reviewed": True}).status_code, 400)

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

    def test_job_review_lines(self):
        """분석 요청 context.review: 고친 시간 · 지움 · 합침 · 말한 사람을 ASR 원문과 같이 넘긴다. 판정만 한 대사는 뺀다."""
        from domain.common.games import reviews
        from domain.drama.models import Cast

        Cast.objects.create(game=self.v, tmdb_person_id=7, actor="배우", role="역")
        self.post("1/review", {"speaker": "char-7", "start_sec": 9.0})
        self.post("2/review", {"verdict": "pass"})
        self.post("1/merge")
        rv = reviews.job_review(self.v)["lines"]
        self.assertEqual([(x["line_id"], x["asr_text"], x["start_sec"], x["removed"], x["merged_into"], x["speaker"]) for x in rv],
                         [(1, LINES[0]["text"], 9.0, False, None, "char-7"), (2, LINES[1]["text"], None, True, 1, None)])
        self.assertEqual(rv[0]["end_sec"], 52.0)  # 합친 끝
