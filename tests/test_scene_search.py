"""장면 검색 18번: 문장 → 조건(LLM, 가짜) → 코드가 거름 → 남은 부분만 LLM 이 고름."""
from unittest import mock

from django.core.cache import cache
from django.test import TestCase

from core.exceptions import ApiError
from domain.common.models import Video
from domain.drama.models import Cast

VOCAB = {"action": ["talk", "walk", "none"], "role": ["on_screen", "speaker"], "tags": ["joy", "tension"]}
SCENES = [
    {"id": "drama-cut-001", "start": 0.0, "end": 3.0, "people": [{"name": "이가경", "role": "on_screen"}], "action": "walk",
     "tags": ["tension"], "group": None, "text": "가경이 걷는다"},
    {"id": "drama-cut-002", "start": 3.0, "end": 6.0, "people": [{"name": "이가경", "role": "speaker"}, {"name": "강은호", "role": "on_screen"}],
     "action": "talk", "tags": [], "group": None, "text": "둘이 웃으며 화해한다"},
    {"id": "drama-cut-003", "start": 6.0, "end": 9.0, "people": [], "action": "none", "tags": [], "group": None, "text": ""},
]
LLM = "domain.common.llm.generate_json"


class SceneSearchTest(TestCase):
    def setUp(self):
        cache.clear()
        self.v = Video.objects.create(title="d", work_name="d", genre="drama",
                                      scene_index={"genre": "drama", "vocab": VOCAB, "scenes": SCENES})
        Cast.objects.create(game=self.v, tmdb_person_id=1, actor="김유정", role="이가경 / 금서희")  # 실제 TMDB 모양 (배역 두 이름)

    def post(self, text, pk=None):
        return self.client.post(f"/games/{pk or self.v.id}/scenes/search", {"text": text}, content_type="application/json")

    def test_conditions_only(self):
        cond = {"people": [{"name": "김유정", "role": None}, {"name": "없는사람"}], "action": "walk", "tags": ["tension", "wow"],
                "group": None, "rest": None, "title": "가경 걷기"}
        with mock.patch(LLM, return_value=cond) as gen:
            body = self.post("김유정 걷는 장면").json()
            self.post("김유정 걷는 장면")  # 같은 글은 저장해 둔 결과
        self.assertEqual(gen.call_count, 1)
        self.assertIn("김유정 → 이가경", gen.call_args.args[1])  # 배우 이름 별칭을 같이 준다 (배역 앞 칸과 짝)
        self.assertIn("금서희 → 이가경", gen.call_args.args[1])  # 배역의 다른 이름도
        self.assertEqual(body["conditions"]["people"], [{"name": "이가경", "role": None}])  # 별칭 → 배역
        self.assertEqual(body["dropped"], ["인물 없는사람", "태그 wow"])  # 목록 밖 값은 버림
        self.assertEqual([s["id"] for s in body["scenes"]], ["drama-cut-001"])
        self.assertEqual((body["llm_calls"], body["scenes"][0]["matched_by"]), (1, "conditions"))

    def test_rest_goes_to_llm_pick(self):
        cond = {"people": [{"name": "이가경"}], "action": None, "tags": [], "rest": "화해하는", "title": "화해"}
        with mock.patch(LLM, side_effect=[cond, {"ids": ["drama-cut-002", "drama-cut-999"]}]) as gen:
            body = self.post("가경이 화해하는 장면").json()
        pick_input = gen.call_args.args[1]
        self.assertIn("drama-cut-002", pick_input)
        self.assertNotIn("drama-cut-003", pick_input)  # 조건에서 이미 빠진 장면 · 글 없는 장면은 안 준다
        self.assertEqual([(s["id"], s["matched_by"]) for s in body["scenes"]], [("drama-cut-002", "llm")])  # 모르는 id 는 버림
        self.assertEqual(body["llm_calls"], 2)

    def test_no_scene_for_conditions(self):
        """조건에 맞는 장면이 0개면 남은 말이 있어도 LLM 고르기를 부르지 않고 그 이유를 말한다 (코드 리뷰 12-04)."""
        cond = {"people": [{"name": "강은호"}], "action": "walk", "tags": [], "rest": "웃는", "title": "x"}
        with mock.patch(LLM, return_value=cond) as gen:
            body = self.post("은호가 웃으며 걷는 장면").json()
        self.assertEqual((gen.call_count, body["llm_calls"], body["scenes"]), (1, 1, []))
        self.assertEqual(body["note"], "조건에 맞는 장면이 없습니다: 강은호 · 행동 걷기")  # 장르 정의 이름표

    def test_nothing_understood(self):
        with mock.patch(LLM, return_value={"people": [], "tags": [], "title": "x"}):
            body = self.post("아무거나").json()
        self.assertEqual(body["scenes"], [])
        self.assertIn("조건을 찾지 못했습니다", body["note"])

    def test_errors(self):
        for bad in ("", "가" * 201):
            self.assertEqual(self.post(bad).status_code, 400)
        empty = Video.objects.create(title="e", work_name="e")
        self.assertEqual(self.post("룰러 킬", pk=empty.id).status_code, 409)  # 장면 목록 없음
        with mock.patch(LLM, side_effect=ApiError("LLM 호출 실패", 502)):
            self.assertEqual(self.post("가경").status_code, 502)
        self.assertEqual(self.post("x", pk=999).status_code, 404)

    def test_lol_team_and_group(self):
        scenes = [{"id": "lol-ev-1", "start": 0, "end": 5, "action": "kill", "tags": ["teamfight", "red"], "group": "teamfight-2", "text": "",
                   "people": [{"name": "Gumayusi", "role": "killer", "team": "HLE", "side": "red", "champion": "애쉬"}]},
                  {"id": "lol-ev-2", "start": 9, "end": 15, "action": "kill", "tags": ["blue"], "group": None, "text": "",
                   "people": [{"name": "Ruler", "role": "killer", "team": "GEN", "side": "blue"}]}]
        v = Video.objects.create(title="l", work_name="l", genre="lol",
                                 scene_index={"vocab": {"action": ["kill"], "role": ["killer"], "tags": ["teamfight", "red", "blue"]},
                                              "scenes": scenes})
        cond = {"people": [{"name": "애쉬", "role": "killer"}], "action": "kill", "tags": ["red"], "group": "teamfight-2", "title": "t"}
        with mock.patch(LLM, return_value=cond) as gen:
            body = self.post("두 번째 한타 HLE 애쉬 킬", pk=v.id).json()
        self.assertIn('"HLE": "red"', gen.call_args.args[1])  # 팀 → 진영 태그
        self.assertEqual([s["id"] for s in body["scenes"]], ["lol-ev-1"])  # 챔피언 이름 → 선수
