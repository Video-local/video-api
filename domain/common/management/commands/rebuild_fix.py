"""검수 적용본(analyzer_fix.json)을 지금 검수로 다시 만든다 (12-06). 분석은 다시 돌리지 않는다.

이미 분석한 영상(적용본이 없던 예전 실행)은 이것 한 번으로 적용본이 생긴다. 자동으로 다시 만들다 실패한 영상(analyzer ·
저장소가 꺼져 있었음)을 맞출 때도 쓴다. analyzer 가 작업 폴더(outputs/<영상>)의 단계 결과로 만들어 MinIO 에 올리고,
api 는 그것을 다시 읽어 저장한다 (domain/common/games/fix.py).

    python manage.py rebuild_fix                 # 결과가 있는 영상 중 적용본이 지금 검수와 다른 것 전부
    python manage.py rebuild_fix ep1 ep2         # 그 영상만 (work_name)
    python manage.py rebuild_fix --force         # 같아도 전부 다시
"""

from django.core.management.base import BaseCommand, CommandError

from core.exceptions import ApiError
from domain.common.games import fix
from domain.common.models import Video


class Command(BaseCommand):
    help = "검수 적용본(analyzer_fix.json)을 지금 검수로 다시 만든다 (분석은 안 돌림)"

    def add_arguments(self, parser):
        parser.add_argument("work_names", nargs="*", help="영상 work_name (안 주면 결과가 있는 영상 전부)")
        parser.add_argument("--force", action="store_true", help="적용본이 지금 검수와 같아도 다시 만든다")

    def handle(self, *args, work_names, force, **options):
        videos = Video.objects.filter(work_name__in=work_names) if work_names else Video.objects.exclude(results={})
        missing = set(work_names) - set(videos.values_list("work_name", flat=True))
        if missing:
            raise CommandError(f"없는 영상: {', '.join(sorted(missing))}")
        failed = 0
        for v in videos.order_by("id"):
            try:
                done = fix.rebuild(v, force=force or bool(work_names))
            except ApiError as e:
                failed += 1
                self.stderr.write(f"{v.work_name}: 실패 ({e.status}) {e.message}")
                continue
            except Exception as e:  # noqa: BLE001 — 저장 실패(쓰다 만 json 등)도 다음 영상은 계속
                failed += 1
                self.stderr.write(f"{v.work_name}: 저장 실패 {type(e).__name__}: {e}")
                continue
            self.stdout.write(f"{v.work_name}: {'다시 만듦' if done else '할 일 없음 (같거나 분석 중)'}")
        if failed:
            raise CommandError(f"{failed}개 실패")
