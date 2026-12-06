"""원본 영상 엔드포인트: GET /videos/{name}/file (브라우저 재생, Range). 목록은 games.source_list (12번)."""

from django.http import FileResponse, HttpResponse, StreamingHttpResponse
from django.conf import settings
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view

from domain.common import sources


@extend_schema(tags=["games"], summary="원본 영상 파일 (브라우저 재생·컷 확인, Range 요청)")
@api_view(["GET", "HEAD"])
def video_file(request, name: str):
    """원본 영상 그대로. Range 를 받으므로 브라우저는 앞쪽 재생 정보와 보는 위치 주변만 받는다 (faststart mp4 기준).
    ui 가 다른 출처(:8000)에서 프레임을 canvas 로 떠야 해서 VIDEO_ALLOW_ORIGIN 만 허용한다."""
    try:
        path = sources.video_path(name)
    except FileNotFoundError as e:
        return HttpResponse(str(e), status=404, content_type="text/plain; charset=utf-8")
    size = path.stat().st_size
    ctype = sources.MEDIA_TYPES[path.suffix.lower()]
    try:
        rng = sources.byte_range(request.headers.get("Range"), size)
    except ValueError:
        res = HttpResponse(status=416)
        res["Content-Range"] = f"bytes */{size}"
        return res
    if rng is None:
        res = FileResponse(path.open("rb"), content_type=ctype)
        res["Content-Length"] = str(size)
    else:
        start, end = rng
        res = StreamingHttpResponse(sources.read_chunks(path, start, end), status=206, content_type=ctype)
        res["Content-Range"] = f"bytes {start}-{end}/{size}"
        res["Content-Length"] = str(end - start + 1)
    res["Accept-Ranges"] = "bytes"
    res["Access-Control-Allow-Origin"] = settings.VIDEO_ALLOW_ORIGIN
    res["Cache-Control"] = "private, max-age=3600"
    return res
