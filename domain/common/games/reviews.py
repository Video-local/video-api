"""해설 대사 사람 검수 (LineReview): /lines 응답에 붙인다."""

from domain.common.models import Video, LineReview


def current(v: Video, lines: list[dict]) -> dict[int, LineReview]:
    """{대사 id: 검수}. 검수한 뒤 ASR 원문이 바뀐 대사(asr 다시 실행)는 빠진다."""
    asr = {line["id"]: line["text"] for line in lines}
    return {r.line_id: r for r in v.reviews.all() if asr.get(r.line_id) == r.asr_text}


def as_json(r: LineReview | None) -> dict | None:
    if r is None:
        return None
    verdict = r.verdict or ("pass" if r.reviewed else None)  # 예전 O 는 통과
    return {"text": r.text or None, "reviewed": r.reviewed, "verdict": verdict, "speaker": r.speaker or None,
            "start_sec": r.start_sec, "end_sec": r.end_sec, "removed": r.removed, "merged_into": r.merged_into,
            "updated_at": r.updated_at.isoformat()}


def span(line: dict, r: LineReview | None) -> tuple[float, float]:
    """사람이 고친 시간이 있으면 그것, 없으면 ASR 시간."""
    s = r.start_sec if r and r.start_sec is not None else line["start_sec"]
    e = r.end_sec if r and r.end_sec is not None else line["end_sec"]
    return s, e


def shown_text(line: dict, r: LineReview | None) -> str:
    """화면에 보이는 문장: 고친 문장 → (한국어가 아닌 대사면) 화면 자막 → ASR 원문."""
    if r and r.text:
        return r.text
    sub = (line.get("subtitle") or {}).get("text")
    return sub if sub and line.get("language") not in (None, "ko") else line["text"]


def job_review(v: Video) -> dict:
    """analyzer 요청 context.review: 지금 사람 검수 전체 (analyzer pipeline/review.py 형식, 12-06).
    analyzer 가 analyzer.json 을 만들 때 한 번에 적용하고 뒤 단계(vlm · voice · highlights · context · shorts)가 그것을 읽는다.
    대사 검수는 ASR 원문(asr_text)과 같이 보내 analyzer 가 원문이 바뀐 대사(asr 다시 실행)의 수정은 건너뛴다.
    판정(verdict)만 한 검수는 analyzer 가 쓰지 않아 뺀다. faces: 사람이 다른 배우로 고친 얼굴 묶음 (드라마 24번) · 컷에서 뺀 얼굴 (31번)."""
    from domain.common.games import cuts

    lines = [{"line_id": r.line_id, "asr_text": r.asr_text, "text": r.text or None, "start_sec": r.start_sec,
              "end_sec": r.end_sec, "removed": r.removed, "merged_into": r.merged_into, "speaker": r.speaker or None}
             for r in v.reviews.order_by("line_id")
             if r.text or r.start_sec is not None or r.end_sec is not None or r.removed or r.speaker]
    added = [{"added_id": a.id, "start_sec": a.start_sec, "end_sec": a.end_sec, "text": a.text, "speaker": a.speaker or None}
             for a in v.lines_added.all()]
    return {"cut_fixes": cuts.job_fixes(v), "lines": lines, "added": added, "faces": _face_fixes(v)}


def _face_fixes(v: Video) -> list[dict]:
    """사람이 고친 등장인물 (드라마) [{face_id, person_id, removed}]: 얼굴 묶음(char-<원래 배우 id>)마다
    person_id = 24번에서 다른 배우로 바꿨으면 그 배우 id (아니면 null), removed = 31번에서 뺀 컷 구간 [[시작, 끝]].
    둘 다 없으면(같은 배우로 확정만 함) analyzer 에 보낼 것이 없어 뺀다 (12-06)."""
    from domain.drama.models import FaceState

    out = []
    for f in v.faces.select_related("cast").order_by("face_id"):
        moved = f.state == FaceState.FIXED and f.cast is not None and f.face_id != f"char-{f.cast.tmdb_person_id}"
        if moved or f.removed_cuts:
            out.append({"face_id": f.face_id, "person_id": f.cast.tmdb_person_id if moved else None,
                        "removed": f.removed_cuts})
    return out


def added_json(a) -> dict:
    """사람이 추가한 대사 하나 → 4번 대사 모양 (id null, added_id). 검수는 그 자리에서 (review)."""
    return {"id": None, "added_id": a.id, "start_sec": a.start_sec, "end_sec": a.end_sec, "language": None,
            "text": a.text, "subtitle": None, "screen": {},
            "review": {"text": None, "reviewed": bool(a.verdict), "verdict": a.verdict or None, "speaker": a.speaker or None,
                       "updated_at": a.updated_at.isoformat()}}

