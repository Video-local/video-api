"""숏폼 엔드포인트 (스펙 15~18번). 로직은 domain/common/shorts.py. 12-01 다시 살림 (LoL · 드라마)."""

from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from core.exceptions import ApiError, get_or_404
from domain.common import scene_search, shorts
from domain.common.games.views import _video
from domain.common.models import Short


def _pad(data, name: str, default: float) -> float:
    value = data.get(name, default)
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not 0 <= value <= shorts.MAX_PAD:
        raise ApiError(f"{name} 는 0~{shorts.MAX_PAD:.0f} 사이 숫자여야 합니다")
    return float(value)


@extend_schema(methods=["GET"], tags=["shorts"], summary="16. 영상의 숏폼 목록 (최근순)")
@extend_schema(methods=["POST"], tags=["shorts"], summary="15. 숏폼 만들기 (같은 요청은 기존 숏폼)")
@api_view(["GET", "POST"])
def game_shorts(request, pk: int):
    v = _video(pk)
    if request.method == "GET":
        return Response({"shorts": [shorts.as_json(s) for s in v.shorts.all()]})
    data = request.data
    if "segments" in data:  # 추천 장면·모음: 구간 목록 + 제목 (두 장르)
        segs, title = data.get("segments"), data.get("title", "")
        if not isinstance(segs, list) or not segs:
            raise ApiError("segments 는 구간 목록이어야 합니다")
        if not isinstance(title, str) or len(title) > 200:
            raise ApiError("title 은 200자 이하 문자열이어야 합니다")
        ids = data.get("event_ids") or []
        if not isinstance(ids, list) or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
            raise ApiError("event_ids 는 이벤트 번호 목록이어야 합니다")
        short, created = shorts.request_segments(v, segs, title.strip(), ids)
        return Response(shorts.as_json(short), status=201 if created else 200)
    ids = data.get("event_ids")
    if not isinstance(ids, list) or not ids or not all(isinstance(i, int) and not isinstance(i, bool) for i in ids):
        raise ApiError("event_ids 는 이벤트 번호 목록이어야 합니다")
    pre, post = shorts.pads(v)
    short, created = shorts.request_events(v, sorted(set(ids)), _pad(data, "pre_sec", pre), _pad(data, "post_sec", post))
    return Response(shorts.as_json(short), status=201 if created else 200)


@extend_schema(tags=["shorts"], summary="17. 숏폼 상태와 결과 (끝나지 않았으면 analyzer 상태로 갱신)")
@api_view(["GET"])
def short_detail(request, pk: int):
    short = get_or_404(Short.objects.select_related("video"), pk, "숏폼을 찾을 수 없습니다")
    return Response(shorts.as_json(shorts.refresh(short)))


@extend_schema(tags=["shorts"], summary="25. 숏폼 지우기 (저장소 mp4 와 기록)")
@api_view(["POST"])
def short_remove(request, pk: int):
    short = get_or_404(Short.objects, pk, "숏폼을 찾을 수 없습니다")
    shorts.remove(short)
    return Response({"id": pk, "removed": True})


@extend_schema(tags=["shorts"], summary="18. 장면 검색: 문장 → 조건 → 장면 (LLM, 두 장르, 같은 글은 1시간 저장)")
@api_view(["POST"])
def game_scene_search(request, pk: int):
    """고른 장면은 15번(segments)으로 숏폼을 만든다. 12-04 LoL 전용 shorts/query 를 대신한다."""
    v = _video(pk)
    text = request.data.get("text")
    if not isinstance(text, str) or not text.strip() or len(text) > scene_search.MAX_TEXT:
        raise ApiError(f"text 는 1~{scene_search.MAX_TEXT}자 글이어야 합니다")
    return Response(scene_search.search(v, text.strip()))
