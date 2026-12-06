"""원본 영상: 고를 수 있는 목록과 브라우저 재생 (12-04 analyzer 에서 옮김. analyzer 는 분석만 하고 데이터를 내주지 않는다).

원본은 호스트 폴더 VIDEOS_DIR 에 두고 api · analyzer 컨테이너가 같은 폴더를 읽기 전용으로 붙인다 (api: VIDEOS_ROOT=/videos).
analyzer 에는 파일 이름만 넘긴다 (analyzer 도 같은 이름으로 자기 /data 에서 찾는다).
"""

import json
import os
import re
import subprocess
from pathlib import Path
from urllib.parse import quote

from django.conf import settings

VIDEO_EXTS = {".mp4", ".mov", ".mkv"}
MEDIA_TYPES = {".mp4": "video/mp4", ".mov": "video/quicktime", ".mkv": "video/x-matroska"}
_probe_cache: dict[tuple, dict] = {}


def root() -> Path:
    return Path(os.environ.get("VIDEOS_ROOT", "/videos")).resolve()


def video_path(name: str) -> Path:
    """VIDEOS_ROOT 바로 아래 영상 파일 (바로가기를 따라가지 않은 이름 그대로).

    Raises:
        FileNotFoundError: 파일이 없거나 VIDEOS_ROOT 바로 아래 영상이 아니다.
    """
    base = root()
    path = base / name
    if (path.parent.resolve() != base or Path(name).name != name or not path.is_file()
            or path.suffix.lower() not in VIDEO_EXTS):
        raise FileNotFoundError(f"영상이 없습니다: {name}")
    return path


def list_videos() -> list[dict]:
    """[{name, size_bytes, duration_sec, width, height, has_audio, selectable, reason}] 1920x1080 이고 소리가 있는 영상만 selectable."""
    base = root()
    if not base.is_dir():
        return []
    out = []
    for path in sorted(base.iterdir()):
        if path.suffix.lower() not in VIDEO_EXTS or path.name.startswith(".") or not path.is_file():
            continue
        info = probe(path)
        reason = None
        if (info["width"], info["height"]) != (1920, 1080):
            reason = f"{info['width']}x{info['height']} (1920x1080 만 가능)"
        elif not info["has_audio"]:
            reason = "소리 트랙 없음"
        out.append({"name": path.name, "size_bytes": path.stat().st_size, **info, "selectable": reason is None,
                    "reason": reason})
    return out


def probe(path: Path) -> dict:
    """ffprobe 로 길이·해상도·소리 유무. (경로, 크기, 수정 시각)으로 캐시."""
    st = path.stat()
    key = (str(path), st.st_size, st.st_mtime)
    if key not in _probe_cache:
        res = subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration:stream=codec_type,width,height",
                              "-of", "json", str(path)], capture_output=True, text=True)
        data = json.loads(res.stdout or "{}")
        video = next((s for s in data.get("streams", []) if s.get("codec_type") == "video"), {})
        dur = data.get("format", {}).get("duration")
        _probe_cache[key] = {"duration_sec": float(dur) if dur else None, "width": video.get("width"),
                             "height": video.get("height"),
                             "has_audio": any(s.get("codec_type") == "audio" for s in data.get("streams", []))}
    return _probe_cache[key]


def file_url(name: str | None) -> str | None:
    """브라우저가 원본을 받을 주소 (API_PUBLIC_URL 기준 GET /videos/{name}/file). 이름이 없으면 None."""
    if not name:
        return None
    return f"{settings.API_PUBLIC_URL.rstrip('/')}/videos/{quote(name, safe='')}/file"


_RANGE = re.compile(r"bytes=(\d*)-(\d*)$")
CHUNK = 1024 * 1024


def byte_range(header: str | None, size: int) -> tuple[int, int] | None:
    """Range 헤더 → (시작, 끝 포함). 없거나 모양이 다르면 None (전체), 범위 밖이면 ValueError."""
    m = _RANGE.match((header or "").strip())
    if not m or not (m.group(1) or m.group(2)):
        return None
    if m.group(1):
        start, end = int(m.group(1)), int(m.group(2)) if m.group(2) else size - 1
    else:  # bytes=-N: 끝에서 N
        start, end = max(0, size - int(m.group(2))), size - 1
    end = min(end, size - 1)
    if start > end:
        raise ValueError("범위 밖")
    return start, end


def read_chunks(path: Path, start: int, end: int):
    with path.open("rb") as f:
        f.seek(start)
        left = end - start + 1
        while left > 0:
            data = f.read(min(CHUNK, left))
            if not data:
                break
            left -= len(data)
            yield data
