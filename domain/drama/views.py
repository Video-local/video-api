"""드라마 등장인물: 영상 속 얼굴(analyzer characters 단계) ↔ TMDB 출연진."""
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from core.exceptions import ApiError, get_or_404
from config import storage
from domain.common import runlog
from domain.common.games import fix
from domain.common.models import Video
from domain.drama.appearances import appearances
from domain.drama.models import Cast, DramaEpisode, Face, FaceState

# score 는 analyzer 가 준 배우 사진 ↔ 얼굴 코사인 유사도 (ArcFace, 같은 사람이면 보통 0.3~0.6, 다른 사람은 0.2 아래)
AUTO_SCORE, CHECK_SCORE = 0.45, 0.4  # 이 이상이면 자동으로 맞춤 / 확인 필요 (analyzer min_match 와 같은 0.4 아래는 못 맞춤)


def _state(person, score) -> str:
    if not person:
        return FaceState.NONE
    if score is None or score >= AUTO_SCORE:
        return FaceState.AUTO
    return FaceState.CHECK if score >= CHECK_SCORE else FaceState.NONE


def _load_faces(v: Video):
    """DramaEpisode.faces (analyzer faces.json) → Face. [{id(char-<배우 id>), thumb_key, scene_count, tmdb_person_id, score}]
    analyzer 가 배우를 맞춘 사람(min_match 0.4 이상)만 넣는다."""
    if v.faces.exists():
        return
    if "characters" not in runlog.done(v):
        raise ApiError("등장인물 분석 결과가 아직 없습니다", 404)
    faces = DramaEpisode.of(v).faces
    cast = {c.tmdb_person_id: c for c in v.cast.all()}
    rows = [Face(game=v, face_id=f["id"], thumb_url=_thumb(f.get("thumb_key")) or f.get("thumb_url") or "",
                 scene_count=f.get("scene_count") or 0,
                 cast=cast.get(f.get("tmdb_person_id")), score=f.get("score"),
                 state=_state(cast.get(f.get("tmdb_person_id")), f.get("score"))) for f in faces]
    # 확인 기준(CHECK_SCORE) 아래는 넣지 않는다. 못 맞춘 얼굴(단역)은 faces.json 에 없고 analyzer work/characters.json 에만 있다
    Face.objects.bulk_create([f for f in rows if f.state != FaceState.NONE], ignore_conflicts=True)


def _thumb(key: str | None) -> str | None:
    """얼굴 사진 key → 공개 URL. 공개 경로가 아닌 옛 key(12-04 전 faces/<영상>/…)는 None (그 파일은 지웠다)."""
    return storage.public_url(key) if key and storage.is_public(key) else None


def _cast(c: Cast | None) -> dict | None:
    return c and {"id": c.id, "char_id": f"char-{c.tmdb_person_id}", "role": c.role, "actor": c.actor, "photo_url": c.photo_url or None}


def _drama(pk: int) -> Video:
    v = get_or_404(Video.objects, pk, "영상을 찾을 수 없습니다")
    if v.genre != "drama":
        raise ApiError("드라마 영상이 아닙니다", 400)
    return v


@extend_schema(tags=["drama"], summary="23. 등장인물 (영상 얼굴 ↔ TMDB 출연진) + 인물별 등장 구간 scenes + 장면별 얼굴 samples")
@api_view(["GET"])
def game_characters(request, pk: int):
    v = _drama(pk)
    ep = DramaEpisode.of(v)
    tmdb = ep.tmdb  # analyzer show.json 을 저장할 때 채운다 (drama.cast.sync_cast)
    show = tmdb if tmdb.get("id") else None
    _load_faces(v)
    seen = appearances(v.results)  # 인물 숏폼 재료: 얼굴이 나온 장면을 이은 구간
    # 얼굴 연결 확인용: 장면마다 그 사람으로 묶인 얼굴 한 장 (faces.json samples)
    samples = {c["id"]: [{"t": s.get("t"), "cut_id": s.get("cut_id"),
                          "thumb_url": _thumb(s["thumb_key"]) if s.get("thumb_key") else s.get("thumb_url")}
                         for s in c.get("samples") or []]
               for c in ep.faces}  # 썸네일은 MinIO 공개 URL (옛 결과는 data URI 그대로)
    # 대표 얼굴은 Face 를 처음 만들 때 주소를 저장해 둬서 결과를 다시 가져와도 옛 주소가 남는다 → 지금 faces.json 의 key 로 (12-04)
    best = {c["id"]: _thumb(c.get("thumb_key")) for c in ep.faces}
    return Response({
        "tmdb": show, "cast": [_cast(c) for c in v.cast.all()],
        "faces": [{"id": f.face_id, "thumb_url": best.get(f.face_id) or f.thumb_url or None, "scene_count": f.scene_count,
                   "score": f.score, "state": f.state, "cast": _cast(f.cast), "scenes": seen.get(_cast(f.cast)["char_id"] if f.cast else f.face_id, []),
                   "samples": samples.get(f.face_id, []), "removed_cuts": f.removed_cuts}
                  for f in v.faces.select_related("cast")]})


@extend_schema(tags=["drama"], summary="24. 등장인물 고치기 (cast_id 없으면 지금 배우로 확정)")
@api_view(["POST"])
def game_character_review(request, pk: int, face_id: str):
    v = _drama(pk)
    _load_faces(v)  # 23번을 아직 안 불렀어도 얼굴 행을 만든다
    face = Face.objects.filter(game=v, face_id=face_id).first()
    if face is None:
        raise ApiError(f"얼굴이 없습니다: {face_id}", 404)
    cast_id = request.data.get("cast_id")
    if cast_id not in (None, ""):
        if isinstance(cast_id, bool):
            raise ApiError("cast_id 는 숫자여야 합니다")
        try:
            cast_id = int(cast_id)
        except (TypeError, ValueError) as e:
            raise ApiError("cast_id 는 숫자여야 합니다") from e
        cast = Cast.objects.filter(game=v, id=cast_id).first()
        if cast is None:
            raise ApiError(f"이 영상의 출연진이 아닙니다: {cast_id}", 400)
        face.cast = cast
    elif face.cast is None:
        raise ApiError("맞춘 배우가 없어 확정할 수 없습니다. cast_id 를 주세요")
    face.state = FaceState.FIXED
    face.save(update_fields=["cast", "state"])
    fix.schedule(v)  # 다른 배우로 고쳤으면 검수 적용본의 장면 인물 · 말한 사람이 바뀐다 (12-06)
    return Response({"id": face.face_id, "state": face.state, "cast": _cast(face.cast)})


@extend_schema(tags=["drama"], summary="31. 이 컷에서 얼굴 빼기·되살리기 {start_sec, end_sec, removed}")
@api_view(["POST"])
def game_character_cut(request, pk: int, face_id: str):
    """얼굴이 없는 컷에 이 얼굴 묶음이 잡혔을 때 (다른 사람 · 잘못 찾은 얼굴): 그 컷 구간 [start_sec, end_sec) 에서 이 얼굴을 뺀다.
    removed false 면 그 구간을 되살린다. 검수 적용본에서 그 구간의 장면 인물 · 화면 인물 · 얼굴로 정한 말한 사람이 빠진다 (12-06).
    얼굴 묶음 전체의 배우는 24번."""
    v = _drama(pk)
    _load_faces(v)  # 23번을 아직 안 불렀어도 얼굴 행을 만든다
    face = Face.objects.filter(game=v, face_id=face_id).first()
    if face is None:
        raise ApiError(f"얼굴이 없습니다: {face_id}", 404)
    d = request.data
    try:
        a, b = round(float(d.get("start_sec")), 3), round(float(d.get("end_sec")), 3)
    except (TypeError, ValueError) as e:
        raise ApiError("start_sec · end_sec 는 숫자여야 합니다") from e
    if not 0 <= a < b:
        raise ApiError("start_sec 는 0 이상이고 end_sec 보다 작아야 합니다")
    removed = d.get("removed", True)
    if not isinstance(removed, bool):
        raise ApiError("removed 는 true 또는 false 입니다")
    spans = [s for s in face.removed_cuts if s != [a, b]]
    if removed:
        spans = sorted(spans + [[a, b]])
    if spans != face.removed_cuts:
        face.removed_cuts = spans
        face.save(update_fields=["removed_cuts"])
        fix.schedule(v)
    return Response({"id": face.face_id, "removed_cuts": face.removed_cuts})
