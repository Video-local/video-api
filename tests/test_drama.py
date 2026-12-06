"""드라마 등장인물 /games/{id}/characters 와 출연진 옮기기 (analyzer 결과 옆 파일 show.json → Cast, faces.json → Face, TMDB 는 analyzer 가 부른다)."""
import tempfile
from unittest import mock
from pathlib import Path

from django.test import TestCase

from domain.common.models import Video
from domain.common.outputs import save_video
from domain.drama.cast import sync_cast
from domain.drama.models import Cast, DramaEpisode
from tests import bundles

CAST = [{"tmdb_person_id": 1, "actor": "배우1", "role": "주인공", "photo_url": None, "order": 0},
        {"tmdb_person_id": 2, "actor": "배우2", "role": "조연", "photo_url": "http://img/2.jpg", "order": 1}]
SHOW = {"query": "작품", "episode": 1, "tmdb_id": 9, "name": "작품"}
HEADER = {"show": SHOW, "cast": CAST}
# faces.json: 배우를 맞춘 사람만 (못 맞춘 단역은 analyzer 가 넣지 않는다)
CHARS = [{"id": "char-1", "tmdb_person_id": 1, "actor": "배우1", "role": "주인공", "score": 0.9, "scene_count": 5, "thumb_url": None},
         {"id": "char-2", "tmdb_person_id": 2, "actor": "배우2", "role": "조연", "score": 0.42, "scene_count": 3, "thumb_url": None},  # 0.4~0.45 확인 필요
         {"id": "char-3", "tmdb_person_id": 3, "actor": "배우3", "role": "", "score": 0.3, "scene_count": 1, "thumb_url": None}]  # 확인 기준 아래 → 버림


def write(tmp: str, **kw) -> Path:
    return bundles.write_drama(Path(tmp), **kw)


class CharactersTest(TestCase):
    def setUp(self):
        self.v = Video.objects.create(title="작품 1화", work_name="d1", genre="drama")
        DramaEpisode.objects.create(video=self.v, episode=1, tmdb_query="작품")
        with tempfile.TemporaryDirectory() as tmp:  # analyzer 결과 저장 (header → Cast)
            save_video(write(tmp, show=SHOW, cast=CAST, characters=CHARS), "d1", "작품 1화", "ko")
        self.v.refresh_from_db()

    def test_list_and_states(self):
        r = self.client.get(f"/games/{self.v.id}/characters").json()
        self.assertEqual(r["tmdb"], {"id": 9, "name": "작품", "query": "작품"})
        self.assertEqual([(c["actor"], c["photo_url"]) for c in r["cast"]], [("배우1", None), ("배우2", "http://img/2.jpg")])
        self.assertEqual([f["state"] for f in r["faces"]], ["auto", "check"])  # 확인 기준 아래인 char-3 은 빠진다
        self.assertEqual(r["faces"][0]["cast"]["actor"], "배우1")
        self.assertFalse(hasattr(self.v, "lol") and self.v.lol.pk)  # 드라마 header 는 LoL 경기 정보로 안 들어감

    def test_review(self):
        r = self.client.get(f"/games/{self.v.id}/characters").json()
        cast1 = r["cast"][0]["id"]
        ok = self.client.post(f"/games/{self.v.id}/characters/char-2", {"cast_id": cast1}, content_type="application/json")
        self.assertEqual(ok.json()["state"], "fixed")
        self.assertEqual(ok.json()["cast"]["actor"], "배우1")
        self.assertEqual(self.client.post(f"/games/{self.v.id}/characters/char-3", {}, content_type="application/json").status_code, 404)
        bad = self.client.post(f"/games/{self.v.id}/characters/char-9", {}, content_type="application/json")
        self.assertEqual(bad.status_code, 404)
        abc = self.client.post(f"/games/{self.v.id}/characters/char-1", {"cast_id": "abc"}, content_type="application/json")
        self.assertEqual(abc.status_code, 400)

    def test_review_goes_to_fix(self):
        """다른 배우로 고친 얼굴만 검수 묶음 faces 로 analyzer 에 (같은 배우로 확정은 뺌), 고치면 적용본을 다시 만든다 (12-06)."""
        from unittest import mock

        from domain.common.games import fix, reviews
        r = self.client.get(f"/games/{self.v.id}/characters").json()
        cast1 = r["cast"][0]["id"]
        with mock.patch.object(fix, "schedule") as schedule:
            self.client.post(f"/games/{self.v.id}/characters/char-1", {}, content_type="application/json")  # 같은 배우로 확정
            self.client.post(f"/games/{self.v.id}/characters/char-2", {"cast_id": cast1}, content_type="application/json")
        self.assertEqual(schedule.call_count, 2)
        self.assertEqual(reviews.job_review(self.v)["faces"], [{"face_id": "char-2", "person_id": 1, "removed": []}])
        faces = self.client.get(f"/games/{self.v.id}/characters").json()["faces"]
        self.assertEqual([f["cast"]["char_id"] for f in faces], ["char-1", "char-1"])  # 장면은 고친 배우(char-1) 기준으로 찾는다

    def test_remove_face_from_cut(self):
        """31번: 얼굴이 없는 컷에 잡힌 얼굴을 그 컷 구간에서 빼고(검수 묶음 faces removed) 되살린다. 바뀔 때만 적용본을 다시 만든다."""
        from unittest import mock

        from domain.common.games import fix, reviews
        url = f"/games/{self.v.id}/characters/char-1/cuts"
        post = lambda body: self.client.post(url, body, content_type="application/json")
        with mock.patch.object(fix, "schedule") as schedule:
            self.assertEqual(post({"start_sec": 10, "end_sec": 14.5}).json(), {"id": "char-1", "removed_cuts": [[10.0, 14.5]]})
            post({"start_sec": 10, "end_sec": 14.5})  # 이미 뺀 구간: 그대로
            post({"start_sec": 0, "end_sec": 3})
        self.assertEqual(schedule.call_count, 2)
        self.assertEqual(reviews.job_review(self.v)["faces"], [{"face_id": "char-1", "person_id": None, "removed": [[0.0, 3.0], [10.0, 14.5]]}])
        faces = self.client.get(f"/games/{self.v.id}/characters").json()["faces"]
        self.assertEqual(faces[0]["removed_cuts"], [[0.0, 3.0], [10.0, 14.5]])
        post({"start_sec": 0, "end_sec": 3, "removed": False})
        post({"start_sec": 10, "end_sec": 14.5, "removed": False})
        self.assertEqual(reviews.job_review(self.v)["faces"], [])
        self.assertEqual(post({"start_sec": 5, "end_sec": 5}).status_code, 400)
        self.assertEqual(post({"start_sec": "a", "end_sec": 5}).status_code, 400)
        self.assertEqual(self.client.post(f"/games/{self.v.id}/characters/char-9/cuts", {"start_sec": 0, "end_sec": 1},
                                          content_type="application/json").status_code, 404)

    def test_no_faces_yet(self):
        self.v.results, self.v.run_log = {}, []
        self.v.save()
        self.assertEqual(self.client.get(f"/games/{self.v.id}/characters").status_code, 404)

    def test_rerun_characters_resets_faces(self):
        self.client.get(f"/games/{self.v.id}/characters")
        self.assertEqual(self.v.faces.count(), 2)
        with tempfile.TemporaryDirectory() as tmp:
            save_video(write(tmp, show=SHOW, cast=CAST, characters=CHARS[:1]), "d1", "작품 1화", "ko")
        self.assertEqual(self.v.faces.count(), 0)  # 결과가 바뀌면 다시 만든다
        self.assertEqual(len(self.client.get(f"/games/{self.v.id}/characters").json()["faces"]), 1)

    def test_old_folder_keeps_faces_and_highlights(self):
        """옆 파일이 없는 폴더(옛 결과·일찍 실패한 작업)를 다시 저장해도 얼굴 매칭(사람이 고친 것)·추천 장면을 지우지 않는다 (코드 리뷰 12-02)."""
        self.client.get(f"/games/{self.v.id}/characters")
        face = self.v.faces.get(face_id="char-2")
        face.state = "fixed"
        face.save()
        before = DramaEpisode.objects.get(video=self.v).faces
        with tempfile.TemporaryDirectory() as tmp:
            save_video(bundles.write(Path(tmp), bundles.drama(version="3.4.0")), "d1", "작품 1화", "ko")  # analyzer.json 만
        self.assertEqual(self.v.faces.get(face_id="char-2").state, "fixed")
        self.assertEqual(DramaEpisode.objects.get(video=self.v).faces, before)
        self.assertEqual(Cast.objects.filter(game=self.v).count(), 2)

    def test_appearances(self):
        """인물별 등장 구간: 얼굴이 나온 장면을 4초 안이면 잇고(사이 반응 숏 포함), 2초 아래는 버린다."""
        from domain.drama.appearances import appearances
        cut = lambda a, b, who: {"type": "cut", "children": [], "fields": {"from_sec": a, "to_sec": b,
                                                                           "characters": [{"id": c, "name": None} for c in who]}}
        data = bundles.drama(lines=[{"id": 1, "start_sec": 1.0, "end_sec": 2.0, "text": "안녕"},
                                    {"id": 2, "start_sec": 7.0, "end_sec": 8.0, "text": "응"}])
        data["segments"] = [cut(0, 5, ["char-1"]), cut(5, 8, ["char-2"]), cut(8, 12, ["char-1"]),   # 사이 3초 → 이음
                            cut(12, 30, []), cut(30, 31, ["char-1"]),                             # 1초 → 버림
                            cut(31, 40, ["char-2"])]
        data["segments"][0]["children"] = [{"id": "line-1", "type": "line", "fields": {"from_sec": 1.0, "to_sec": 2.0, "text": "안녕",
                                                                                         "speaker": {"id": "char-1", "source": "face", "score": 1.0}}}]
        data["segments"][1]["children"] = [{"id": "line-2", "type": "line", "fields": {"from_sec": 7.0, "to_sec": 8.0, "text": "응"}}]
        got = appearances(data)
        self.assertEqual(got["char-1"], [{"start_sec": 0, "end_sec": 12, "lines": 2, "speaks": 1, "text": "안녕"}])
        self.assertEqual([(s["start_sec"], s["end_sec"]) for s in got["char-2"]], [(5, 8), (31, 40)])
        r = self.client.get(f"/games/{self.v.id}/characters").json()
        self.assertIn("scenes", r["faces"][0])

    def test_appearances_use_reviewed_lines(self):
        """등장 구간 대사는 검수 적용본 그대로: 고친 문장, 지운 대사는 안 셈, 사람이 추가한 대사는 셈 (ASR 원래 값으로 되돌리지 않는다)."""
        from domain.drama.appearances import appearances
        data = bundles.drama(lines=[], duration=10.0)
        data["segments"][0]["fields"]["characters"] = [{"id": "char-1", "name": None}]
        data["segments"][0]["children"] = [
            {"id": "line-1", "type": "line", "fields": {"from_sec": 1.0, "to_sec": 2.0, "text": "고친 문장",
                                                        "asr": {"text": "원래 문장", "from_sec": 1.0, "to_sec": 2.0}}},
            {"id": "added-3", "type": "line", "fields": {"from_sec": 4.0, "to_sec": 5.0, "text": "추가", "source": "human", "added_id": 3,
                                                         "speaker": {"id": "char-1", "source": "human", "score": 1.0}}}]
        data["header"]["review"] = {"removed_lines": [{"id": "line-2", "from_sec": 3.0, "to_sec": 3.5, "text": "지운 대사"}]}
        got = appearances(data)["char-1"]
        self.assertEqual(got, [{"start_sec": 0.0, "end_sec": 10.0, "lines": 2, "speaks": 1, "text": "고친 문장"}])

    def test_face_thumbs_go_to_storage(self):
        """장면별 얼굴 썸네일: analyzer 가 MinIO raw/<이름>/<실행>/faces/ 에 올려 둔 것의 key 를 DB 에, 23번은 공개 URL (12-04)."""
        from domain.common import bundle, outputs

        class Stored(bundle.LocalSource):  # MinIO 대신 폴더, 썸네일 key 는 StoredSource 와 같은 모양
            def face_key(self, thumb_path):
                return f"raw/d9/{thumb_path}"

        chars = [{"id": "char-1", "tmdb_person_id": 1, "actor": "배우1", "role": "주인공", "score": 0.6,
                  "samples": [{"t": 5.0, "cut_id": "cut-1", "thumb_path": "faces/F1/5.0.jpg"}]}]
        with tempfile.TemporaryDirectory() as tmp:
            v = outputs.save_video(Stored(write(tmp, show=SHOW, cast=CAST, characters=chars)), "d9", "작품 9화", "ko", genre="drama")
        self.assertEqual(v.drama.faces[0]["samples"][0]["thumb_key"], "raw/d9/faces/F1/5.0.jpg")
        with self.settings(S3_PUBLIC_ENDPOINT_URL="http://s3", S3_BUCKET="vod"):
            body = self.client.get(f"/games/{v.id}/characters").json()
        self.assertEqual(body["faces"][0]["samples"][0]["thumb_url"], "http://s3/vod/raw/d9/faces/F1/5.0.jpg")
        # 대표 얼굴: Face 를 처음 만들 때 저장한 옛 주소(faces/<영상>/…, 지운 파일)가 남아 있어도 지금 key 로 준다
        v.drama.faces[0]["thumb_key"] = "raw/d9/faces/F1/best.jpg"
        v.drama.save()
        v.faces.update(thumb_url="http://s3/vod/faces/d9/F1/best.jpg")
        v.drama.faces[0]["samples"][0]["thumb_key"] = "faces/d9/F1/5.0.jpg"  # 옛 key 는 500 이 아니라 사진 없음
        v.drama.save()
        with self.settings(S3_PUBLIC_ENDPOINT_URL="http://s3", S3_BUCKET="vod"):
            body = self.client.get(f"/games/{v.id}/characters").json()
        self.assertEqual(body["faces"][0]["thumb_url"], "http://s3/vod/raw/d9/faces/F1/best.jpg")
        self.assertIsNone(body["faces"][0]["samples"][0]["thumb_url"])

    def test_human_speaker_label(self):
        """대사 검수에서 사람이 말한 사람을 정하면 저장하고, 분석을 돌릴 때 context.review 대사 검수로 넘긴다 (12-06)."""
        v = bundles.save_drama("d3", "작품 3화", lines=[{"id": 1, "start_sec": 1.0, "end_sec": 2.0, "text": "안녕"}],
                               show=SHOW, cast=[{"tmdb_person_id": 7, "actor": "배우", "role": "스즈키"}], video={"video_name": "d3.mp4"})
        ok = self.client.post(f"/games/{v.id}/lines/1/review", {"speaker": "char-7"}, content_type="application/json")
        self.assertEqual(ok.json()["review"]["speaker"], "char-7")
        bad = self.client.post(f"/games/{v.id}/lines/1/review", {"speaker": "char-99"}, content_type="application/json")
        self.assertEqual(bad.status_code, 400)  # 이 영상 출연진이 아님
        with mock.patch("domain.common.sources.list_videos", return_value=[{"name": "d3.mp4", "selectable": True}]), \
             mock.patch("domain.common.games.analyzer.start_job", return_value={"status": "running"}) as start:
            self.client.post(f"/games/{v.id}/analyze", {"stages": ["voice"]}, content_type="application/json")
        self.assertEqual(start.call_args.args[4]["review"]["lines"],
                         [{"line_id": 1, "asr_text": "안녕", "text": None, "start_sec": None, "end_sec": None, "removed": False,
                           "merged_into": None, "speaker": "char-7"}])
        cleared = self.client.post(f"/games/{v.id}/lines/1/review", {"speaker": ""}, content_type="application/json")
        self.assertIsNone(cleared.json()["review"]["speaker"])

    def test_lines_show_speaker(self):
        """드라마 대사의 화면 정보: 말한 사람·화면 인물 이름 (다시 분석하지 않고 analyzer.json 에 있는 칸)."""
        v = bundles.save_drama(
            "d2", "작품 2화",
            lines=[{"id": 1, "start_sec": 1.0, "end_sec": 2.0, "text": "안녕", "speaker": {"id": "char-7", "source": "voice", "score": 0.8},
                    "on_screen": ["char-7", "char-9"], "voice_group": "voice-02", "subtitle": {"text": "안녕하세요", "score": 0.9}},
                   {"id": 2, "start_sec": 3.0, "end_sec": 4.0, "text": "응"}],
            show=SHOW, cast=[{"tmdb_person_id": 7, "actor": "배우", "role": "주인공"}])  # 이름은 DB 출연진에서
        lines = self.client.get(f"/games/{v.id}/lines").json()
        self.assertEqual(lines[0]["subtitle"], "안녕하세요")
        self.assertEqual(lines[0]["screen"], {"speaker": {"id": "char-7", "role": "주인공", "actor": "배우"}, "speaker_score": 0.8,
                                              "speaker_source": "voice", "voice_group": "voice-02",
                                              "on_screen": [{"id": "char-7", "role": "주인공", "actor": "배우"},
                                                            {"id": "char-9", "role": None, "actor": None}]})
        self.assertEqual(lines[1]["screen"], {"speaker": None, "speaker_score": None, "speaker_source": None, "voice_group": None,
                                              "on_screen": []})

    def test_not_drama(self):
        lol = Video.objects.create(title="lol", work_name="l1")
        self.assertEqual(self.client.get(f"/games/{lol.id}/characters").status_code, 400)


class HeaderByGenreTest(TestCase):
    """header 결과는 영상 장르에 맞을 때만 옮긴다 (코드 리뷰 3번: 장르를 바꿔 다시 올렸는데 예전 header 가 남은 경우)."""

    def test_lol_video_ignores_drama_header(self):
        v = Video.objects.create(title="lol", work_name="l1", genre="lol")
        with tempfile.TemporaryDirectory() as tmp:
            save_video(write(tmp, show=SHOW, cast=CAST), "l1", "lol", "ko")
        self.assertEqual(Cast.objects.filter(game=v).count(), 0)
        self.assertFalse(DramaEpisode.objects.filter(video=v).exists())
        self.assertFalse(hasattr(Video.objects.get(pk=v.pk), "lol"))  # LoL 경기 정보로도 안 넣음

    def test_drama_video_ignores_lol_header(self):
        v = Video.objects.create(title="d", work_name="d2", genre="drama")
        with tempfile.TemporaryDirectory() as tmp:
            save_video(bundles.write(Path(tmp), bundles.lol(context={"match": {"name": "LCK"}, "players": []})), "d2", "d", "ko")
        self.assertFalse(hasattr(Video.objects.get(pk=v.pk), "lol"))


class DramaImportWithMatchTest(TestCase):
    def test_no_lol_row_for_drama(self):
        """드라마 결과를 import_outputs --match 로 넣어도 LoL 경기 정보 행은 생기지 않는다 (코드 리뷰 12-02)."""
        from domain.esport.models import LolGame
        with tempfile.TemporaryDirectory() as tmp:
            v = save_video(write(tmp, show=SHOW, cast=CAST), "d7", "작품 7화", "ko", lol={"opgg_match": 1, "set_number": 1})
        self.assertEqual(v.genre, "drama")
        self.assertFalse(LolGame.objects.filter(video=v).exists())


class SyncCastTest(TestCase):
    def setUp(self):
        self.v = bundles.save_drama("d1", "작품 1화", characters=CHARS)
        sync_cast(self.v, HEADER)
        self.client.get(f"/games/{self.v.id}/characters")  # Face 만들기

    def test_same_show_keeps_face_links(self):
        new_cast = [{**CAST[0], "role": "주인공 (고침)"}, {"tmdb_person_id": 3, "actor": "배우3", "role": "", "order": 2}]
        sync_cast(self.v, {**HEADER, "cast": new_cast})
        self.assertEqual([(c.tmdb_person_id, c.role) for c in Cast.objects.filter(game=self.v)],
                         [(1, "주인공 (고침)"), (3, "")])  # 배우 2 는 빠짐
        self.assertEqual(self.v.faces.get(face_id="char-1").cast.tmdb_person_id, 1)  # 그대로인 배우의 얼굴 매칭은 남음

    def test_new_show_resets(self):
        sync_cast(self.v, {**HEADER, "show": {**HEADER["show"], "tmdb_id": 10, "name": "다른 작품"}})
        self.assertEqual(self.v.faces.count(), 0)
        self.assertEqual(DramaEpisode.objects.get(video=self.v).tmdb["name"], "다른 작품")

    def test_error_keeps_previous(self):
        sync_cast(self.v, {"show": {}, "cast": []})  # analyzer 가 TMDB 를 못 쓰면 show 가 비어 있다
        self.assertEqual(Cast.objects.filter(game=self.v).count(), 2)


class HighlightsTest(TestCase):
    """14번 /events 드라마: highlights.json → DramaEpisode.highlights → 추천 장면 (events 는 빈 목록)."""

    def test_scenes(self):
        hl = [{"id": "hl-2", "rank": 2, "start_sec": 50.0, "end_sec": 80.0, "duration_sec": 30.0, "line_ids": ["line-005", "added-003"],
               "cuts": ["cut-007"], "characters": [], "title": "둘째", "titles": ["둘째"], "reason": "r2", "source": "llm", "warnings": []},
              {"id": "hl-1", "rank": 1, "start_sec": 0.0, "end_sec": 20.0, "duration_sec": 20.0, "line_ids": ["line-001", "line-003"],
               "cuts": ["cut-001", "cut-002"], "characters": ["char-1", "char-9"], "title": "첫 만남", "titles": ["첫 만남", "인사"],
               "reason": "r1", "source": "llm+fixed", "warnings": ["버린 제목: ..."]}]
        v = bundles.save_drama("d3", show=SHOW, cast=CAST, characters=CHARS, highlights=hl)
        body = self.client.get(f"/games/{v.id}/events").json()
        self.assertEqual(body["events"], [])
        s1 = body["scenes"][0]
        self.assertEqual((s1["id"], s1["title"], s1["clip"], s1["events"]), ("hl-1", "첫 만남", {"start_sec": 0.0, "end_sec": 20.0}, []))
        self.assertEqual((s1["line_ids"], s1["added_ids"]), ([1, 3], [None, None]))  # 대사 검수와 같은 정수 번호
        s2 = body["scenes"][1]
        self.assertEqual((s2["line_ids"], s2["added_ids"]), ([5, None], [None, 3]))  # 사람이 추가한 대사는 ASR 3번이 아님
        self.assertEqual(s1["characters"], [{"id": "char-1", "actor": "배우1", "role": "주인공"}])  # 모르는 char-9 는 빠짐
        self.assertEqual([s["rank"] for s in body["scenes"]], [1, 2])

    def test_not_run_yet(self):
        v = bundles.save_drama("d4", lines=[])
        r = self.client.get(f"/games/{v.id}/events")
        self.assertEqual((r.status_code, r.json()), (404, {"error": "추천 장면 결과가 없습니다"}))


class FailedStageTest(TestCase):
    """run.json 실패한 단계: 2번 단계 상태 failed + 이유, 드라마 추천 장면은 이유를 담아 502."""

    def test_failed_highlights(self):
        v = bundles.save_drama("d5", lines=[], failed={"highlights": "GEMINI_API_KEY 가 없어 LLM 을 부르지 않음"})
        st = {s["stage"]: s for s in self.client.get(f"/games/{v.id}").json()["stages"]}
        self.assertEqual((st["highlights"]["status"], st["highlights"]["error"]), ("failed", "GEMINI_API_KEY 가 없어 LLM 을 부르지 않음"))
        self.assertEqual(st["asr"]["status"], "done")
        r = self.client.get(f"/games/{v.id}/events")
        self.assertEqual(r.status_code, 502)
        self.assertIn("GEMINI_API_KEY", r.json()["error"])


class ImportGenreTest(TestCase):
    """analyzer.json 으로 처음 저장하는 영상은 analyzer.json 장르를 따른다 (코드 리뷰: 드라마가 lol 로 저장되던 것)."""

    def test_new_drama_video(self):
        with tempfile.TemporaryDirectory() as tmp:
            v = save_video(write(tmp, show=SHOW, cast=CAST, characters=CHARS), "new_drama", "작품 1화", "ko")
        self.assertEqual(v.genre, "drama")
        self.assertEqual(Cast.objects.filter(game=v).count(), 2)
        with tempfile.TemporaryDirectory() as tmp:  # 이미 있는 영상은 원래 장르 그대로
            v2 = save_video(bundles.write(Path(tmp), bundles.lol()), "new_drama", "작품 1화", "ko")
        self.assertEqual(v2.genre, "drama")
