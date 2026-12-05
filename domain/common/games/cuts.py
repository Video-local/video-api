"""장면 전환 사람 검수 (CutReview · CutAdded): 컷 탭에서 전환마다 통과·불통과 수정을 저장하고, 놓친 전환을 추가한다
(스펙 19~22번). 수정과 추가는 분석을 돌릴 때마다 context.review.cut_fixes 로 analyzer 에 넘긴다 (job_fixes, reviews.job_review)."""

from core.exceptions import ApiError
from domain.common import bundle
from domain.common.models import CutAdded, CutReview, Video

SAME_SEC = 0.05  # analyzer pipeline/game/cut_fixes.py 의 SAME_SEC 와 같다
KINDS = ("cut", "dissolve", "wipe")


def transitions(v: Video) -> list[dict]:
    """segments 단계가 감지한 원래 전환 목록 [{id, start_sec, end_sec, kind, black}] (Video.transitions: 드라마 cuts.json ·
    LoL analyzer.json header.transitions, 결과를 저장할 때 옮김). 예전에 저장한 행은 analyzer.json header 에서."""
    return v.transitions or bundle.header(v.results).get("transitions") or []


def current(v: Video, trans: list[dict]) -> dict[int, CutReview]:
    """{전환 id: 검수}. segments 를 다시 돌려 시각·종류가 바뀐 전환의 검수는 빠진다."""
    by_id = {t["id"]: t for t in trans}
    out = {}
    for r in v.cut_reviews.all():
        t = by_id.get(r.transition_id)
        if t and t["kind"] == r.kind and abs(t["start_sec"] - r.start_sec) <= SAME_SEC:
            out[r.transition_id] = r
    return out


def fix_of(r: CutReview) -> dict | None:
    if r.removed:
        return {"removed": True}
    if r.fix_start_sec is None:
        return None
    return {"start_sec": r.fix_start_sec, "end_sec": r.fix_end_sec, "kind": r.fix_kind}


def summary(trans: list[dict], reviews: dict[int, CutReview], n_added: int) -> dict:
    n_pass = sum(r.verdict == CutReview.Verdict.PASS for r in reviews.values())
    n_fail = sum(r.verdict == CutReview.Verdict.FAIL for r in reviews.values())
    return {"total": len(trans), "pass": n_pass, "fail": n_fail, "unchecked": len(trans) - n_pass - n_fail,
            "fixed": sum(fix_of(r) is not None for r in reviews.values()), "added": n_added}


def as_json(r: CutReview) -> dict:
    return {"transition_id": r.transition_id, "verdict": r.verdict or None, "fix": fix_of(r),
            "updated_at": r.updated_at.isoformat()}


def added_json(a: CutAdded) -> dict:
    return {"id": a.id, "start_sec": a.start_sec, "end_sec": a.end_sec, "kind": a.kind,
            "updated_at": a.updated_at.isoformat()}


def parse_fix(raw, tr: dict) -> dict:
    """20번 fix 본문 → CutReview 수정 칸 값 {fix_start_sec, fix_end_sec, fix_kind, removed}. null 이면 지운 값.
    안 보낸 값은 원래 값, end_sec 를 안 보내면 원래 길이를 유지한다. 원래와 똑같으면 지운 값으로 본다.

    Raises:
        ApiError: 모양이나 값이 잘못됨 (400).
    """
    cleared = {"fix_start_sec": None, "fix_end_sec": None, "fix_kind": "", "removed": False}
    if raw is None:
        return cleared
    if not isinstance(raw, dict):
        raise ApiError("fix 는 객체나 null 입니다")
    if raw.get("removed") is True:
        return {**cleared, "removed": True}
    if not {"start_sec", "end_sec", "kind"} & raw.keys():
        raise ApiError("fix 에는 start_sec, end_sec, kind 중 하나나 removed: true 가 있어야 합니다")
    start = round(_sec(raw.get("start_sec", tr["start_sec"]), "start_sec"), 3)
    end = round(_sec(raw.get("end_sec", start + (tr["end_sec"] - tr["start_sec"])), "end_sec"), 3)
    kind = raw.get("kind", tr["kind"])
    if end < start:
        raise ApiError("end_sec 는 start_sec 보다 작을 수 없습니다")
    if kind not in KINDS:
        raise ApiError(f"kind 는 {', '.join(KINDS)} 중 하나입니다")
    if abs(start - tr["start_sec"]) < 1e-6 and abs(end - tr["end_sec"]) < 1e-6 and kind == tr["kind"]:
        return cleared
    return {**cleared, "fix_start_sec": start, "fix_end_sec": end, "fix_kind": kind}


def parse_added(body: dict) -> tuple[float, float, str]:
    """21번 본문 → (start_sec, end_sec, kind). Raises: ApiError (400)."""
    if "start_sec" not in body:
        raise ApiError("start_sec 를 보내야 합니다")
    start = round(_sec(body["start_sec"], "start_sec"), 3)
    end = round(_sec(body.get("end_sec", start), "end_sec"), 3)
    kind = body.get("kind") or "cut"
    if end < start:
        raise ApiError("end_sec 는 start_sec 보다 작을 수 없습니다")
    if kind not in KINDS:
        raise ApiError(f"kind 는 {', '.join(KINDS)} 중 하나입니다")
    return start, end, kind


def occupied(v: Video, trans: list[dict], start: float, end: float, exclude: int | None = None) -> bool:
    """[start, end] 가 지금 보이는 전환(수정 반영, 지운 것 제외)이나 추가한 전환과 SAME_SEC 안에서 겹치는가.
    exclude 는 빼고 볼 전환 번호 (그 전환을 옮길 때 자기 자신과 겹친다고 보지 않게)."""
    reviews = current(v, trans)
    spans = []
    for t in trans:
        if t["id"] == exclude:
            continue
        f = fix_of(reviews[t["id"]]) if t["id"] in reviews else None
        if f and f.get("removed"):
            continue
        spans.append((f["start_sec"], f["end_sec"]) if f else (t["start_sec"], t["end_sec"]))
    spans += [(a.start_sec, a.end_sec) for a in v.cut_added.all()]
    return any(start <= b + SAME_SEC and end >= a - SAME_SEC for a, b in spans)


def job_fixes(v: Video) -> list[dict]:
    """analyzer context.review.cut_fixes: 지금 segments 와 맞는 수정 + 추가한 전환 (pipeline/game/cut_fixes.py 형식)."""
    out = []
    for r in current(v, transitions(v)).values():
        f = fix_of(r)
        if f:
            out.append({"transition_id": r.transition_id, "orig_start_sec": r.start_sec, "orig_kind": r.kind, **f})
    out += [{"transition_id": None, "start_sec": a.start_sec, "end_sec": a.end_sec, "kind": a.kind}
            for a in v.cut_added.all()]
    return out


def _sec(value, name: str) -> float:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or value < 0:
        raise ApiError(f"{name} 는 0 이상의 숫자입니다")
    return float(value)
