"""MinIO 에 올라간 analyzer 결과(raw/<이름>/manifest.json → 가장 최근 실행의 analyzer.json)를 영상(Video)으로 저장한다. 같은 이름은 덮어쓴다.

    python manage.py import_outputs words_test_1080 --title "Worlds 2026 4강 T1 vs BLG 2세트" --lang ko \\
        --match 32706 --set 2

경기 정보는 analyzer.json header.context(analyzer header 단계 결과)에서 온다. api 는 op.gg 를 부르지 않는다.
analyzer.json 이 옛 형식이면 저장하지 않는다 (analyzer 에서 분석을 다시 돌려 새로 만든다).
--match/--set 은 기록만 해 둔다 (화면에서 header 단계를 다시 실행할 때 analyzer 에 넘김).
analyzer 가 아직 안 올린 옛 결과는 analyzer 에서 `python -m pipeline.store outputs/<이름>` 으로 먼저 올린다 (12-04).
"""

from pathlib import Path

from django.core.management.base import BaseCommand, CommandError

from core.exceptions import ApiError
from domain.common import bundle
from domain.common.games import analyzer, fix
from domain.common.outputs import save_video, stored
from domain.esport.models import LolGame


class Command(BaseCommand):
    help = "analyzer 결과 폴더를 세트 영상으로 저장한다"

    def add_arguments(self, parser):
        parser.add_argument("work_name", help="영상 이름 (MinIO raw/<이름>/)")
        parser.add_argument("--title", help="영상 이름 (없으면 work_name)")
        parser.add_argument("--lang", default="ko", help="해설 언어 ko | en")
        parser.add_argument("--match", type=int, help="op.gg 경기 번호")
        parser.add_argument("--set", type=int, dest="set_number", help="세트 번호")
        parser.add_argument("--video", help="재생할 원본 영상 파일 이름 (analyzer VIDEOS_ROOT 기준). 재생에만 쓰고 재분석 대상은 안 바뀐다")

    def handle(self, *args, work_name, title, lang, match, set_number, video, **options):
        try:
            out = stored(work_name)
        except Exception as e:  # 저장소 꺼짐 · 버킷 없음 등: 긴 traceback 대신 한 줄 (12-04 코드 리뷰)
            raise CommandError(f"MinIO 를 읽지 못했습니다 (raw/{work_name}/manifest.json): {type(e).__name__}: {e}") from e
        if not out.manifest.get("bundle_key"):
            raise CommandError(f"MinIO 에 결과가 없습니다: raw/{work_name}/manifest.json "
                               f"(analyzer 에서 python -m pipeline.store outputs/{work_name})")
        if bool(match) != bool(set_number):
            raise CommandError("--match 와 --set 은 같이 줍니다")
        if video is not None and Path(video).name != video:
            raise CommandError("--video 는 폴더 없이 파일 이름만 줍니다")
        lol = {"opgg_match": match, "set_number": set_number} if match else None
        extra = {"playback_name": video} if video else {}
        try:
            try:
                # fix_review 를 비워 둔다: 넣는 적용본이 어떤 검수로 만들어졌는지 모른다 (CLI 로 돌린 결과 등) → 아래에서 DB 검수로 맞춤
                video = save_video(out, work_name, title or work_name, lang, lol=lol, fix_review="", **extra)
            except bundle.MissingFix:
                # 검수 적용본이 없는 예전 실행: analyzer 에 빈 검수로 적용본을 만들게 하고 다시 읽는다 (처음 넣는 영상은 DB 검수가 없다)
                self.stdout.write("검수 적용본(analyzer_fix.json)이 없어 analyzer 에 만들게 합니다")
                analyzer.rebuild_bundle(work_name, {"cut_fixes": [], "lines": [], "added": [], "faces": []})
                video = save_video(stored(work_name), work_name, title or work_name, lang, lol=lol, fix_review="", **extra)
        except bundle.UnsupportedBundle as e:
            raise CommandError(str(e)) from e
        except ApiError as e:
            raise CommandError(f"analyzer 가 검수 적용본을 만들지 못했습니다 ({e.status}): {e.message}") from e
        try:
            if fix.AUTO and fix.rebuild(video):  # DB 에 검수가 있으면 그것으로 적용본을 맞춘다 (명령이 끝나면 백그라운드 스레드도 끝나므로 바로)
                self.stdout.write("DB 검수로 검수 적용본을 다시 만듦")
            video.refresh_from_db()
        except ApiError as e:
            self.stderr.write(f"검수 적용본을 DB 검수로 맞추지 못했습니다 ({e.status}): {e.message}. 나중에 python manage.py rebuild_fix {work_name}")
        stages = ", ".join(s["stage"] for s in video.run_log) or "없음"
        has_header = "있음" if LolGame.of(video).header else "없음 (header 단계를 돌리면 생김)"
        self.stdout.write(self.style.SUCCESS(f"{video.id} {video.title} | 단계 {stages} | 경기 정보 {has_header}"))
