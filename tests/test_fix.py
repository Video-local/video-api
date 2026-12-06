"""검수 적용본(analyzer_fix.json)을 지금 검수로 맞추기 (domain/common/games/fix.py, 12-06).

검수를 고치면 analyzer POST /bundles 로 적용본만 다시 만들고(분석은 안 돌림) api 는 그것을 다시 읽어 저장한다.
analyzer 는 부르지 않는다 (가짜)."""

import json
import tempfile
from io import StringIO
from pathlib import Path
from unittest import mock

from django.core.management import call_command
from django.test import TestCase

from core.exceptions import ApiError
from domain.common.games import analyzer, fix, jobs, reviews
from domain.common.models import Video
from tests import bundles

LINES = [{"id": 1, "start_sec": 10.0, "end_sec": 12.0, "language": "ko", "text": "캐리아 좋아요"},
         {"id": 2, "start_sec": 50.0, "end_sec": 52.0, "language": "ko", "text": "티언 승리"}]


class FixTest(TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.folder = Path(self.tmp.name)
        self.write(bundles.lol(lines=LINES), bundles.lol(lines=LINES))
        self.v = Video.objects.create(title="t", work_name="g1", video_name="g1.mp4", analyze_status="done",
                                      results=bundles.lol(lines=LINES))

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, orig, fixed):
        (self.folder / "analyzer.json").write_text(json.dumps(orig))
        (self.folder / "analyzer_fix.json").write_text(json.dumps(fixed))

    def rebuilt(self, *a, **kw):
        """가짜 analyzer: 적용본에서 1번 대사 문장을 고친 결과를 쓴다."""
        self.write(bundles.lol(lines=LINES), bundles.lol(lines=[{**LINES[0], "text": "케리아 좋아요"}, LINES[1]]))
        return {"work_name": "g1", "genre": "lol", "fix_key": "x", "scene_index": True}

    def patched(self):
        return (mock.patch.object(analyzer, "rebuild_bundle", side_effect=self.rebuilt),
                mock.patch("domain.common.outputs.stored", return_value=self.folder))

    def review(self, body):
        return self.client.post(f"/games/{self.v.id}/lines/1/review", body, content_type="application/json")

    def test_rebuild_after_edit(self):
        self.review({"text": "케리아 좋아요"})
        p1, p2 = self.patched()
        with p1 as call, p2:
            self.assertTrue(fix.rebuild(self.v))
            again = fix.rebuild(self.v)  # 검수가 그대로면 부르지 않는다
        self.v.refresh_from_db()
        self.assertFalse(again)
        self.assertEqual(call.call_count, 1)
        self.assertEqual(call.call_args.args, ("g1", reviews.job_review(self.v)))
        self.assertEqual(self.v.results["segments"][0]["children"][0]["fields"]["lines"][0]["text"], "케리아 좋아요")
        self.assertEqual([x["text"] for x in self.v.original_lines], ["캐리아 좋아요", "티언 승리"])  # 검수 화면은 원본
        self.assertFalse(fix.stale(self.v))

    def test_verdict_only_does_not_call(self):
        """판정(통과·불통)은 analyzer 에 보내는 검수가 아니라 다시 만들지 않는다."""
        self.v.fix_review = fix.review_hash(reviews.job_review(self.v))
        self.v.save()
        self.review({"verdict": "pass"})
        with mock.patch.object(analyzer, "rebuild_bundle") as call:
            self.assertFalse(fix.rebuild(self.v))
        call.assert_not_called()

    def test_keeps_status_and_skips_running(self):
        self.review({"text": "케리아 좋아요"})
        Video.objects.filter(pk=self.v.pk).update(analyze_status="failed", error="이전 실패")
        p1, p2 = self.patched()
        with p1, p2:
            fix.rebuild(self.v)
        self.v.refresh_from_db()
        self.assertEqual((self.v.analyze_status, self.v.error), ("failed", "이전 실패"))  # 상태는 그대로
        self.review({"text": "다른 문장"})
        Video.objects.filter(pk=self.v.pk).update(analyze_status="running")
        with mock.patch.object(analyzer, "rebuild_bundle") as call:
            self.assertFalse(fix.rebuild(self.v))  # 분석 중: 끝나면 jobs._finish 가 다시 맞춘다
        call.assert_not_called()

    def test_edits_schedule(self):
        """검수를 저장하는 엔드포인트(13 · 19~22 · 26~30번)는 커밋 뒤 다시 만들기를 건다."""
        with mock.patch.object(fix, "schedule") as schedule:
            self.review({"text": "케리아 좋아요"})
            self.client.post(f"/games/{self.v.id}/lines", {"start_sec": 60.0, "text": "추가"}, content_type="application/json")
            self.client.post(f"/games/{self.v.id}/lines/1/merge", {}, content_type="application/json")
        self.assertEqual(schedule.call_count, 3)

    def test_schedule_runs_after_commit(self):
        with mock.patch.object(fix, "AUTO", True), mock.patch.object(fix, "_kick") as kick, \
             self.captureOnCommitCallbacks(execute=True):
            self.review({"text": "케리아 좋아요"})
        kick.assert_called_once_with(self.v.pk)

    def test_worker_runs_again_for_later_edit(self):
        """만드는 중에 또 고치면 끝나고 한 번 더 (마지막 검수로)."""
        calls = []

        def rebuild(v):
            calls.append(v.pk)
            if len(calls) == 1:
                fix._kick(v.pk)  # 만드는 중에 들어온 고치기
        with mock.patch.object(fix, "rebuild", side_effect=rebuild), mock.patch.object(fix, "close_old_connections"):
            fix._running.add(self.v.pk)
            fix._worker(self.v.pk)
        self.assertEqual(calls, [self.v.pk, self.v.pk])
        self.assertNotIn(self.v.pk, fix._running)

    def test_job_finish_schedules(self):
        """분석이 끝나면 적용본은 작업을 시작할 때의 검수 → fix_review 를 비우고 다시 맞춘다."""
        self.v.analyze_status, self.v.job_id, self.v.fix_review = "running", "j1", "old"
        self.v.save()
        with mock.patch.object(analyzer, "get_job", return_value={"status": "succeeded"}), \
             mock.patch.object(jobs, "stored", return_value=self.folder), mock.patch.object(fix, "schedule") as schedule:
            jobs.refresh(self.v)
        self.v.refresh_from_db()
        self.assertEqual((self.v.analyze_status, self.v.fix_review), ("done", ""))
        schedule.assert_called_once()

    def test_command(self):
        self.review({"text": "케리아 좋아요"})
        p1, p2 = self.patched()
        out = StringIO()
        with p1, p2:
            call_command("rebuild_fix", stdout=out)
            call_command("rebuild_fix", stdout=out)
        self.assertEqual(out.getvalue().splitlines(), ["g1: 다시 만듦", "g1: 할 일 없음 (같거나 분석 중)"])
        with mock.patch.object(analyzer, "rebuild_bundle", side_effect=ApiError("분석한 결과가 없습니다", 404)):
            with self.assertRaises(Exception):
                call_command("rebuild_fix", "g1", stdout=StringIO(), stderr=StringIO())
