"""장르 정의. 기준은 analyzer pipeline/genres.py 하나다 (12-01 통일, 12-04 화면·저장 정보까지 모음).

analyzer 가 MinIO config/genres.json 에 쓴 것을 GenreDef 표에 받아 두고 쓴다 (REFRESH_SEC 마다 다시 읽음, 못 읽으면 마지막 값).
장르마다: 단계(stages, 실행 순서) · 단계 이름·설명(stage_info) · 영상 올리기 칸(form) · 상세 탭(tabs) ·
컷 반영 단계(apply_stages) · 숏폼 설정(shorts: layout · pre_sec · post_sec) · analyzer.json 앞자리(schema_major) ·
옆 파일(side_files) · 요청 context 칸(context_keys).
장르를 더하거나 단계를 바꾸면 analyzer 만 고친다. api 는 DB 가 필요한 일(분석 요청 context 만들기, 장르별 표 저장)만
장르 이름별로 둔다 (games/jobs.py CONTEXT_BUILDERS).
"""

import logging
import time
from dataclasses import dataclass, field

from core.exceptions import ApiError

log = logging.getLogger(__name__)

REFRESH_SEC = 600   # 받아 둔 정의가 이보다 오래되면 다시 읽는다
RETRY_SEC = 60      # 저장소에 못 닿았으면 이만큼은 다시 읽지 않는다 (요청마다 기다리지 않게)
GENRES_KEY = "config/genres.json"
_last_try = 0.0
_last_failed = False  # 마지막으로 저장소에 물었을 때 못 닿았는지


@dataclass(frozen=True)
class Genre:
    key: str
    stages: tuple[str, ...]    # 상세 화면에 보이는 단계 = 요청으로 실행할 수 있는 단계 = 기본 단계 (실행 순서)
    definition: dict = field(default_factory=dict, compare=False, hash=False)

    @property
    def runnable(self) -> tuple[str, ...]:
        return self.stages

    @property
    def default(self) -> tuple[str, ...]:
        return self.stages

    def get(self, name: str, default=None):
        return self.definition.get(name, default)

    @property
    def schema_major(self) -> int | None:
        return self.get("schema_major")

    @property
    def side_files(self) -> list[str]:
        return self.get("side_files") or []

    @property
    def apply_stages(self) -> list[str]:
        return self.get("apply_stages") or []

    @property
    def shorts(self) -> dict:
        return self.get("shorts") or {}

    def as_json(self) -> dict:
        """GET /genres 한 줄: analyzer 장르 정의 그대로 + runnable · default."""
        return {**self.definition, "key": self.key, "stages": list(self.stages), "runnable": list(self.runnable),
                "default": list(self.default)}


def _load() -> list[dict]:
    """MinIO config/genres.json 의 genres. 저장소에 못 닿으면 ApiError 502."""
    from config import storage

    try:
        data = storage.get_json(GENRES_KEY)
    except Exception as e:  # 저장소 꺼짐
        raise ApiError(f"장르 정의를 읽지 못했습니다 ({GENRES_KEY}): {e}", 502) from e
    return (data or {}).get("genres") or []


def refresh(force: bool = False) -> None:
    """config/genres.json → GenreDef 표. 못 읽으면 표를 그대로 둔다 (force 면 오류를 올린다)."""
    global _last_try, _last_failed
    from django.utils import timezone

    from domain.common.models import GenreDef

    _last_try = time.monotonic()
    try:
        got = _load()
        _last_failed = False
    except ApiError:
        _last_failed = True
        if force:
            raise
        log.warning("장르 정의를 못 읽어 마지막 값을 씁니다")
        return
    if not got:  # 빈 파일(analyzer 가 아직 안 씀 등)로 장르 정의를 다 지우지 않는다 (코드 리뷰 12-02)
        _last_failed = True  # 빈 답도 못 받은 것과 같다 (60초는 다시 묻지 않음)
        log.warning("장르 정의가 비어 있어 마지막 값을 씁니다")
        if force:
            raise ApiError("장르 정의가 비어 있습니다. analyzer 가 MinIO 에 config/genres.json 을 썼는지 확인하세요", 502)
        return
    keys = [g["key"] for g in got]
    for i, g in enumerate(got):
        GenreDef.objects.update_or_create(key=g["key"], defaults={"stages": g["stages"], "order": i, "definition": g})
    GenreDef.objects.exclude(key__in=keys).delete()
    GenreDef.objects.filter(key__in=keys).update(updated_at=timezone.now())


def all() -> dict[str, Genre]:  # noqa: A001 (genres.all() 로 부른다)
    """장르 정의 {key: Genre} (analyzer 순서). 오래됐거나 비어 있으면 다시 읽는다.

    Raises:
        ApiError: 받아 둔 것도 없고 저장소에도 닿지 못함 (502).
    """
    from django.utils import timezone

    from domain.common.models import GenreDef

    rows = list(GenreDef.objects.all())
    # 정의 칸이 빈 줄(0025 마이그레이션 전에 받은 것)은 받아 둔 것이 없는 것과 같다: 10분 기다리지 않고 바로 다시 읽는다 (12-04 코드 리뷰)
    empty = not rows or any(not r.definition for r in rows)
    stale = empty or (timezone.now() - min(r.updated_at for r in rows)).total_seconds() > REFRESH_SEC
    # 빈 정의는 바로 다시 읽되, 바로 전에 저장소에 못 닿았으면 60초는 다시 묻지 않는다 (요청마다 기다리지 않게)
    retry_now = not rows or (empty and not _last_failed)
    if stale and (retry_now or time.monotonic() - _last_try > RETRY_SEC):
        refresh(force=not rows)
        rows = list(GenreDef.objects.all())
    return {r.key: Genre(r.key, tuple(r.stages), r.definition or {}) for r in rows}


def of(key: str | None) -> Genre:
    """장르 이름 → Genre. 모르는 값·빈 값은 LoL (예전 영상은 genre 가 없었다)."""
    g = all()
    return g.get(key or "lol") or g.get("lol") or Genre("lol", ())
