"""세트 영상 분석: analyzer 에 작업을 맡기고, 끝나면 결과를 가져온다."""

import logging
import time

from core.exceptions import ApiError
from domain.common.games import analyzer, fix, reviews
from domain.common.models import AnalyzeStatus, Video
from domain.esport.models import LolGame, Player
from domain.esport.lol.lck.teams_ko import TEAMS_KO
from domain.common import bundle
from domain.common.outputs import save_video, stored
from domain.common import genres, sources
from domain.drama.models import DramaEpisode


def source_for(v: Video) -> str:
    """영상의 원본 파일 이름. 비어 있으면 원본 영상 목록에서 work_name 과 이름이 같은 파일을 찾는다.

    Raises:
        ApiError: 원본 영상을 찾지 못함 (404).
    """
    if v.video_name:
        return v.video_name
    for s in sources.list_videos():
        if s["name"].rsplit(".", 1)[0] == v.work_name:
            v.video_name = s["name"]
            v.save(update_fields=["video_name"])
            return v.video_name
    raise ApiError("원본 영상을 찾을 수 없습니다", 404)


def start(v: Video, stages: list[str], params: dict | None = None) -> Video:
    """analyzer 작업을 시작하고 영상 상태를 running 으로 바꾼다.

    Raises:
        ApiError: 이미 분석 중(409), analyzer 오류.
    """
    if v.analyze_status == AnalyzeStatus.RUNNING:
        raise ApiError("이미 분석 중입니다", 409)
    name = source_for(v)
    source = next((s for s in sources.list_videos() if s["name"] == name), None)
    if source is None or not source["selectable"]:
        raise ApiError(f"분석할 수 없는 영상입니다: {(source or {}).get('reason') or name}")
    genre = v.genre if v.genre in genres.all() and v.genre in CONTEXT_BUILDERS else "lol"  # 모르는 장르(예전 variety 등)는 LoL 로
    stages, context = CONTEXT_BUILDERS[genre](v, stages)
    job_id = f"game{v.id}-{int(time.time())}"
    analyzer.start_job(job_id, name, stages, genre, context, params)
    v.job_id, v.error, v.analyze_status = job_id, "", AnalyzeStatus.RUNNING
    v.save(update_fields=["job_id", "error", "analyze_status", "updated_at"])
    return v


def _lol_context(v: Video, stages: list[str]) -> tuple[list[str], dict]:
    """LoL 요청 context {match, set, terms_extra, review}. 경기·세트를 모르면 header 단계를 뺀다
    (경기 정보는 analyzer 가 op.gg 에서 만든다). review 는 reviews.job_review."""
    lol, context = LolGame.of(v), {}
    if lol.opgg_match and lol.set_number:
        context.update(match=lol.opgg_match, set=lol.set_number)
    elif "header" in stages:
        stages = [s for s in stages if s != "header"]
        if not stages:
            raise ApiError("경기 정보(header)를 만들려면 영상에 op.gg 경기 번호와 세트가 있어야 합니다")
    if "asr" in stages:  # 받아쓰기 고유명사 교정에 선수·팀 이름 사전
        context["terms_extra"] = terms_extra()
    context["review"] = reviews.job_review(v)
    return stages, context


def _drama_context(v: Video, stages: list[str]) -> tuple[list[str], dict]:
    """드라마 요청 context {tmdb_query, episode, review}. 작품·출연진·배우 사진·이름 교정은 analyzer 의 드라마 header 단계가
    TMDB 로 만든다. 작품 이름을 모르면 header 단계를 뺀다 (얼굴 묶기·받아쓰기만). review 는 reviews.job_review."""
    ep = DramaEpisode.of(v)
    if ep.tmdb_query and ep.tmdb.get("query") != ep.tmdb_query and "header" not in stages:
        stages = ["header", *stages]  # 작품 이름이 바뀌었으면 출연진부터 다시 (안 그러면 예전 작품 배우 사진으로 맞춘다)
    if not ep.tmdb_query and "header" in stages:
        stages = [s for s in stages if s != "header"]
        if not stages:
            raise ApiError("드라마 헤더(header)를 만들려면 작품 이름(tmdb_query)이 있어야 합니다")
    context = {"tmdb_query": ep.tmdb_query or None, "episode": ep.episode, "review": reviews.job_review(v)}
    return stages, context


def terms_extra() -> list[dict]:
    """analyzer asr.terms_extra: 선수(Player 사전)·팀(TEAMS_KO) 한국어 표기 [{text, kind, name}]."""
    out = [{"text": p.name_ko, "kind": "player", "name": p.name} for p in Player.objects.exclude(name_ko="")]
    out += [{"text": ko, "kind": "team", "name": acr} for acr, ko in TEAMS_KO.items() if ko != acr]
    return out


# 장르 → 분석 요청 context 를 만드는 함수 (api DB 에 있는 경기·작품·검수 정보로). 칸 이름은 장르 정의 context_keys.
# 장르 정의(단계·화면·저장)는 analyzer 에 있고, api 에는 DB 가 필요한 이 일만 장르 이름별로 둔다
CONTEXT_BUILDERS = {"lol": _lol_context, "drama": _drama_context}


def refresh(v: Video) -> dict | None:
    """분석 중이면 analyzer 에 상태를 묻고, 끝났으면 결과를 가져온다. 진행 상태(job)를 돌려준다.

    analyzer 에 연결이 안 되면 상태를 그대로 둔다.
    """
    if v.analyze_status != AnalyzeStatus.RUNNING or not v.job_id:
        return None
    try:
        job = analyzer.get_job(v.job_id)
    except ApiError as e:
        if e.status == 404:  # analyzer 를 다시 띄워 작업 기록이 없어짐
            _finish(v, "analyzer 가 다시 시작되어 작업 기록이 없어졌습니다")
        return None
    if job["status"] in ("queued", "running"):
        return job
    if job["status"] == "succeeded":
        _finish(v, "")
    else:
        _finish(v, job.get("error") or ("중지됨" if job["status"] == "cancelled" else "실패"))
    return job


def _finish(v: Video, error: str) -> None:
    """MinIO 의 analyzer.json(+ 옆 파일)을 다시 읽어 저장한다. error 가 있거나 옛 형식이거나 결과 파일을 못 읽으면 failed.
    못 읽은 파일 하나 때문에 목록(1번, 영상마다 refresh)이 500 이 되지 않게 오류는 이 영상에만 남긴다 (코드 리뷰 12-02)."""
    try:
        # 적용본은 작업을 시작할 때의 검수로 만들어졌다 → 비워 두고 아래 fix.schedule 이 그 사이 고친 검수로 다시 맞춘다
        saved = save_video(stored(v.work_name), v.work_name, v.title, v.language, video_name=v.video_name, fix_review="")
    except bundle.UnsupportedBundle as e:
        saved, error = v, error or str(e)
    except Exception as e:  # 쓰다 만 json · 모양이 다른 옆 파일 등 (save_video 는 한 트랜잭션이라 아무것도 안 바뀜)
        logging.getLogger(__name__).exception("분석 결과 저장 실패: %s", v.work_name)
        saved, error = v, error or f"분석 결과를 저장하지 못했습니다: {type(e).__name__}: {e}"
    if error:
        saved.analyze_status, saved.error = AnalyzeStatus.FAILED, error
        saved.save(update_fields=["analyze_status", "error"])
    v.refresh_from_db()
    fix.schedule(v)
