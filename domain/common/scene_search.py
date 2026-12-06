"""장면 검색 (12-04): 문장 → 조건 → 장면. 장르와 상관없이 같은 순서 (docs/scene_index/README.md).

1. parse: LLM 이 문장을 조건으로 바꾼다. 입력은 문장, 그 장르의 값 목록(scene_vocab), 영상의 인물 이름, 묶음 이름뿐.
   장면 목록 전체는 주지 않는다.
2. clean: 값 목록·이름에 없는 값은 코드가 버린다 (별칭은 원래 이름으로).
3. match: 코드가 조건에 맞는 장면을 거른다.
4. pick: 조건으로 못 바꾼 부분(rest)이 있으면 LLM 이 남은 장면의 text 만 읽고 고른다 (장면 수·글자 수 상한).

장면 목록은 analyzer 가 만든 raw/<영상>/<실행>/scene_index.json 을 save_video 때 Video.scene_index 에 받아 둔 것.
"""

import hashlib
import json

from django.core.cache import cache

from core.exceptions import ApiError
from domain.common import genres, llm
from domain.common.models import Video

CACHE_SEC = 3600
PROMPT_VERSION = "3"  # 프롬프트를 바꾸면 올린다 (저장해 둔 검색 결과를 쓰지 않게)
MAX_TEXT = 200
PICK_MAX_SCENES = 200  # 4번에 LLM 에 주는 장면 수 상한
PICK_TEXT_CHARS = 240  # 장면 하나의 글 길이 상한
PICK_MAX_CHARS = 40000  # 4번 입력 전체 글자 수 상한

PARSE_SCHEMA = {"type": "object", "properties": {
    "people": {"type": "array", "items": {"type": "object", "properties": {
        "name": {"type": "string"}, "role": {"type": "string", "nullable": True}}, "required": ["name"]}},
    "action": {"type": "string", "nullable": True},
    "tags": {"type": "array", "items": {"type": "string"}},
    "group": {"type": "string", "nullable": True},
    "rest": {"type": "string", "nullable": True},
    "title": {"type": "string"}}, "required": ["people", "tags", "title"]}

PICK_SCHEMA = {"type": "object", "properties": {"ids": {"type": "array", "items": {"type": "string"}}}, "required": ["ids"]}

PARSE_SYSTEM = """영상 장면 검색 요청 문장을 조건으로 바꾼다. JSON 만 답한다.
- people: 문장에 나온 인물. name 은 반드시 [인물] 목록의 이름 그대로 (별칭이면 목록의 원래 이름). role 은 [값 목록] role 중 하나, 문장이 역할을 말하지 않으면 null.
- action: [값 목록] action 중 하나. 문장이 행동을 말하지 않으면 null.
- tags: [값 목록] tags 중 문장이 직접 말한 것만. 비슷한 말로 짐작해 더하지 않는다 (예: "싸움" 은 teamfight 가 아니다, teamfight 는 "한타" 일 때만). 팀 이름은 [팀] 에 적힌 진영(blue/red) 태그로.
- group: "두 번째 한타" 처럼 묶음을 말하면 [묶음] 중 하나, 아니면 null.
- rest: 위 칸으로 나타내지 못했고 장면을 더 좁히는 내용만 (예: "화해하는", "문틈으로 엿보는", "가방을 든"). 다 나타냈으면 null.
  "모음" · "장면" · "모아줘" · "싸움" · "나오는" 처럼 장면을 좁히지 않는 말, 이미 칸에 넣은 인물·행동·태그·순서는 rest 에 쓰지 않는다.
- [장르 도움말] 을 따른다.
- title: 만들 숏폼 제목 (짧게, 한국어).
목록에 없는 값을 지어내지 않는다."""

PICK_SYSTEM = """영상 장면 목록에서 요청에 맞는 장면만 고른다. 각 장면은 id 와 설명·대사(text)다.
text 에 근거가 있는 장면만 고르고, 애매하면 고르지 않는다. JSON {"ids": [...]} 만 답한다."""


# ---------------------------------------------------------------- 이름


def names_of(v: Video, scenes: list[dict]) -> dict[str, str]:
    """{부르는 이름(소문자) → 장면 목록의 이름}. 장면의 인물 이름 + 장르별 별칭 (LoL 선수 한글 이름, 드라마 배우 이름)."""
    out = {}
    for s in scenes:
        for p in s.get("people") or []:
            out[p["name"].lower()] = p["name"]
            if p.get("champion"):
                out.setdefault(p["champion"].lower(), p["name"])
            if p.get("champion_en"):
                out.setdefault(p["champion_en"].lower(), p["name"])
    known = set(out.values())
    for alias, name in ALIAS_SOURCES.get(v.genre, lambda v: [])(v):
        if name in known and alias:
            out.setdefault(alias.lower(), name)
    return out


def _lol_aliases(v: Video):
    from domain.esport.models import Player

    return [(p.name_ko, p.name) for p in Player.objects.exclude(name_ko="")]


def _drama_aliases(v: Video):
    """배우 이름 · 배역의 다른 이름 → 장면 인물 이름. 장면 목록은 배역 "이가경 / 금서희" 의 앞 칸(이가경)만 쓰므로
    배역을 / 로 나눠 짝을 맞춘다 (analyzer scene_index._desc_names 와 같은 규칙, 12-04 코드 리뷰)."""
    out = []
    for c in v.cast.all():
        parts = [x.strip() for x in (c.role or "").split("/") if x.strip()]
        if not parts:
            continue
        out += [(alias, parts[0]) for alias in [c.actor, *parts[1:]] if alias]
    return out


ALIAS_SOURCES = {"lol": _lol_aliases, "drama": _drama_aliases}  # 장르별 별칭 (api DB 에 있는 것)


def _teams(scenes: list[dict]) -> dict[str, str]:
    """LoL 팀 이름 → 진영 태그. 장면 인물의 team · side 에서."""
    return {p["team"]: p["side"] for s in scenes for p in s.get("people") or [] if p.get("team") and p.get("side")}


# ---------------------------------------------------------------- 1~3


def parse(text: str, vocab: dict, names: dict[str, str], groups: list[str], teams: dict[str, str], hint: str = "") -> dict:
    people = sorted(set(names.values()))
    aliases = sorted(f"{a} → {n}" for a, n in names.items() if a != n.lower())
    user = (f"[값 목록] {json.dumps(vocab, ensure_ascii=False)}\n[인물] {', '.join(people) or '없음'}\n"
            f"[별칭] {', '.join(aliases[:200]) or '없음'}\n[팀] {json.dumps(teams, ensure_ascii=False)}\n"
            f"[묶음] {', '.join(groups) or '없음'}\n[장르 도움말] {hint or '없음'}\n[문장] {text}")
    return llm.generate_json(PARSE_SYSTEM, user, PARSE_SCHEMA)


def clean(raw: dict, vocab: dict, names: dict[str, str], groups: list[str]) -> tuple[dict, list[str]]:
    """LLM 조건에서 값 목록·이름에 없는 값을 버린다. (조건, 버린 값 설명)."""
    dropped, people = [], []
    for p in raw.get("people") or []:
        name = names.get(str(p.get("name") or "").strip().lower())
        if not name:
            dropped.append(f"인물 {p.get('name')}")
            continue
        role = p.get("role") if p.get("role") in vocab.get("role", []) else None
        if p.get("role") and role is None:
            dropped.append(f"역할 {p.get('role')}")
        if {"name": name, "role": role} not in people:
            people.append({"name": name, "role": role})
    action = raw.get("action")
    if action and action not in vocab.get("action", []):
        dropped.append(f"행동 {action}")
        action = None
    if action == "none":
        action = None
    tags = []
    for t in dict.fromkeys(raw.get("tags") or []):
        if t in vocab.get("tags", []):
            tags.append(t)
        else:
            dropped.append(f"태그 {t}")
    group = raw.get("group") if raw.get("group") in groups else None
    if raw.get("group") and group is None:
        dropped.append(f"묶음 {raw.get('group')}")
    rest = (raw.get("rest") or "").strip() or None
    return {"people": people, "action": action, "tags": tags, "group": group, "rest": rest,
            "title": (raw.get("title") or "").strip()[:60]}, dropped


def has_conditions(cond: dict) -> bool:
    return bool(cond["people"] or cond["action"] or cond["tags"] or cond["group"])


def match(scenes: list[dict], cond: dict) -> list[dict]:
    """조건에 다 맞는 장면 (빈 조건은 무시)."""
    def ok(s):
        if cond["action"] and s.get("action") != cond["action"]:
            return False
        if any(t not in (s.get("tags") or []) for t in cond["tags"]):
            return False
        if cond["group"] and s.get("group") != cond["group"]:
            return False
        for want in cond["people"]:
            if not any(p["name"] == want["name"] and (want["role"] is None or p["role"] == want["role"])
                       for p in s.get("people") or []):
                return False
        return True
    return [s for s in scenes if ok(s)]


# ---------------------------------------------------------------- 4


def pick(rest: str, text: str, scenes: list[dict]) -> tuple[list[str], str | None]:
    """조건으로 못 바꾼 부분을 LLM 이 장면 text 로 고른다. (고른 id, 잘랐으면 안내)."""
    rows, size, note = [], 0, None
    for s in scenes:
        if not s.get("text"):
            continue
        who = ", ".join(sorted({p["name"] for p in s.get("people") or []}))
        row = f'{s["id"]}\t{who}\t{s["text"][:PICK_TEXT_CHARS]}'
        if len(rows) >= PICK_MAX_SCENES or size + len(row) > PICK_MAX_CHARS:
            note = f"장면이 많아 앞 {len(rows)}개만 읽었습니다"
            break
        rows.append(row)
        size += len(row)
    if not rows:
        return [], "설명 글이 있는 장면이 없어 '{}' 부분은 찾지 못했습니다".format(rest)
    got = llm.generate_json(PICK_SYSTEM, f"[요청] {text}\n[고를 기준] {rest}\n[장면] id\t인물\t설명·대사\n" + "\n".join(rows),
                            PICK_SCHEMA)
    known = {r.split("\t", 1)[0] for r in rows}
    return [i for i in got.get("ids") or [] if i in known], note


# ---------------------------------------------------------------- 검색


def describe(cond: dict, labels: dict | None = None) -> str:
    """조건을 사람이 읽을 한 줄로 (안내 문구용). 값은 장르 정의 scene_labels 의 한글 이름표로."""
    lab = lambda x: (labels or {}).get(x) or x  # noqa: E731
    parts = [p["name"] + (f"({lab(p['role'])})" if p.get("role") else "") for p in cond.get("people") or []]
    parts += [f"행동 {lab(cond['action'])}"] if cond.get("action") else []
    parts += [f"태그 {lab(t)}" for t in cond.get("tags") or []]
    parts += [f"묶음 {cond['group']}"] if cond.get("group") else []
    return " · ".join(parts)


def search(v: Video, text: str) -> dict:
    """문장 → {text, conditions, dropped, scenes, note, llm_calls}. 같은 영상·분석·문장은 1시간 저장."""
    idx = v.scene_index or {}
    scenes = idx.get("scenes") or []
    if not scenes:
        raise ApiError("이 영상에는 장면 목록이 없습니다. 분석을 다시 돌리면 생깁니다", 409)
    # 장면 목록이 바뀌면(다시 분석 · 다시 올림) 다른 결과
    stamp = hashlib.sha1(json.dumps(idx, sort_keys=True, ensure_ascii=False).encode()).hexdigest()
    key = "scene-search:" + hashlib.sha1(f"{PROMPT_VERSION}|{v.id}|{stamp}|{text}".encode()).hexdigest()
    if (hit := cache.get(key)) is not None:
        return hit
    vocab = idx.get("vocab") or genres.of(v.genre).get("scene_vocab") or {}
    names = names_of(v, scenes)
    groups = sorted({s["group"] for s in scenes if s.get("group")})
    raw = parse(text, vocab, names, groups, _teams(scenes), genres.of(v.genre).get("scene_hint") or "")
    cond, dropped = clean(raw, vocab, names, groups)
    calls, note = 1, None
    found = match(scenes, cond) if has_conditions(cond) else list(scenes)
    by = {s["id"]: "conditions" for s in found} if has_conditions(cond) else {}
    if has_conditions(cond) and not found:  # 조건에서 이미 0개면 LLM 고르기로 넘기지 않는다 (12-04 코드 리뷰: 엉뚱한 안내)
        note = "조건에 맞는 장면이 없습니다: " + describe(cond, genres.of(v.genre).get("scene_labels"))
    elif cond["rest"]:
        ids, note = pick(cond["rest"], text, found)
        calls += 1
        found = [s for s in found if s["id"] in set(ids)]
        by = {s["id"]: "llm" for s in found}
    elif not has_conditions(cond):
        found, note = [], "문장에서 조건을 찾지 못했습니다. 인물·행동을 넣어 다시 써 보세요"
    out = {"text": text, "conditions": cond, "dropped": dropped,
           "scenes": [{**s, "matched_by": by.get(s["id"], "conditions")} for s in found],
           "total": len(scenes), "note": note, "llm_calls": calls}
    cache.set(key, out, CACHE_SEC)
    return out
