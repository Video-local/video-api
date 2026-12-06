"""analyzer HTTP 호출 (settings.MAIN_URL): 분석 작업 · 검수 적용본 다시 만들기 · 숏폼 렌더 작업만 (12-04). 결과는 MinIO 에서 읽는다.
연동 스펙은 video-analyzer/api/*/schemas.py."""

import requests
from django.conf import settings

from core.exceptions import ApiError


def _call(method: str, path: str, timeout: float = 30, **kwargs):
    url = settings.MAIN_URL.rstrip("/") + path
    try:
        res = requests.request(method, url, timeout=timeout, **kwargs)
    except requests.RequestException as e:
        raise ApiError(f"analyzer 에 연결하지 못했습니다 ({settings.MAIN_URL})", 502) from e
    if res.status_code >= 400:
        try:
            detail = res.json().get("detail")
        except ValueError:
            detail = None
        raise ApiError(detail if isinstance(detail, str) else f"analyzer 오류 ({res.status_code})",
                       res.status_code if res.status_code in (400, 404, 409) else 502)
    return res.json()


def start_job(job_id: str, video: str, stages: list[str], genre: str, context: dict, params: dict | None = None) -> dict:
    """POST /jobs — 장르별 요청 {genre, context} (lol: match·set·terms_extra, drama: tmdb_query·episode, 둘 다 review: 사람 검수 전체).
    다른 작업이 돌고 있으면 ApiError 409."""
    return _call("POST", "/jobs", json={"job_id": job_id, "video": video, "stages": stages, "genre": genre,
                                        "context": context, "params": params or {}})


def rebuild_bundle(work_name: str, review: dict) -> dict:
    """POST /bundles — 단계를 돌리지 않고 지금 검수로 analyzer_fix.json 만 다시 만들어 MinIO 에 올린다 (12-06, games/fix.py).
    응답 {work_name, genre, fix_key, scene_index}. 404 결과 폴더 없음 · 409 그 영상 분석 중."""
    return _call("POST", "/bundles", timeout=120, json={"work_name": work_name, "review": review})


def get_job(job_id: str) -> dict:
    """GET /jobs/{id} — {status: queued|running|succeeded|failed|cancelled, current_stage, elapsed_sec, error}"""
    return _call("GET", f"/jobs/{job_id}")


def cancel_job(job_id: str) -> dict:
    return _call("POST", f"/jobs/{job_id}/cancel")


def create_short(key: str, video: str, segments: list[dict], title: str | None, title_lines: list[str] | None = None,
                 captions: list[dict] | None = None, layout: str = "lol") -> dict:
    """POST /shorts — 렌더를 줄에 세운다 (다른 렌더가 돌고 있어도 거절하지 않음). 같은 key·내용이면 기존 상태,
    실패한 것이면 다시 줄을 세운다. layout 은 화면 구성 lol | drama.
    응답 {key, status: queued|rendering|succeeded|failed, storage_key(MinIO shorts/<key>.mp4), render_sec, error}"""
    return _call("POST", "/shorts", json={"key": key, "video": video, "segments": segments, "title": title,
                                         "title_lines": title_lines or [], "captions": captions or [], "layout": layout})


def get_short(key: str) -> dict:
    """GET /shorts/{key} — analyzer 를 다시 띄웠으면 404 (같은 내용으로 다시 보내면 됨)."""
    return _call("GET", f"/shorts/{key}")
