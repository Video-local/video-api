"""분석이 실패하면 맥 알림센터로 알린다 (호스트 맥에서 돌린다, 도커 안에서는 알림을 못 띄움).

api 목록(1번 GET /games)을 30초마다 물어본다. 목록을 부르면 api 가 돌고 있는 분석의 상태를 analyzer 에 다시 묻기 때문에
화면을 열어 두지 않아도 끝난 작업이 반영된다. 상태가 failed 로 바뀐 영상만 알린다 (처음 켤 때 이미 실패한 것은 알리지 않음).
실패 이유(메모리 부족 SIGKILL 등)는 영상 상세(2번)의 error.

    python3 scripts/notify_failures.py              # 켜 두기 (Ctrl+C 로 끔)
    python3 scripts/notify_failures.py --once       # 한 번만 확인 (테스트용)
    API_URL=http://localhost:8002 python3 scripts/notify_failures.py
표준 라이브러리만 쓴다.
"""

import argparse
import json
import os
import subprocess
import sys
import time
import urllib.request

API_URL = os.environ.get("API_URL", "http://localhost:8002").rstrip("/")
INTERVAL_SEC = 30


def get(path: str):
    with urllib.request.urlopen(API_URL + path, timeout=30) as r:
        return json.load(r)


def newly_failed(before: dict[int, str], now: dict[int, str]) -> list[int]:
    """지난번에는 failed 가 아니었는데(새 영상 포함) 이번에 failed 인 영상 id."""
    return [i for i, s in now.items() if s == "failed" and before.get(i) != "failed"]


def notify(title: str, text: str) -> None:
    # 글자는 인자로 넘긴다 (AppleScript 문자열에 넣으면 따옴표·한글 이스케이프가 깨짐)
    subprocess.run(["osascript", "-e", "on run argv", "-e",
                    'display notification (item 2 of argv) with title (item 1 of argv) sound name "Basso"',
                    "-e", "end run", title, text[:200]], check=False)


def poll() -> dict[int, str]:
    return {g["id"]: g.get("analyze_status") for g in get("/games")}


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--once", action="store_true")
    args = ap.parse_args()
    before: dict[int, str] = {}
    first, down = True, False
    while True:
        try:
            now = poll()
            if down:
                down = False
                print("api 다시 연결됨", flush=True)
        except OSError as e:  # api 꺼짐: 한 번만 알리고 기다린다
            if not down:
                notify("video-api 에 닿지 못함", f"{API_URL} ({e})")
                down = True
            now = None
        if now is not None:
            for gid in ([] if first else newly_failed(before, now)):
                try:
                    g = get(f"/games/{gid}")
                    title, reason = g.get("title") or f"영상 {gid}", g.get("error") or "이유 없음"
                except OSError:
                    title, reason = f"영상 {gid}", "상세를 못 읽음"
                print(f"실패: {title}: {reason}", flush=True)
                notify(f"분석 실패: {title}", reason)
            before, first = now, False
        if args.once:
            return
        time.sleep(INTERVAL_SEC)


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        sys.exit(0)
