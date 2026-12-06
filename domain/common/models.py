"""장르와 상관없는 영상과 분석 결과 저장. api 는 analyzer 가 만든 결과를 저장하고 돌려주기만 한다.

- Video: 영상 하나 (LoL 세트·드라마 회차). analyzer 결과(analyzer.json)를 통째로 저장
- LineReview: 대사 원문 사람 검수 · CutReview / CutAdded: 장면 전환 검수·추가
- Short: 세로 숏폼 (렌더는 analyzer, 12-01 다시 살림: LoL · 드라마)
장르별 정보는 도메인 모델이 Video 와 1:1 로 붙는다: LoL 은 esport.LolGame(경기·세트·header), 드라마는 drama.DramaEpisode(회차·TMDB)
"""

from django.db import models


class AnalyzeStatus(models.TextChoices):
    PENDING = "pending"
    RUNNING = "running"
    DONE = "done"
    FAILED = "failed"


class Video(models.Model):
    """영상 하나 (언어별로 따로). analyzer 결과(analyzer.json)를 통째로 저장한다 (읽기는 domain/common/bundle.py).

    스펙 시트의 /games 가 이 모델이다 (주소는 예전 이름 그대로). 테이블도 예전 이름(matches_gamevideo) 그대로.
    """

    title = models.CharField(max_length=200)
    genre = models.CharField(max_length=10, default="lol")  # lol | drama
    language = models.CharField(max_length=5, default="ko")  # 영상 언어 ko | en
    work_name = models.CharField(max_length=200, unique=True)  # analyzer outputs/<이름> (영상 파일 이름에서 확장자 뺀 것)
    video_name = models.CharField(max_length=300, blank=True)  # analyzer VIDEOS_ROOT 의 원본 파일 이름 (분석 대상)
    # 재생·숏폼 렌더에 쓰는 원본 파일 이름 (video_url). 구간 분석 폴더(<영상>_900-1500s)를 넣을 때 쓴다.
    # video_name 에 넣으면 "분석 다시 실행"이 구간이 아니라 원본 전체를 분석하므로 따로 둔다
    playback_name = models.CharField(max_length=300, blank=True)
    job_id = models.CharField(max_length=100, blank=True)  # 진행 중이거나 마지막 analyzer 작업
    error = models.TextField(blank=True)  # 마지막 작업이 실패한 이유
    duration = models.FloatField(null=True, blank=True)
    analyze_status = models.CharField(max_length=10, choices=AnalyzeStatus.choices, default=AnalyzeStatus.PENDING)
    # 단계 상태 [{stage, status(done · failed), elapsed_sec, error}]: 드라마 run.json, LoL analyzer.json header.stages · stages_failed
    run_log = models.JSONField(default=list, blank=True)
    results = models.JSONField(default=dict, blank=True)  # 사람 검수 적용본 analyzer_fix.json 전체 (12-06 부터 늘 적용본만 읽는다)
    # 원본 analyzer.json 의 대사 (bundle.lines 모양, 12-06). 대사 검수 화면은 원본 대사 위에 검수를 얹는다.
    # 비어 있으면(옛 결과) results 의 대사
    original_lines = models.JSONField(default=list, blank=True)
    # results 에 적용된 사람 검수(reviews.job_review)의 해시 (domain/common/games/fix.py). 지금 검수와 다르면 적용본을 다시 만든다
    fix_review = models.CharField(max_length=64, blank=True)
    # 원본 analyzer.json 의 created_at (분석을 돌릴 때만 바뀐다. 검수 적용본은 고칠 때마다 다시 만들어 created_at 이 바뀜). 숏폼 key 의 분석 버전
    analyzed_at = models.CharField(max_length=40, blank=True)
    scene_index = models.JSONField(default=dict, blank=True)  # 검색용 장면 목록 (analyzer raw/<영상>/<실행>/scene_index.json, 18번)
    # segments 단계가 감지한 원래 장면 전환 [{id(정수), start_sec, end_sec, kind, black}] (컷 검수 19~22번):
    # 드라마 cuts.json, LoL analyzer.json header.transitions (앞뒤 구간 before · after 도 있음)
    transitions = models.JSONField(default=list, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["id"]
        db_table = "matches_gamevideo"

    def __str__(self):
        return self.title


class LineReview(models.Model):
    """해설 대사 하나의 사람 검수. analyzer 결과(Video.results)와 따로 두어 분석을 다시 돌려도 남는다.

    - text: 사람이 고친 문장. 비어 있으면 ASR 원문 그대로 (안 고침). 번역할 때 ASR 원문 대신 쓴다
    - reviewed: 검수했는지 (화면의 O / X). verdict: 통과 pass · 불통 fail (12-04, 빈 값 = 미검수)
    - asr_text: 검수할 때의 ASR 원문. 지금 ASR 원문과 다르면 (asr 를 다시 돌림) 이 검수는 쓰지 않는다
    - speaker: 사람이 정한 말한 사람 (드라마 인물 id char-<TMDB 배우 id>, 비면 안 정함). analyzer 에는 context.review 로 (12-06)
    - start_sec · end_sec: 사람이 고친 시간 (비면 ASR 시간 그대로, 12-04)
    - removed: 지움 표시 (ASR 결과는 그대로, 화면에서 흐리게 · analyzer.json 에서 빠짐, 12-04)
    - merged_into: 앞 대사에 합쳐져 지워졌으면 그 대사 id (29번, 12-04)
    - pre_merge: 합칠 때 앞 대사의 원래 값 · 합친 순서 · 합친 뒤 값 {text, end_sec, speaker, seq, merged_text, merged_end, merged_speaker}.
      풀 때(30번) 앞 대사의 칸이 합친 뒤 값 그대로면 원래 값으로 되돌린다 (12-05)
    """

    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="reviews")
    line_id = models.PositiveIntegerField()  # asr 대사 id
    asr_text = models.TextField()
    text = models.TextField(blank=True)
    reviewed = models.BooleanField(default=False)
    # 통과·불통 (12-04, 컷 검수와 같은 방식). reviewed 는 판정이 있으면 True (예전 O 는 통과로 본다)
    verdict = models.CharField(max_length=4, blank=True, default="")
    speaker = models.CharField(max_length=40, blank=True)
    start_sec = models.FloatField(null=True, blank=True)
    end_sec = models.FloatField(null=True, blank=True)
    removed = models.BooleanField(default=False)
    merged_into = models.PositiveIntegerField(null=True, blank=True)
    pre_merge = models.JSONField(null=True, blank=True)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["video", "line_id"]
        constraints = [models.UniqueConstraint(fields=["video", "line_id"], name="unique_line_review")]

    def __str__(self):
        return f"{self.video_id}#{self.line_id}"


class CutReview(models.Model):
    """장면 전환(segments 단계 transition) 하나의 사람 검수: 통과(pass) · 불통(fail)과 수정(시각·종류·전환 아님).

    판정과 수정은 따로다 (통과인 채로 시각만 고칠 수 있다). 둘 다 없으면 행을 지운다.
    analyzer 결과와 따로 두어 분석을 다시 돌려도 남는다. 검수할 때의 원래 전환 시각·종류(start_sec·kind)를 같이 저장하고,
    segments 를 다시 돌려 같은 번호의 전환 시각(0.05초)이나 종류가 바뀌었으면 이 검수는 쓰지 않는다.
    분석을 돌릴 때마다 검수 전체를 context.review 로 analyzer 에 넘긴다 (reviews.job_review, 12-06). analyzer 가 그것을 적용한 analyzer.json 을 뒤 단계가 읽는다.
    """

    class Verdict(models.TextChoices):
        PASS = "pass"
        FAIL = "fail"

    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="cut_reviews")
    transition_id = models.PositiveIntegerField()
    start_sec = models.FloatField()          # 원래 전환 시각 (analyzer)
    kind = models.CharField(max_length=10)  # 원래 전환 종류: cut · dissolve · wipe
    verdict = models.CharField(max_length=4, choices=Verdict.choices, blank=True, default="")  # 빈 값 = 판정 안 함
    fix_start_sec = models.FloatField(null=True, blank=True)  # 사람이 고친 시각 (없으면 안 고침)
    fix_end_sec = models.FloatField(null=True, blank=True)
    fix_kind = models.CharField(max_length=10, blank=True, default="")
    removed = models.BooleanField(default=False)  # 전환이 아님 (지움)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["video_id", "transition_id"]
        constraints = [models.UniqueConstraint(fields=["video", "transition_id"], name="uniq_cut_review")]


class CutAdded(models.Model):
    """analyzer 가 놓친 장면 전환을 사람이 추가한 것 (스펙 21·22번). segments 결과와 따로 두어 다시 분석해도 남는다."""

    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="cut_added")
    start_sec = models.FloatField()
    end_sec = models.FloatField()
    kind = models.CharField(max_length=10, default="cut")  # cut · dissolve · wipe
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["video_id", "start_sec"]


class LineAdded(models.Model):
    """ASR 가 놓친 대사를 사람이 추가한 것 (스펙 26~28번, 12-04). asr 결과와 따로 두어 다시 분석해도 남는다.
    4번 /lines 에 id null · added_id 로 섞여 나온다. 분석할 때 context.review.added 로 넘겨 analyzer.json 에 들어간다 (12-06)."""

    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="lines_added")
    start_sec = models.FloatField()
    end_sec = models.FloatField()
    text = models.TextField()
    speaker = models.CharField(max_length=40, blank=True)  # 드라마 출연진 id char-<배우 id>, 비면 안 정함
    verdict = models.CharField(max_length=4, blank=True, default="pass")  # 사람이 넣은 것이라 통과로 시작
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["video_id", "start_sec"]


class ShortStatus(models.TextChoices):
    QUEUED = "queued"
    RENDERING = "rendering"
    DONE = "done"
    FAILED = "failed"


class Short(models.Model):
    """세로(9:16) 숏폼 하나 (스펙 15~17번). 렌더는 analyzer 가 하고, 끝나면 mp4 를 저장소(shorts/<key>.mp4)에 올린다.

    key 는 입력(analyzer.json 버전, 구간, 제목, 화면 구성, 영상 위 글자)의 해시라 같은 요청은 같은 행을 쓴다 (다시 렌더하지 않음).
    11-29 에 지웠다가 12-01 에 다시 만들었다 (테이블 이름은 예전과 같은 matches_short).
    """

    video = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="shorts")
    key = models.CharField(max_length=64, unique=True)
    event_ids = models.JSONField(default=list)               # LoL 이벤트 번호 (드라마는 빈 목록)
    segments = models.JSONField(default=list)                # [{start_sec, end_sec}] 원본 기준, 합친 뒤
    title = models.CharField(max_length=200, blank=True)
    layout = models.CharField(max_length=10, default="lol")  # 렌더 화면 구성 lol · drama
    status = models.CharField(max_length=10, choices=ShortStatus.choices, default=ShortStatus.QUEUED)
    storage_key = models.CharField(max_length=300, blank=True)  # shorts/<key>.mp4 (done 일 때)
    render_sec = models.FloatField(null=True, blank=True)
    attempts = models.PositiveIntegerField(default=0)
    error = models.TextField(blank=True)
    created_at = models.DateTimeField(auto_now_add=True)
    finished_at = models.DateTimeField(null=True, blank=True)

    class Meta:
        ordering = ["-created_at", "-id"]

    def __str__(self):
        return f"{self.video.work_name} {self.key} ({self.status})"


class GenreDef(models.Model):
    """MinIO config/genres.json(analyzer 가 씀)을 받아 둔 장르 정의 (기준은 analyzer pipeline/genres.py 하나).
    저장소가 꺼져 있어도 마지막으로 받은 값으로 영상 상세·단계 검사가 된다 (domain/common/genres.py)."""

    key = models.CharField(max_length=20, primary_key=True)  # lol · drama
    stages = models.JSONField(default=list)                  # 실행 순서
    order = models.IntegerField(default=0)                   # analyzer 응답 순서 (ui 장르 탭 순서)
    definition = models.JSONField(default=dict)              # 장르 정의 한 줄 그대로 (이름·업로드 칸·탭·숏폼 설정 …)
    updated_at = models.DateTimeField(auto_now=True)

    class Meta:
        ordering = ["order"]
