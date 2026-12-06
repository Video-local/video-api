"""analyzer.json 읽기 (domain/common/bundle.py): 장르별 앞자리 확인, 대사 펴기."""

from django.test import SimpleTestCase

from domain.common import bundle
from tests import bundles

LINE = {"id": 3, "start_sec": 2.0, "end_sec": 4.0, "language": "ko", "text": "안녕"}


class BundleTest(SimpleTestCase):
    def test_major(self):
        self.assertEqual([bundle.major(v) for v in ("2.1.0", "3", 2, None, "x.1")], [2, 3, None, None, None])

    def test_check_by_genre_and_major(self):
        for data in (bundles.lol(), bundles.lol(version="2.9.1"), bundles.drama()):
            self.assertIs(bundle.check(data), data)
        for data in (bundles.lol(version="3.0.0"), bundles.drama(version="2.0.0"), {"schema_version": 2, "header": {"genre": "drama"}},
                     {"schema_version": "2.0.0", "header": {"video_type": "lol"}}, {}):
            with self.assertRaises(bundle.UnsupportedBundle):
                bundle.check(data)
        self.assertEqual(bundle.valid({"schema_version": 1}), {})  # 저장된 옛 결과는 결과 없음

    def test_lines_both_genres(self):
        want = [{"id": 3, "start_sec": 2.0, "end_sec": 4.0, "language": "ko", "text": "안녕"}]
        self.assertEqual(bundle.lines(bundles.lol(lines=[LINE])), want)
        drama = bundle.lines(bundles.drama(lines=[LINE]))  # 드라마 line id "line-3" → 3, 3.5.0 은 빈 칸도 null 로 있음
        self.assertEqual(drama, [{**want[0], "subtitle": None, "speaker": None, "on_screen": [], "voice_group": None}])
        self.assertEqual(bundle.duration(bundles.drama(duration=42.0)), 42.0)


class StoredSourceTest(SimpleTestCase):
    def test_latest_run(self):
        """manifest 의 가장 최근 실행 폴더에서 analyzer.json · 옆 파일 · 얼굴을 읽는다 (12-04)."""
        from unittest import mock

        files = {"raw/ep/manifest.json": {"run": "b2c3", "bundle_key": "d/ep/b2c3/analyzer.json", "fix_key": "d/ep/b2c3/analyzer_fix.json",
                                          "raw_prefix": "raw/ep/b2c3/"},
                 "d/ep/b2c3/analyzer.json": {"v": 2}, "d/ep/b2c3/analyzer_fix.json": {"v": 2, "fix": True},
                 "raw/ep/b2c3/cuts.json": {"v": 2}, "raw/ep/a1f0/cuts.json": {"v": 1}}
        with mock.patch("config.storage.get_json", side_effect=files.get):
            src = bundle.StoredSource("ep")
            self.assertEqual((src.json("analyzer"), src.json("cuts")), ({"v": 2, "fix": True}, {"v": 2}))
            self.assertEqual(src.json(bundle.ORIGINAL), {"v": 2})  # 원본은 보존용 (대사 검수 화면)
            self.assertEqual(src.face_key("faces/F1/1.0.jpg"), "raw/ep/b2c3/faces/F1/1.0.jpg")
