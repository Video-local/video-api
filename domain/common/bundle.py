"""analyzer.json 읽기. api 는 MinIO 에서 최종 analyzer.json 과 옆 파일(read_part)만 읽는다 (12-04, 단계 파일 work/*.json 은 안 읽음).

어디서 읽는지는 Source: StoredSource(work_name) 가 MinIO raw/<영상>/manifest.json 으로 가장 최근 실행(4자리 해시 폴더)의
analyzer.json(bundle_key)과 옆 파일 폴더(raw_prefix)를 찾는다. 다시 분석하면 새 실행 폴더라 예전 실행은 그대로 남는다 (12-04).
analyzer 는 원본 analyzer.json 은 그대로 두고 사람 검수를 적용한 analyzer_fix.json(fix_key)을 같은 폴더에 늘 올린다 (12-06,
검수가 없으면 원본과 같은 내용). api 는 적용본만 읽는다: 원본은 보존용이고 대사 검수 화면의 원래 대사(read_original)에만 쓴다.
검수를 고치면 analyzer 가 적용본만 다시 만든다 (games/fix.py). 적용본이 없는 예전 실행은 rebuild_fix 명령으로 만든다.
LocalSource(폴더) 는 테스트·옛 폴더용 (같은 이름의 파일).

Video.results 에 analyzer.json 을 통째로 두고, 엔드포인트는 여기 함수로 꺼낸다.
버전은 장르별 semver (analyzer pipeline/game/bundle.py · pipeline/drama/bundle.py 의 SCHEMA_VERSION).
(header.genre, 앞자리)가 SUPPORTED 와 다르면 옛 형식이라 읽지 않는다 → 분석을 다시 돌려 새로 만든다.
"""

import json
from pathlib import Path

FIX_FILE = "analyzer_fix.json"  # analyzer 가 사람 검수를 적용해 원본 analyzer.json 옆에 쓰는 것 (12-06)
ORIGINAL = "analyzer_original"  # Source.json 이름: 적용본이 있을 때의 원본 analyzer.json (read_original)
SUPPORTED = {"lol": 2, "drama": 3}  # 장르 정의를 못 읽을 때 쓰는 값. 기준은 장르 정의 schema_major (analyzer genres.py)


class LocalSource:
    """폴더에서 읽는다 (테스트). analyzer.json · <옆 파일>.json 이 한 폴더에."""

    def __init__(self, folder: Path):
        self.folder = Path(folder)

    @property
    def manifest(self) -> dict:
        return {"bundle_key": "analyzer.json"} if (self.folder / "analyzer.json").exists() else {}

    def json(self, name: str) -> dict | None:
        path = self.folder / f"{name}.json"
        if name == "analyzer" and (self.folder / FIX_FILE).exists():
            path = self.folder / FIX_FILE  # 사람 검수 적용본이 있으면 그것
        elif name == ORIGINAL:
            if not (self.folder / FIX_FILE).exists():
                return None  # 적용본이 없으면 analyzer 가 곧 원본
            path = self.folder / "analyzer.json"
        return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None

    def face_key(self, thumb_path: str) -> str | None:
        return None  # 로컬 썸네일은 저장소 주소가 없다


class StoredSource:
    """MinIO 에서 읽는다 (analyzer pipeline/store.py 가 올린 것).
    raw/<영상>/manifest.json → 가장 최근 실행의 fix_key(analyzer_fix.json, 사람 검수 적용본) · bundle_key(원본 analyzer.json)
    · raw_prefix(raw/<영상>/<실행>/, 옆 파일·얼굴)."""

    def __init__(self, work_name: str):
        from config import storage

        self.storage = storage
        self.manifest = storage.get_json(f"raw/{work_name}/manifest.json") or {}
        self.prefix = self.manifest.get("raw_prefix") or f"raw/{work_name}/"  # 실행 폴더가 없던 옛 manifest 는 영상 폴더

    def json(self, name: str) -> dict | None:
        if name == "analyzer":  # 적용본만 (12-06). 원본만 있는 예전 실행은 MissingFix
            key = self.manifest.get("fix_key")
            if not key and self.manifest.get("bundle_key"):
                raise MissingFix(f"검수 적용본(analyzer_fix.json)이 없는 예전 결과입니다. "
                                 f"python manage.py rebuild_fix {self.manifest.get('work_name') or '<영상>'} 로 만들어 주세요")
            return self.storage.get_json(key) if key else None
        if name == ORIGINAL:
            key = self.manifest.get("bundle_key")
            return self.storage.get_json(key) if key else None
        return self.storage.get_json(f"{self.prefix}{name}.json")

    def face_key(self, thumb_path: str) -> str | None:
        return self.prefix + thumb_path  # raw/<영상>/<실행>/faces/F1/5.0.jpg (공개 읽기)


def source(src) -> "LocalSource | StoredSource":
    return LocalSource(src) if isinstance(src, (str, Path)) else src


class UnsupportedBundle(ValueError):
    """옛 형식이거나 모르는 장르의 analyzer.json."""


class MissingFix(UnsupportedBundle):
    """원본 analyzer.json 만 있고 검수 적용본 analyzer_fix.json 이 없는 예전 실행 (rebuild_fix 로 만든다)."""


def major(version) -> int | None:
    """"2.1.0" → 2. 숫자(옛 정수 버전)나 모양이 다르면 None."""
    if not isinstance(version, str):
        return None
    head = version.split(".")[0]
    return int(head) if head.isdigit() else None


def genre_of(data: dict | None) -> str | None:
    """analyzer.json 장르. 드라마 3.5.0 부터 header.video.genre, LoL·옛 드라마는 header.genre."""
    h = (data or {}).get("header") or {}
    return (h.get("video") or {}).get("genre") or h.get("genre")


def supported() -> dict[str, int]:
    """장르 → 읽을 수 있는 앞자리. 장르 정의(schema_major)를 쓰고, 못 읽으면 SUPPORTED."""
    from domain.common import genres

    try:
        got = {k: g.schema_major for k, g in genres.all().items() if g.schema_major}
    except Exception:  # noqa: BLE001 — 저장소·DB 를 못 씀 (DB 없는 테스트 포함): 기본값
        got = {}
    return got or SUPPORTED


def check(data: dict) -> dict:
    """읽을 수 있는 analyzer.json 이면 그대로 돌려준다.

    Raises:
        UnsupportedBundle: header.genre 가 없거나 모르는 장르, 또는 그 장르의 지금 앞자리가 아님.
    """
    genre = genre_of(data)
    version = data.get("schema_version")
    known = supported()
    if genre not in known or major(version) != known[genre]:
        raise UnsupportedBundle(f"지원하지 않는 analyzer.json 입니다 (genre={genre}, schema_version={version}). 분석을 다시 돌려 주세요")
    return data


def read(src) -> dict | None:
    """최종 analyzer 결과 = 사람 검수 적용본 analyzer_fix.json. 없으면 None.
    src: StoredSource · LocalSource(테스트 · 옛 폴더: 적용본이 없으면 analyzer.json) · 폴더 경로.

    Raises:
        UnsupportedBundle: 옛 형식 (check). MissingFix: 저장소에 원본만 있는 예전 실행.
    """
    data = source(src).json("analyzer")
    return check(data) if data is not None else None


def read_original(src) -> dict | None:
    """적용본 옆 원본 analyzer.json (LocalSource 는 적용본이 없으면 None: read 가 곧 원본).
    대사 검수 화면은 원본 대사(지운 대사의 자막 · 말한 사람 등 화면 정보 포함)를 쓴다 (Video.original_lines).

    Raises:
        UnsupportedBundle: 옛 형식 (check).
    """
    data = source(src).json(ORIGINAL)
    return check(data) if data is not None else None


def part_names(genre: str | None) -> tuple[str, ...]:
    """그 장르의 analyzer.json 옆 파일 이름 (장르 정의 side_files, 드라마 show · faces · cuts · highlights · run)."""
    from domain.common import genres

    try:
        known = genres.all()
        return tuple(known[genre].side_files) if genre in known else ()
    except Exception:  # noqa: BLE001 — 저장소·DB 를 못 씀: 기본값
        return ("show", "faces", "cuts", "highlights", "run") if genre == "drama" else ()


def read_part(src, name: str) -> dict | None:
    """analyzer.json 옆 파일 <name>.json. 없으면 None."""
    return source(src).json(name)


def num(ref) -> int:
    """analyzer id → 번호: "line-046" · "tr-012" · 46 → 46."""
    return int(str(ref).rsplit("-", 1)[-1])


def person(ref) -> str | None:
    """인물 참조 → char id. 드라마 3.5.0 은 {id, name}, 그 전은 id 문자열."""
    return ref.get("id") if isinstance(ref, dict) else ref


def valid(data: dict | None) -> dict:
    """저장된 결과(Video.results)가 읽을 수 있는 analyzer.json 이면 그것, 아니면 {} (옛 형식·없음은 결과 없음으로 본다)."""
    if not data:
        return {}
    try:
        return check(data)
    except UnsupportedBundle:
        return {}


def header(data: dict | None) -> dict:
    return valid(data).get("header") or {}


def cuts(data: dict | None) -> list[dict]:
    """시간순 컷 노드. LoL 은 phase → cut, 드라마는 segments 가 바로 cut."""
    out = []
    for node in valid(data).get("segments") or []:
        out.extend(node.get("children") or [] if node.get("type") == "phase" else [node])
    return out


def lines(data: dict | None) -> list[dict]:
    """ASR 대사 [{id, start_sec, end_sec, language, text, ...}] 시작 시각 순. 컷 안의 lines(LoL) · line 자식(드라마)을 편다.
    id 는 정수 (드라마 "line-3" → 3, 대사 검수 LineReview 가 이 id 로 저장).

    읽는 것은 analyzer_fix.json(사람 검수 적용본, 12-06 드라마 3.6 · LoL 2.3)일 수 있다. 검수 화면은 ASR 원래 대사 위에
    검수(DB)를 얹으므로 여기서는 ASR 원래 값으로 되돌린다 (원본 analyzer.json 이면 그대로): 고친 대사는 asr 원래 문장·시간, 지운 대사는 header.review.removed_lines 에서 다시 넣고,
    사람이 추가한 대사(source human)는 뺀다 (DB LineAdded 가 따로 나온다)."""
    out = []
    raw_all = []
    for c in cuts(data):
        raw = c["fields"].get("lines")
        if raw is None:
            raw = [{"id": n["id"], **n["fields"]} for n in c.get("children") or [] if n.get("type") == "line"]
        raw_all += raw
    raw_all += ((header(data).get("review") or {}).get("removed_lines") or [])
    for ln in raw_all:
        if ln.get("source") == "human":
            continue
        lid = ln["id"]
        if isinstance(lid, str):
            lid = num(lid)
        orig = ln.get("asr") or {}
        rest = {k: v for k, v in ln.items() if k not in ("id", "from_sec", "to_sec", "asr", "merged_into")}
        if orig:
            rest["text"] = orig["text"]
        out.append({"id": lid, "start_sec": orig.get("from_sec", ln["from_sec"]), "end_sec": orig.get("to_sec", ln["to_sec"]), **rest})
    return sorted(out, key=lambda x: (x["start_sec"], x["id"]))


def fixed_lines(data: dict | None) -> list[dict]:
    """검수를 적용한 대사 그대로 [{id, start_sec, end_sec, text, speaker, ...}] 시작 시각 순 (lines() 와 달리 ASR 원래 값으로 되돌리지 않는다):
    고친 문장 · 시간, 지운 대사는 없고, 사람이 추가한 대사(source human, id 는 드라마 "added-3" · LoL -3)도 있다.
    검수 화면이 아니라 결과를 쓰는 곳(23번 등장 구간 등)이 쓴다. id 는 analyzer 값 그대로."""
    out = []
    for c in cuts(data):
        raw = c["fields"].get("lines")
        if raw is None:
            raw = [{"id": n["id"], **n["fields"]} for n in c.get("children") or [] if n.get("type") == "line"]
        out += [{**{k: v for k, v in ln.items() if k not in ("from_sec", "to_sec")},
                 "start_sec": ln["from_sec"], "end_sec": ln["to_sec"]} for ln in raw]
    return sorted(out, key=lambda x: x["start_sec"])


def duration(data: dict | None) -> float | None:
    """분석한 영상 끝 시각 (드라마 header.video.range.to_sec, LoL header.range.to_sec)."""
    h = header(data)
    return ((h.get("video") or {}).get("range") or h.get("range") or {}).get("to_sec")
