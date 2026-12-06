"""analyzer 결과(MinIO 의 최종 analyzer.json + 옆 파일)를 Video 로 저장한다. analyzer.json 은 가공하지 않고 통째로 넣는다.

analyzer 는 분석이 끝나면 결과를 MinIO 에 올리고 끝난다 (analyzer pipeline/store.py, 12-04).
api 는 raw/<영상>/manifest.json 으로 analyzer.json 위치를 찾고, 장르 정의의 옆 파일(드라마 show · faces · cuts · highlights · run)만
읽는다 (단계 파일 work/*.json 은 안 읽음). 읽는 법은 domain/common/bundle.py (StoredSource).
"""

from django.db import transaction

from domain.common import bundle, runlog
from domain.common.models import AnalyzeStatus, Video


def stored(work_name: str) -> "bundle.StoredSource":
    """MinIO 에 올라간 그 영상의 결과."""
    return bundle.StoredSource(work_name)


def attach_face_keys(src, faces: list[dict]) -> None:
    """faces.json 의 대표 얼굴·장면별 얼굴(thumb_path, analyzer 작업 폴더 기준)에 저장소 key(thumb_key)를 붙인다.
    analyzer 가 raw/<영상>/<실행>/faces/ 에 올려 두었다 (공개 읽기, 23번이 주소로 준다)."""
    for x in (y for c in faces for y in [c, *(c.get("samples") or [])]):
        if x.get("thumb_path"):
            x["thumb_key"] = src.face_key(x["thumb_path"])


FACE_KEYS = ("id", "tmdb_person_id", "score", "scene_count")  # 이게 바뀌면 등장인물을 다시 분석한 것


@transaction.atomic
def save_video(out, work_name: str, title: str, lang: str, lol: dict | None = None, keep_status: bool = False, **extra) -> Video:
    """out(StoredSource, 테스트는 폴더)의 analyzer.json (+ 옆 파일)을 읽어 저장한다 (같은 work_name 은 덮어씀). extra 는 Video 필드 (video_name 등),
    lol 은 LoL 경기 정보 (opgg_match·set_number).

    - Video.results = 사람 검수 적용본 analyzer_fix.json 통째로 (12-06 부터 적용본만, 원본만 있는 예전 실행은 MissingFix),
      original_lines = 원본 analyzer.json 의 대사 (대사 검수 화면), analyzed_at = 원본 created_at (숏폼 key), run_log = 단계 상태(runlog), transitions = 원래 장면 전환(컷 검수)
    - keep_status: 분석 상태(analyze_status)를 그대로 둔다 (검수만 다시 적용했을 때, games/fix.py)
    - LoL: header.context(op.gg 경기 정보) → esport.LolGame.header (op.gg 에서 못 받았으면 비어 있어 이전 헤더를 둔다),
      단계 상태 · 전환은 analyzer.json header 에서
    - 드라마 (3.5.0): show.json → drama.Cast · DramaEpisode.tmdb (drama.cast.sync_cast), faces.json → DramaEpisode.faces
      (썸네일은 analyzer 가 올린 MinIO raw/<영상>/<실행>/faces/, 인물이 바뀌었으면 Face 를 새로), highlights.json → DramaEpisode.highlights, cuts.json → transitions,
      run.json → run_log. 없는 옆 파일의 칸은 그대로 둔다 (단계 상태·전환은 analyzer.json header 로)
    analyzer.json 장르가 영상 장르와 다르면 장르 정보는 쓰지 않는다.

    Raises:
        bundle.UnsupportedBundle: 옛 형식 analyzer.json (분석을 다시 돌려야 함). bundle.MissingFix: 적용본이 없는 예전 실행.
    """
    from domain.drama.cast import sync_cast
    from domain.drama.models import DramaEpisode

    out = bundle.source(out)
    data = bundle.read(out) or {}
    original = bundle.read_original(out)
    h = data.get("header") or {}
    got = bundle.genre_of(data)
    # 드라마 옆 파일. 없는 파일은 None 으로 두고 그 칸은 건드리지 않는다: 옛 결과(3.4.0 이하)나 옆 파일이 없는 폴더를
    # 다시 저장해도 얼굴 매칭(사람이 고친 것)·추천 장면을 빈 값으로 덮어 지우지 않게 (코드 리뷰 12-02)
    names = bundle.part_names(got)
    parts = {name: bundle.read_part(out, name) if name in names else None for name in ("show", "faces", "cuts", "highlights", "run")}
    scene_index = bundle.read_part(out, "scene_index")  # 두 장르 공통, 없으면(옛 결과) 받아 둔 것 그대로
    faces = (parts["faces"] or {}).get("faces") or []
    attach_face_keys(out, faces)
    old = Video.objects.filter(work_name=work_name).first()
    genre = extra.get("genre") or (old.genre if old else None) or got or "lol"
    run_log, transitions = runlog.from_header(h), h.get("transitions") or []  # LoL · 옛 드라마는 analyzer.json header
    if parts["run"] is not None:
        run_log = parts["run"].get("stages") or []
    if parts["cuts"] is not None:
        transitions = [{**t, "id": bundle.num(t["id"])} for t in parts["cuts"].get("transitions") or []]
    lol = dict(lol or {})
    if genre == "lol" and got == "lol" and h.get("context"):
        lol["header"] = h["context"]
    video, _ = Video.objects.update_or_create(
        work_name=work_name,
        defaults={"title": title, "language": lang, "genre": genre, "duration": bundle.duration(data),
                  "run_log": run_log, "transitions": transitions, "results": data,
                  "original_lines": bundle.lines(original) if original else [],
                  "analyzed_at": (original or data).get("created_at") or "",
                  **({} if keep_status else {"analyze_status": AnalyzeStatus.DONE if data else AnalyzeStatus.PENDING}),
                  **({"scene_index": scene_index} if scene_index is not None else {}),
                  **{k: v for k, v in extra.items() if k != "genre"}})  # 장르: 준 값 > 원래 장르 > analyzer.json 장르
    if lol and genre == "lol":  # LoL 경기 정보는 LoL 영상만 (드라마를 import_outputs --match 로 넣어도 안 생김, 코드 리뷰 12-02)
        from domain.esport.models import LolGame
        LolGame.objects.update_or_create(video=video, defaults=lol)
    if genre == "drama" and got == "drama":
        if parts["show"] is not None:
            sync_cast(video, parts["show"])
        ep = DramaEpisode.of(video)
        if parts["faces"] is not None:
            if [{k: f.get(k) for k in FACE_KEYS} for f in ep.faces] != [{k: f.get(k) for k in FACE_KEYS} for f in faces]:
                video.faces.all().delete()  # 등장인물을 다시 분석했으면 얼굴 매칭(사람이 고친 것 포함)을 새 결과로 다시 만든다
            ep.faces = faces
        if parts["highlights"] is not None:
            ep.highlights = parts["highlights"].get("highlights") or []
        ep.save()
    return video
