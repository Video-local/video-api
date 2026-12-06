"""드라마 추천 장면 (14번 /events 의 scenes). DramaEpisode.highlights(analyzer highlights.json, highlights 단계 LLM)를 응답 모양으로 옮긴다.

LoL 추천 장면(domain/esport/lol/events.scenes)과 같은 모양이라 ui 추천 장면 탭이 그대로 쓴다. 드라마는 경기 이벤트가 없어 events 는 빈 목록.
인물 이름은 DB 출연진(Cast)에서 char id 로 찾는다. line_ids 는 대사 검수와 같은 정수 번호로 준다.
"""
from core.exceptions import ApiError
from domain.common import bundle, runlog
from domain.common.models import Video
from domain.drama.models import DramaEpisode


def scenes(v: Video) -> list[dict]:
    """추천 장면 순위 순. 장면마다 나온 인물 {id, actor, role}.

    Raises:
        ApiError: highlights 단계 결과가 없음 (404), LLM 을 못 써서 실패함 (502, 이유 포함).
    """
    failed = runlog.error(v, "highlights")
    if failed:
        raise ApiError(f"추천 장면을 만들지 못했습니다: {failed}", 502)
    if "highlights" not in runlog.done(v):
        raise ApiError("추천 장면 결과가 없습니다", 404)
    people = {f"char-{c.tmdb_person_id}": {"id": f"char-{c.tmdb_person_id}", "actor": c.actor, "role": c.role} for c in v.cast.all()}
    out = []
    for x in DramaEpisode.of(v).highlights:
        out.append({"id": x["id"], "start_sec": x["start_sec"], "end_sec": x["end_sec"], "duration_sec": x["duration_sec"],
                    "cuts": x.get("cuts") or [], "events": [], "rank": x.get("rank"), "title": x.get("title"),
                    "titles": x.get("titles") or [], "reason": x.get("reason") or "",
                    "clip": {"start_sec": x["start_sec"], "end_sec": x["end_sec"]}, "source": x.get("source"),
                    "warnings": x.get("warnings") or [], **_line_refs(x.get("line_ids") or []),
                    "characters": [people[c] for c in x.get("characters") or [] if c in people]})
    return sorted(out, key=lambda s: s["rank"] or 999)


def _line_refs(ids: list) -> dict:
    """analyzer line_ids [시작, 끝] → {line_ids, added_ids} 같은 자리끼리 (4번 대사처럼 ASR 대사는 line_ids 번호,
    사람이 추가한 대사 "added-003" 은 line_ids null · added_ids 번호). 끝 숫자만 떼면 ASR 3번으로 착각한다 (12-06)."""
    added = [bundle.num(i) if str(i).startswith("added-") else None for i in ids]
    return {"line_ids": [None if a is not None else bundle.num(i) for i, a in zip(ids, added)], "added_ids": added}
