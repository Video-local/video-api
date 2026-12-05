"""/games·/sources 엔드포인트 (스펙 시트 spec_sheet_lol 1~5번, 8~13번)."""

from django.db import transaction
from django.http import Http404
from drf_spectacular.utils import extend_schema
from rest_framework.decorators import api_view
from rest_framework.response import Response

from core.exceptions import ApiError, get_or_404
from domain.common import bundle, genres, runlog, sources
from domain.common.games import analyzer, cuts, fix, jobs, reviews
from domain.drama.models import DramaEpisode
from domain.esport.models import LolGame
from domain.common.models import CutAdded, CutReview, LineAdded, Video, LineReview
from domain.esport.lol.screen import snapshot, static_values

GAME_NOT_FOUND = "영상을 찾을 수 없습니다"
ROLE_ORDER = ["top", "jungle", "mid", "bot", "support"]


def _video(pk: int) -> Video:
    return get_or_404(Video.objects, pk, GAME_NOT_FOUND)


def _done(v: Video) -> set[str]:
    """결과가 있는 단계 (Video.run_log)."""
    return runlog.done(v)


def _lines(v: Video) -> list[dict]:
    """ASR 원래 대사 (asr 단계가 없으면 404): 원본 analyzer.json 의 대사 (Video.original_lines, 없으면 results 의 대사)."""
    if "asr" not in _done(v):
        raise Http404("대사 분석 결과가 없습니다")
    return v.original_lines or bundle.lines(v.results)


def _teams(v: Video):
    if v.genre != "lol":
        return None
    t = LolGame.of(v).header.get("teams") or {}
    if not (t.get("blue") and t.get("red")):
        return None
    return {"blue": t["blue"]["name"], "red": t["red"]["name"]}


def _match(v: Video):
    """2번 응답의 경기 정보. analyzer 가 만든 헤더(esport.LolGame.header)를 응답 모양으로 옮기기만 한다."""
    if v.genre != "lol":
        return None
    h = LolGame.of(v).header
    if not h.get("match"):
        return None
    m = h["match"]
    sides = {}
    for side in ("blue", "red"):
        players = {p["role"]: {"name": p["name"], "champion": (p.get("champion") or {}).get("name") or None,
                               "champion_ko": (p.get("champion") or {}).get("ko") or None}
                   for p in h.get("players", []) if p["side"] == side}
        sides[side] = {"team": ((h.get("teams") or {}).get(side) or {}).get("name"),
                       "players": {r: players[r] for r in ROLE_ORDER if r in players}}
    return {"opgg_id": m.get("opgg_id"), "name": m.get("name"),
            "tournament": f"{m.get('league') or ''} {m.get('year') or ''}".strip(), "stage": m.get("stage"),
            "date": m.get("begin_at"), "game": m.get("set"), "score": m.get("score"),
            "winner": (h.get("result") or {}).get("winner"), "video_url": m.get("video_url"),
            "source_url": m.get("source_url"), **sides}


def _stages(v: Video):
    logged = runlog.stages(v)
    out = []
    for s in genres.of(v.genre).stages:
        x = logged.get(s)
        if x and x["status"] == "done":
            out.append({"stage": s, "status": "done", "elapsed_sec": x["elapsed_sec"]})
        elif x:  # 결과는 있지만 실패 (op.gg·TMDB·LLM 못 씀 등). 이유를 같이 준다
            out.append({"stage": s, "status": "failed", "elapsed_sec": None, "error": x["error"]})
        else:
            out.append({"stage": s, "status": "pending", "elapsed_sec": None})
    return out


def _summary(v: Video) -> dict:
    return {"id": v.id, "title": v.title, "genre": v.genre, "episode": DramaEpisode.of(v).episode, "language": v.language, "duration_sec": v.duration,
            "teams": _teams(v), "analyze_status": v.analyze_status}


def _detail(v: Video, job: dict | None) -> dict:
    progress = None
    if job:
        progress = {"current_stage": job.get("current_stage"), "stages": job.get("stages"),
                    "elapsed_sec": job.get("elapsed_sec")}
    return {**_summary(v), "video": v.video_name or None,
            "video_url": sources.file_url(v.playback_name or v.video_name), "stages": _stages(v),
            "progress": progress, "error": v.error or None, "match": _match(v)}


def _genre_stages(raw, genre: str) -> list[str]:
    """요청 단계 → 실행할 단계 (장르 runnable 순서). 안 주면(null) 장르 기본 단계.

    Raises:
        ApiError: 빈 목록이거나 그 장르에서 실행할 수 없는 단계 (400).
    """
    g = genres.of(genre)
    stages = raw if isinstance(raw, list) else list(g.default)
    bad = [s for s in stages if s not in g.runnable]
    if not stages or bad:
        raise ApiError(f"{g.key} 영상의 stages 는 {list(g.runnable)} 중에서 고릅니다: {bad or '없음'}")
    return [s for s in g.runnable if s in stages]


def _episode(data):
    """드라마 회차: 없으면 None, 1 이상 정수만."""
    ep = data.get("episode")
    if ep in (None, ""):
        return None
    if isinstance(ep, (bool, float)):
        raise ApiError("episode 는 1 이상 정수여야 합니다")
    try:
        ep = int(ep)
    except (TypeError, ValueError) as e:
        raise ApiError("episode 는 1 이상 정수여야 합니다") from e
    if ep < 1:
        raise ApiError("episode 는 1 이상 정수여야 합니다")
    return ep


def _tmdb_query(data) -> str:
    q = data.get("tmdb_query")
    if q in (None, ""):
        return ""
    if not isinstance(q, str) or len(q.strip()) > 200:
        raise ApiError("tmdb_query 는 200자 이하 문자열이어야 합니다")
    return q.strip()


def _match_set(data) -> tuple[int, int] | None:
    """요청의 match(op.gg 경기 번호)·set. 둘 다 없으면 None. 경기 정보는 analyzer header 단계가 만든다."""
    match_no, set_no = data.get("match"), data.get("set")
    if match_no in (None, "") and set_no in (None, ""):
        return None
    try:
        match_no, set_no = int(match_no), int(set_no)
    except (TypeError, ValueError) as e:
        raise ApiError("match 와 set 은 숫자여야 합니다") from e
    if match_no <= 0 or set_no <= 0:
        raise ApiError("match 와 set 은 1 이상입니다")
    return match_no, set_no


@extend_schema(methods=["GET"], tags=["games"], summary="1. 세트 영상 목록")
@extend_schema(methods=["POST"], tags=["games"], summary="8. 세트 영상 등록 + 분석 시작")
@api_view(["GET", "POST"])
def game_list(request):
    if request.method == "GET":
        qs = Video.objects.select_related("lol", "drama")
        for v in qs:
            jobs.refresh(v)
        return Response([_summary(v) for v in qs])

    data = request.data
    name = data.get("video") or ""
    source = next((s for s in sources.list_videos() if s["name"] == name), None)
    if source is None:
        raise ApiError(f"영상이 없습니다: {name}", 404)
    if not source["selectable"]:
        raise ApiError(f"고를 수 없는 영상입니다: {source.get('reason')}")
    language = data.get("language") or "ko"
    if language not in ("ko", "en"):
        raise ApiError("language 는 ko 또는 en 입니다")
    asked_genre = data.get("genre") or None
    known = genres.all()
    if asked_genre is not None and asked_genre not in known:
        raise ApiError(f"genre 는 {', '.join(known)} 중 하나입니다")
    episode, tmdb_query = _episode(data), _tmdb_query(data)
    match_set = _match_set(data)
    work_name = name.rsplit(".", 1)[0]
    with transaction.atomic():
        v, created = Video.objects.get_or_create(work_name=work_name, defaults={"title": work_name})
        if v.analyze_status == "running":
            raise ApiError("이미 분석 중입니다", 409)
        genre = asked_genre or ("lol" if created else v.genre)  # 다시 올릴 때 genre 를 안 주면 원래 장르 그대로
        stages = _genre_stages(data.get("stages"), genre)
        if genre != "lol":
            match_set = None
        if match_set and "header" not in stages:  # 경기·세트를 주면 경기 정보부터 만든다
            stages = ["header", *stages]
        v.title = (data.get("title") or "").strip() or v.title
        v.language, v.video_name, v.genre = language, name, genre
        v.save()
        if genre != "lol":  # LoL 로 올렸던 영상을 다른 장르로 다시 올리면 경기 정보를 지운다
            LolGame.objects.filter(video=v).delete()
        if match_set:
            LolGame.objects.update_or_create(video=v, defaults=dict(zip(("opgg_match", "set_number"), match_set)))
        if genre == "drama":
            ep = DramaEpisode.of(v)
            ep.episode = episode if episode is not None else ep.episode
            ep.tmdb_query = tmdb_query or ep.tmdb_query
            ep.save()
        # 같은 트랜잭션 안에서 시작: 작업을 못 맡기면(단계·작품 이름 400, analyzer 502) 위에서 바꾼 장르·지운 LoL 경기 정보도
        # 되돌린다 (코드 리뷰 12-02. 전에는 오류를 돌려주면서 바뀐 것은 남았다)
        jobs.start(v, stages)
    return Response(_detail(v, None), status=201)


@extend_schema(tags=["games"], summary="2. 세트 상세 + 단계 상태 + 경기 정보 (분석 중이면 진행 상태)")
@api_view(["GET"])
def game_detail(request, pk: int):
    v = _video(pk)
    job = jobs.refresh(v)
    return Response(_detail(v, job))


@extend_schema(tags=["games"], summary="9. 단계 다시 실행")
@api_view(["POST"])
def game_analyze(request, pk: int):
    v = _video(pk)
    jobs.refresh(v)
    jobs.start(v, _genre_stages(request.data.get("stages"), v.genre))
    return Response(_detail(v, None), status=202)


@extend_schema(tags=["games"], summary="10. 분석 중지")
@api_view(["POST"])
def game_cancel(request, pk: int):
    v = _video(pk)
    if v.analyze_status == "running" and v.job_id:
        analyzer.cancel_job(v.job_id)
    return Response(_detail(v, jobs.refresh(v)))


@extend_schema(tags=["games"], summary="장르 정의 (장르별 보이는 단계 · 실행할 수 있는 단계 · 기본 단계)")
@api_view(["GET"])
def genre_list(request):
    return Response([g.as_json() for g in genres.all().values()])


@extend_schema(tags=["games"], summary="12. 고를 수 있는 원본 영상 목록")
@api_view(["GET"])
def source_list(request):
    registered = {v.video_name: v.id for v in Video.objects.exclude(video_name="")}
    by_work = {v.work_name: v.id for v in Video.objects.all()}
    out = []
    for s in sources.list_videos():
        game_id = registered.get(s["name"]) or by_work.get(s["name"].rsplit(".", 1)[0])
        out.append({**s, "game_id": game_id})
    return Response(out)


def _float_param(request, name):
    raw = request.query_params.get(name)
    if raw in (None, ""):
        return None
    try:
        return float(raw)
    except ValueError as e:
        raise ApiError(f"{name} 는 숫자여야 합니다") from e


def _drama_screen(v: Video):
    """드라마 대사의 화면 정보: 말한 사람·화면에 있던 인물 (analyzer.json 대사 칸 {id, name}, 배역·배우는 DB 출연진 Cast 에서 char id 로).
    → line → {speaker: {id, role, actor} | None, speaker_score, speaker_source, voice_group, on_screen: [{id, role, actor}]}"""
    people = {f"char-{c.tmdb_person_id}": {"id": f"char-{c.tmdb_person_id}", "role": c.role, "actor": c.actor} for c in v.cast.all()}
    who = lambda cid: people.get(cid) or {"id": cid, "role": None, "actor": None}

    def screen(ln):
        sp = ln.get("speaker") or {}  # {id, source, score}
        return {"speaker": who(sp["id"]) if sp.get("id") else None, "speaker_score": sp.get("score"),
                "speaker_source": sp.get("source"),  # human(사람) · voice(목소리 묶음) · face(화면에 한 명)
                "voice_group": ln.get("voice_group"),  # 목소리 묶음 id voice-NN (voice 단계)
                "on_screen": [who(bundle.person(c)) for c in ln.get("on_screen") or []]}
    return screen


@extend_schema(methods=["GET"], tags=["games"],
               summary="4. 대사 + 그 시점 화면 정보(LoL 경기 시간·킬·선수, 드라마 말한 사람·화면 인물) + 검수 (+ 사람이 추가한 대사)")
@extend_schema(methods=["POST"], tags=["games"], summary="26. 대사 추가 (ASR 가 놓친 대사)")
@api_view(["GET", "POST"])
def game_lines(request, pk: int):
    if request.method == "POST":
        return _line_add(request, pk)
    v = _video(pk)
    lines = _lines(v)
    runs = (bundle.header(v.results).get("screen") or {}).get("runs") or []
    statics = static_values(runs)
    drama = _drama_screen(v) if v.genre == "drama" else None
    lo, hi = _float_param(request, "from_sec"), _float_param(request, "to_sec")
    checked = reviews.current(v, lines)
    out = []
    for line in lines:
        if (lo is not None and line["start_sec"] < lo) or (hi is not None and line["start_sec"] > hi):
            continue
        mid = (line["start_sec"] + line["end_sec"]) / 2
        out.append({"id": line["id"], "start_sec": line["start_sec"], "end_sec": line["end_sec"],
                    "language": line.get("language"), "text": line["text"],
                    "subtitle": (line.get("subtitle") or {}).get("text"),  # 드라마: 한국어가 아닌 대사의 화면 한국어 자막 (없으면 null)
                    "screen": drama(line) if drama else snapshot(runs, mid, statics) if runs else {},
                    "review": reviews.as_json(checked.get(line["id"]))})
    for a in v.lines_added.all():  # 사람이 추가한 대사 (26번): id null · added_id, 시간순으로 섞는다
        if (lo is None or a.start_sec >= lo) and (hi is None or a.start_sec <= hi):
            out.append(reviews.added_json(a))
    out.sort(key=lambda x: x["start_sec"])
    return Response(out)


def _speaker_ok(v: Video, speaker) -> None:
    cast = {f"char-{c.tmdb_person_id}" for c in v.cast.all()}  # DB 출연진 (show.json 을 저장할 때 채움)
    if not isinstance(speaker, str) or (speaker and speaker not in cast):
        raise ApiError("speaker 는 이 영상 출연진 id(char-<배우 id>) 또는 빈 문자열입니다")


def _added_fields(data, a: LineAdded | None = None) -> dict:
    """26·27번 본문 검사. a 가 있으면(27번) 준 칸만."""
    out = {}
    for k in ("start_sec", "end_sec"):
        if k in data or a is None:
            x = data.get(k)
            if k == "end_sec" and x is None and a is None:
                continue
            if isinstance(x, bool) or not isinstance(x, (int, float)) or x < 0:
                raise ApiError(f"{k} 는 0 이상의 숫자입니다")
            out[k] = float(x)
    start = out.get("start_sec", a.start_sec if a else None)
    out.setdefault("end_sec", a.end_sec if a else start + 2.0)  # 끝을 안 주면 시작 + 2초
    if out["end_sec"] <= start:
        raise ApiError("end_sec 는 start_sec 보다 커야 합니다")
    if "text" in data or a is None:
        text = data.get("text")
        if not isinstance(text, str) or not text.strip():
            raise ApiError("text 는 비어 있지 않은 문자열이어야 합니다")
        out["text"] = text.strip()
    if "verdict" in data:
        if data["verdict"] not in (None, "", "pass", "fail"):
            raise ApiError("verdict 는 pass, fail, null 중 하나입니다")
        out["verdict"] = data["verdict"] or ""
    return out


def _line_add(request, pk: int):
    v = _video(pk)
    if "asr" not in _done(v):
        raise Http404("대사 결과가 없습니다")
    fields = _added_fields(request.data)
    speaker = request.data.get("speaker") or ""
    if speaker:
        _speaker_ok(v, speaker)
    a = LineAdded.objects.create(video=v, speaker=speaker, **fields)
    fix.schedule(v)
    return Response(reviews.added_json(a), status=201)


@extend_schema(tags=["games"], summary="27. 추가한 대사 고치기 (문장 · 시간 · 통과·불통 · 말한 사람)")
@api_view(["POST"])
def game_line_added(request, pk: int, added_id: int):
    v = _video(pk)
    a = v.lines_added.filter(pk=added_id).first()
    if a is None:
        raise Http404("추가한 대사를 찾을 수 없습니다")
    if not any(k in request.data for k in ("start_sec", "end_sec", "text", "verdict", "speaker")):
        raise ApiError("start_sec · end_sec · text · verdict · speaker 중 하나는 보내야 합니다")
    fields = _added_fields(request.data, a)
    if "speaker" in request.data:
        _speaker_ok(v, request.data["speaker"])
        fields["speaker"] = request.data["speaker"]
    for k, x in fields.items():
        setattr(a, k, x)
    a.save()
    fix.schedule(v)
    return Response(reviews.added_json(a))


@extend_schema(tags=["games"], summary="28. 추가한 대사 지우기")
@api_view(["POST"])
def game_line_added_remove(request, pk: int, added_id: int):
    v = _video(pk)
    a = v.lines_added.filter(pk=added_id).first()
    if a is None:
        raise Http404("추가한 대사를 찾을 수 없습니다")
    a.delete()
    fix.schedule(v)
    return Response({"added_id": added_id, "removed": True})


@extend_schema(tags=["games"], summary="13. 대사 검수 저장 (고친 문장, 통과·불통 verdict, 드라마 말한 사람 speaker, 고친 시간 start_sec·end_sec, 지움 표시 removed)")
@api_view(["POST"])
def game_line_review(request, pk: int, line_id: int):
    v = _video(pk)
    line = next((x for x in _lines(v) if x["id"] == line_id), None)
    if line is None:
        raise Http404("대사를 찾을 수 없습니다")
    if "reviewed" in request.data:  # 예전 O/X: 조용히 무시하면 예전 클라이언트가 통과로 저장된 줄 안다
        raise ApiError("reviewed 는 12-06 부터 받지 않습니다 (verdict 를 보내세요)")
    text, speaker = request.data.get("text"), request.data.get("speaker")
    has_verdict = "verdict" in request.data
    verdict = request.data.get("verdict")
    removed = request.data.get("removed")
    times = {k: request.data[k] for k in ("start_sec", "end_sec") if k in request.data}
    if text is None and speaker is None and not has_verdict and removed is None and not times:
        raise ApiError("text · verdict · speaker · start_sec · end_sec · removed 중 하나는 보내야 합니다")
    for k, x in times.items():  # null 이면 ASR 시간으로 되돌림
        if x is not None and (isinstance(x, bool) or not isinstance(x, (int, float)) or x < 0):
            raise ApiError(f"{k} 는 0 이상의 숫자 또는 null 입니다")
    if removed is not None and not isinstance(removed, bool):
        raise ApiError("removed 는 true 또는 false 입니다")
    if has_verdict and verdict not in (None, "", "pass", "fail"):
        raise ApiError("verdict 는 pass, fail, null 중 하나입니다")
    if speaker is not None:  # 드라마: 말한 사람 (출연진 id, "" 이면 지움)
        _speaker_ok(v, speaker)
    if text is not None and (not isinstance(text, str) or not text.strip()):
        raise ApiError("text 는 비어 있지 않은 문자열이어야 합니다")
    r = _review_of(v, line)  # 처음 검수하거나 asr 를 다시 돌려 원문이 바뀜 → 새로 시작
    if text is not None:
        text = text.strip()
        r.text = "" if text == line["text"] else text  # 원문과 같으면 안 고친 것
    if has_verdict:  # 통과·불통 (12-04, 컷 검수와 같은 방식)
        r.verdict = verdict or ""
        r.reviewed = bool(r.verdict)
    if speaker is not None:
        r.speaker = speaker
    for k, x in times.items():
        setattr(r, k, None if x is None else float(x))
    if times and reviews.span(line, r)[1] <= reviews.span(line, r)[0]:
        raise ApiError("end_sec 는 start_sec 보다 커야 합니다")
    if removed is not None:
        r.removed = removed
        if not removed:  # 그냥 되살리기: 합친 기록도 지움 (앞 대사는 그대로. 앞 대사까지 되돌리려면 30번 풀기)
            r.merged_into = r.pre_merge = None
    r.save()
    fix.schedule(v)
    return Response({"id": line_id, "text": line["text"], "review": reviews.as_json(r)})


def _review_of(v: Video, line: dict, cur: dict[int, LineReview] | None = None) -> LineReview:
    """지금 검수 (없거나 asr 를 다시 돌려 원문이 바뀌었으면 새로). cur 는 reviews.current 결과 (여러 대사를 볼 때 한 번만 읽기)."""
    r = (reviews.current(v, [line]) if cur is None else cur).get(line["id"])
    if r is None:
        r = LineReview.objects.filter(video=v, line_id=line["id"]).first() or LineReview(video=v, line_id=line["id"])
        r.asr_text, r.text, r.reviewed, r.verdict, r.speaker = line["text"], "", False, "", ""
        r.start_sec = r.end_sec = r.merged_into = r.pre_merge = None
        r.removed = False
    return r


def _lock_reviews(v: Video) -> None:
    """합치기 · 풀기는 읽고 확인하고 저장하는 동안 이 영상의 검수 행을 잠근다 (탭 두 개 · 두 번 누르기).
    sqlite 는 select_for_update 를 무시하지만 transaction_mode=IMMEDIATE 라 트랜잭션 시작에서 쓰기 잠금을 잡는다."""
    list(LineReview.objects.select_for_update().filter(video=v).values_list("id", flat=True))


@extend_schema(tags=["games"], summary="29. 대사를 다음 대사와 합치기 (잘려 나온 대사 잇기)")
@api_view(["POST"])
def game_line_merge(request, pk: int, line_id: int):
    """앞 대사(line_id)에 지우지 않은 다음 ASR 대사(사람이 고친 시간 기준 순서)를 붙인다: 앞 대사 문장 = 두 문장,
    끝 = 다음 대사 끝, 말한 사람이 없으면 다음 대사 것. 다음 대사는 지움 표시(merged_into = 앞 대사 id).
    사이에 사람이 추가한 대사가 있거나 두 대사의 말한 사람이 다르면 400. 분석 결과는 그대로.
    앞 대사의 원래 값과 합친 순서(seq)는 다음 대사 검수의 pre_merge 에 남겨 30번 풀기가 되돌린다."""
    v = _video(pk)
    lines = _lines(v)
    with transaction.atomic():
        _lock_reviews(v)
        cur = reviews.current(v, lines)
        lines = sorted(lines, key=lambda x: (reviews.span(x, cur.get(x["id"]))[0], x["id"]))
        i = next((k for k, x in enumerate(lines) if x["id"] == line_id), None)
        if i is None:
            raise Http404("대사를 찾을 수 없습니다")
        a_line = lines[i]
        a = _review_of(v, a_line, cur)
        if a.removed:
            raise ApiError("지운 대사에는 합칠 수 없습니다")
        b_line = next((x for x in lines[i + 1:] if not (cur.get(x["id"]) and cur[x["id"]].removed)), None)
        if b_line is None:
            raise ApiError("합칠 다음 대사가 없습니다")
        b = _review_of(v, b_line, cur)
        a_start, b_start = reviews.span(a_line, a)[0], reviews.span(b_line, b)[0]
        if v.lines_added.filter(start_sec__gt=a_start, start_sec__lt=b_start).exists():
            raise ApiError("두 대사 사이에 추가한 대사가 있어 합칠 수 없습니다")
        if a.speaker and b.speaker and a.speaker != b.speaker:
            raise ApiError("말한 사람이 다른 대사는 합칠 수 없습니다")
        seq = 1 + max((r.pre_merge.get("seq", 0) for r in cur.values()
                       if r.removed and r.merged_into == line_id and r.pre_merge), default=0)
        before = {"text": a.text, "end_sec": a.end_sec, "speaker": a.speaker}
        text = f"{reviews.shown_text(a_line, a)} {reviews.shown_text(b_line, b)}".strip()
        a.text = "" if text == a_line["text"] else text
        a.end_sec = max(reviews.span(a_line, a)[1], reviews.span(b_line, b)[1])
        a.speaker = a.speaker or b.speaker  # 다음 대사의 말한 사람이 voice 이름표에서 빠지지 않게
        b.removed, b.merged_into = True, line_id
        b.pre_merge = {**before, "seq": seq, "merged_text": a.text, "merged_end": a.end_sec, "merged_speaker": a.speaker}
        a.save()
        b.save()
    fix.schedule(v)
    return Response({"line": {"id": line_id, "text": a_line["text"], "review": reviews.as_json(a)},
                     "merged": {"id": b_line["id"], "text": b_line["text"], "review": reviews.as_json(b)}})


def _mmss(sec: float) -> str:
    return f"{int(sec // 60)}:{int(sec % 60):02d}"


@extend_schema(tags=["games"], summary="30. 합친 대사 풀기 (29번 되돌리기)")
@api_view(["POST"])
def game_line_unmerge(request, pk: int, line_id: int):
    """앞 대사에 합쳐져 지운 대사(line_id)를 되살리고 앞 대사를 합치기 전으로: 앞 대사의 문장 · 끝 시간 · 말한 사람이
    합친 뒤 값 그대로면 합치기 전 값으로, 합친 뒤 사람이 또 고친 칸은 그대로 둔다. 두 대사를 한 번에 저장.
    - 같은 앞 대사에 이 대사보다 나중에 합친 대사(pre_merge.seq 순)가 있거나 앞 대사가 다시 다른 대사에 합쳐져
      있으면 400 (그냥 되살리면 문장이 두 번 보임, 메시지에 먼저 풀 대사 시간)
    - 앞 대사(또는 그 검수)가 없으면(asr 를 다시 돌림) 그냥 되살린다 (응답 line 은 null)"""
    v = _video(pk)
    lines = _lines(v)
    by = {x["id"]: x for x in lines}
    if line_id not in by:
        raise Http404("대사를 찾을 수 없습니다")
    with transaction.atomic():
        _lock_reviews(v)
        cur = reviews.current(v, lines)
        b_line = by[line_id]
        b = cur.get(line_id)
        if not (b and b.removed and b.merged_into):
            raise ApiError("앞 대사에 합쳐진 대사가 아닙니다")
        a_line = by.get(b.merged_into)
        a = cur.get(a_line["id"]) if a_line else None  # 검수가 없거나 asr 를 다시 돌려 안 맞으면 되돌릴 것이 없음
        merged = a is not None and bool(b.pre_merge)  # 29번은 늘 pre_merge 를 남긴다
        if merged:
            if a.removed and a.merged_into:
                raise ApiError(f"앞 대사({_mmss(reviews.span(a_line, a)[0])})도 다른 대사에 합쳐져 있습니다. 그 합치기부터 푸세요")

            later = sorted((x.pre_merge["seq"], reviews.span(by[i], x)[0]) for i, x in cur.items()
                           if i != line_id and i in by and x.removed and x.merged_into == a_line["id"]
                           and x.pre_merge and x.pre_merge["seq"] > b.pre_merge["seq"])
            if later:  # 합친 순서(seq)로 나중 것부터
                raise ApiError(f"이 대사보다 나중에 합친 대사({_mmss(later[-1][1])})부터 푸세요")
            _restore_front(a_line, a, b)
        b.removed, b.merged_into, b.pre_merge = False, None, None
        if merged:
            a.save()
        b.save()
    fix.schedule(v)
    out = {"merged": {"id": line_id, "text": b_line["text"], "review": reviews.as_json(b)}}
    out["line"] = {"id": a_line["id"], "text": a_line["text"], "review": reviews.as_json(a)} if a is not None else None
    return Response(out)


def _restore_front(a_line: dict, a: LineReview, b: LineReview) -> None:
    """앞 대사 a 를 합치기 전으로 (합친 뒤 값 그대로인 칸만)."""
    merged_end = a.end_sec
    pm = b.pre_merge
    if a.text == pm["merged_text"]:
        a.text = pm["text"]
    if a.end_sec == pm["merged_end"]:
        a.end_sec = pm["end_sec"]
    if a.speaker == pm["merged_speaker"]:
        a.speaker = pm["speaker"]
    valid = lambda: reviews.span(a_line, a)[1] > reviews.span(a_line, a)[0]
    if not valid():
        a.end_sec = None  # 되돌린 끝이 (그 뒤 고친) 시작보다 앞이면 ASR 끝
    if not valid():
        a.end_sec = merged_end  # ASR 끝도 시작보다 앞이면 합친 뒤 끝 그대로 (13번이 거절하는 끝 <= 시작을 만들지 않음)


@extend_schema(tags=["games"], summary="19. 장면 전환 검수·수정 목록 (+ 추가한 전환)")
@api_view(["GET"])
def game_cut_reviews(request, pk: int):
    v = _video(pk)
    trans = cuts.transitions(v)
    reviews = cuts.current(v, trans)
    added = list(v.cut_added.all())
    return Response({"transitions": trans,  # 원래 감지한 전환 (검수 대상, 12-02. 전에는 ui 가 analyzer.json header 에서 읽음)
                     "reviews": [cuts.as_json(r) for r in reviews.values()],
                     "added": [cuts.added_json(a) for a in added], "summary": cuts.summary(trans, reviews, len(added))})


@extend_schema(tags=["games"], summary="20. 장면 전환 검수·수정 저장 (verdict · fix, null 이면 지움)")
@api_view(["POST"])
def game_cut_review(request, pk: int, transition_id: int):
    v = _video(pk)
    trans = cuts.transitions(v)
    tr = next((t for t in trans if t["id"] == transition_id), None)
    if tr is None:
        raise Http404("장면 전환을 찾을 수 없습니다")
    if "verdict" not in request.data and "fix" not in request.data:
        raise ApiError("verdict 나 fix 중 하나는 보내야 합니다")
    r = cuts.current(v, trans).get(transition_id)
    if r is None:  # 처음이거나 segments 를 다시 돌려 원래 전환이 바뀜 → 새로 시작
        r = CutReview.objects.filter(video=v, transition_id=transition_id).first() or CutReview(video=v, transition_id=transition_id)
        r.verdict, r.fix_start_sec, r.fix_end_sec, r.fix_kind, r.removed = "", None, None, "", False
    r.start_sec, r.kind = tr["start_sec"], tr["kind"]
    if "verdict" in request.data:
        verdict = request.data.get("verdict")
        if verdict not in (None, "pass", "fail"):
            raise ApiError("verdict 는 pass, fail, null 중 하나입니다")
        r.verdict = verdict or ""
    if "fix" in request.data:
        cut_fix = cuts.parse_fix(request.data.get("fix"), tr)
        moved = cut_fix["fix_start_sec"] is not None and (cut_fix["fix_start_sec"], cut_fix["fix_end_sec"]) != (tr["start_sec"], tr["end_sec"])
        if moved and cuts.occupied(v, trans, cut_fix["fix_start_sec"], cut_fix["fix_end_sec"], exclude=transition_id):
            raise ApiError("이미 전환이 있는 시각입니다")
        for k, val in cut_fix.items():
            setattr(r, k, val)
    if not r.verdict and cuts.fix_of(r) is None:  # 판정도 수정도 없으면 지운다
        if r.pk:
            r.delete()
        saved = None
    else:
        r.save()
        saved = r
    fix.schedule(v)
    reviews = cuts.current(v, trans)
    return Response({"transition_id": transition_id, "verdict": (saved.verdict or None) if saved else None,
                     "fix": cuts.fix_of(saved) if saved else None,
                     "summary": cuts.summary(trans, reviews, v.cut_added.count())})


@extend_schema(tags=["games"], summary="21. 장면 전환 추가 (놓친 전환)")
@api_view(["POST"])
def game_cut_add(request, pk: int):
    v = _video(pk)
    trans = cuts.transitions(v)
    if not trans:
        raise Http404("장면 전환 결과가 없습니다")
    start, end, kind = cuts.parse_added(request.data)
    if cuts.occupied(v, trans, start, end):
        raise ApiError("이미 전환이 있는 시각입니다")
    a = CutAdded.objects.create(video=v, start_sec=start, end_sec=end, kind=kind)
    fix.schedule(v)
    return Response({"id": a.id, "start_sec": a.start_sec, "end_sec": a.end_sec, "kind": a.kind,
                     "summary": cuts.summary(trans, cuts.current(v, trans), v.cut_added.count())}, status=201)


@extend_schema(tags=["games"], summary="22. 추가한 장면 전환 지우기")
@api_view(["POST"])
def game_cut_added_remove(request, pk: int, added_id: int):
    v = _video(pk)
    a = v.cut_added.filter(pk=added_id).first()
    if a is None:
        raise Http404("추가한 전환을 찾을 수 없습니다")
    a.delete()
    fix.schedule(v)
    trans = cuts.transitions(v)
    return Response({"id": added_id, "removed": True,
                     "summary": cuts.summary(trans, cuts.current(v, trans), v.cut_added.count())})


@extend_schema(tags=["games"], summary="5. 분석 결과 원본 (analyzer.json)")
@api_view(["GET"])
def game_analysis(request, pk: int):
    data = bundle.valid(_video(pk).results)
    if not data:
        raise Http404("분석 결과가 없습니다")
    return Response(data)
