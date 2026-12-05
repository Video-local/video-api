"""테스트 실행기: 장르 정의(MinIO config/genres.json)를 가짜로 (테스트가 실제 저장소에 묻지 않게).

tests/fixtures/genres.json 은 analyzer pipeline/genres.py export() 결과를 그대로 옮긴 것이다 (api 에는 장르 정의가 없다).
analyzer 장르 정의를 바꾸면 다시 만든다: cd video-analyzer && python3 -c "import json; from pipeline import genres; print(json.dumps(genres.export(), ensure_ascii=False, indent=1))" > ../video-api/tests/fixtures/genres.json
"""

import json
from pathlib import Path

from django.test.runner import DiscoverRunner

GENRES = json.loads((Path(__file__).parent / "fixtures" / "genres.json").read_text(encoding="utf-8"))["genres"]


class Runner(DiscoverRunner):
    # mock.patch.start 로 붙이면 테스트의 mock.patch.stopall 이 같이 떼어 버려 실제 저장소에 묻게 된다 → 직접 바꿔 끼운다
    def setup_test_environment(self, **kwargs):
        from domain.common import genres

        super().setup_test_environment(**kwargs)
        from domain.common.games import fix

        fix.AUTO = False  # 검수 저장 뒤 백그라운드로 analyzer 를 부르지 않게 (fix 테스트는 직접 켠다)
        self._orig = genres._load
        genres._load = lambda: json.loads(json.dumps(GENRES))

    def teardown_test_environment(self, **kwargs):
        from domain.common import genres

        genres._load = self._orig
        super().teardown_test_environment(**kwargs)
