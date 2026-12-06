"""드라마 인물별 등장 구간: "가경 장면 모음" 같은 인물 숏폼 재료 (LoL 의 킬한 선수로 고르기와 같은 자리).

analyzer.json 의 장면(cut.fields.characters: 그 장면에 얼굴이 나온 인물 id)으로 만든다. 다시 분석하지 않는다.
analyzer.json 은 사람 검수 적용본(analyzer_fix.json)이라 고친 컷 · 대사 기준이다 (검수를 고치면 몇 초 안에 바뀜, 12-06).
대화는 두 사람 얼굴이 번갈아 나오므로(앞뒤 반응 숏), 그 사람이 MERGE_GAP_SEC 안에 다시 나오면 한 구간으로 잇는다.
"""

from domain.common import bundle

MERGE_GAP_SEC = 4.0   # 이 안에 다시 나오면 한 구간 (사이의 상대 얼굴 숏을 포함)
MIN_SEC = 2.0         # 이보다 짧은 구간은 버린다 (스치듯 지나간 얼굴)


def appearances(data: dict | None) -> dict[str, list[dict]]:
    """analyzer.json(드라마) → {인물 id: [{start_sec, end_sec, lines, speaks, text}]} 시간순.

    lines: 구간 안 대사 수, speaks: 그중 이 인물이 말한 것(speaker.id), text: 구간 첫 대사 (미리 보기용, 없으면 None).
    """
    cuts = bundle.cuts(data)
    spans: dict[str, list[list[float]]] = {}
    for c in cuts:
        f = c["fields"]
        for cid in map(bundle.person, f.get("characters") or []):  # {id, name} (3.5.0)
            got = spans.setdefault(cid, [])
            if got and f["from_sec"] - got[-1][1] <= MERGE_GAP_SEC:
                got[-1][1] = max(got[-1][1], f["to_sec"])
            else:
                got.append([f["from_sec"], f["to_sec"]])
    lines = bundle.fixed_lines(data)  # 검수 적용본 대사 그대로 (고친 문장, 지운 대사 없음, 추가한 대사 포함)
    out: dict[str, list[dict]] = {}
    for cid, rows in spans.items():
        items = []
        for a, b in rows:
            if b - a < MIN_SEC:
                continue
            inside = [ln for ln in lines if a <= ln["start_sec"] < b]
            items.append({"start_sec": round(a, 3), "end_sec": round(b, 3), "lines": len(inside),
                          "speaks": sum(1 for ln in inside if (ln.get("speaker") or {}).get("id") == cid),
                          "text": inside[0]["text"] if inside else None})
        out[cid] = items
    return out
