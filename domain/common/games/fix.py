"""사람 검수 적용본(analyzer_fix.json)을 지금 검수로 맞춘다 (12-06).

api 는 analyzer 결과 중 적용본 analyzer_fix.json 만 읽는다 (Video.results, 원본 analyzer.json 은 보존용 · 대사 검수 화면의
original_lines). 적용본은 analyzer 가 단계 결과(work/*.json)로 조립하므로 api 가 직접 고치지 않는다: 검수를 고칠 때마다
지금 검수 전체(reviews.job_review)를 analyzer POST /bundles 로 보내면 analyzer 가 단계를 돌리지 않고 적용본만 다시 만들어
MinIO 에 올리고, api 는 그것을 다시 읽어 저장한다 (outputs.save_video).

- 언제 다시 만드는지: Video.fix_review(results 에 적용된 검수의 해시)가 지금 검수의 해시와 다를 때. 통과·불통 판정만
  바꾼 것처럼 analyzer 에 보내는 검수가 같으면 부르지 않는다.
- 검수 저장(13 · 19~22 · 26~30번)은 schedule(v) 만 부른다: 저장이 커밋된 뒤 백그라운드 스레드에서 다시 만든다
  (ui 응답을 analyzer 때문에 기다리게 하지 않음). 같은 영상에 고치기가 이어지면 한 번 더 돌려 마지막 검수로 맞춘다.
- 분석 중이면 건너뛴다: 작업은 시작할 때의 검수로 적용본을 만들고, 끝나면(jobs._finish) 그 사이 고친 것으로 다시 만든다.
- 실패(analyzer · 저장소가 꺼짐)하면 로그만 남긴다. fix_review 가 그대로라 다음 고치기 · 작업 끝 · rebuild_fix 명령이 다시 맞춘다.
"""

import hashlib
import json
import logging
import threading

from django.db import close_old_connections, transaction

from domain.common.models import AnalyzeStatus, Video

log = logging.getLogger(__name__)

AUTO = True  # 검수 저장 뒤 자동으로 다시 만들지 (테스트 실행기는 끈다: tests/runner.py)

_lock = threading.Lock()
_running: set[int] = set()
_again: set[int] = set()


def review_hash(review: dict) -> str:
    return hashlib.sha256(json.dumps(review, sort_keys=True, ensure_ascii=False).encode()).hexdigest()


def stale(v: Video) -> bool:
    """results 의 적용본이 지금 검수와 다른지."""
    from domain.common.games import reviews

    return v.fix_review != review_hash(reviews.job_review(v))


def rebuild(v: Video, force: bool = False) -> bool:
    """지금 검수로 적용본을 다시 만들어 저장한다 (동기). 다시 만들었으면 True, 할 일이 없거나 분석 중이면 False.

    Raises:
        ApiError: analyzer 오류 (404 결과 폴더 없음 · 409 분석 중 · 502).
    """
    from domain.common.games import analyzer, reviews
    from domain.common.outputs import save_video, stored

    v.refresh_from_db()
    if v.analyze_status == AnalyzeStatus.RUNNING or (not v.results and not force):
        return False
    review = reviews.job_review(v)
    h = review_hash(review)
    if v.fix_review == h and not force:
        return False
    analyzer.rebuild_bundle(v.work_name, review)
    save_video(stored(v.work_name), v.work_name, v.title, v.language, keep_status=True, fix_review=h)
    return True


def schedule(v: Video) -> None:
    """검수를 저장한 뒤 부른다: 커밋되면 백그라운드에서 적용본을 다시 만든다."""
    if AUTO:
        transaction.on_commit(lambda pk=v.pk: _kick(pk))


def _kick(pk: int) -> None:
    with _lock:
        if pk in _running:  # 지금 만드는 중이면 끝나고 한 번 더 (마지막 검수로)
            _again.add(pk)
            return
        _running.add(pk)
    threading.Thread(target=_worker, args=(pk,), daemon=True, name=f"fix-{pk}").start()


def _worker(pk: int) -> None:
    try:
        while True:
            try:
                close_old_connections()
                v = Video.objects.filter(pk=pk).first()
                if v is not None:
                    rebuild(v)
            except Exception:  # noqa: BLE001 — analyzer · 저장소 오류: 다음 고치기 · 작업 끝 · rebuild_fix 가 다시 맞춘다
                log.exception("검수 적용본을 다시 만들지 못함: video %s", pk)
            with _lock:
                if pk in _again:
                    _again.discard(pk)
                    continue
                _running.discard(pk)
                return
    finally:
        close_old_connections()
