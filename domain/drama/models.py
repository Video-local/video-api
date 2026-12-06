from django.db import models

from domain.common.models import Video


class DramaEpisode(models.Model):
    """드라마 회차 정보 (Video 와 1:1): 회차, TMDB 검색어, 찾은 작품, 얼굴로 찾은 인물, 추천 장면."""

    video = models.OneToOneField(Video, on_delete=models.CASCADE, primary_key=True, related_name="drama")
    episode = models.PositiveIntegerField(null=True, blank=True)  # 회차
    tmdb_query = models.CharField(max_length=200, blank=True)  # 작품 이름 (TMDB 검색어)
    tmdb = models.JSONField(default=dict, blank=True)  # 찾은 작품 {id, name}
    # analyzer 결과 폴더의 옆 파일 (12-02, analyzer.json 3.5.0 부터 본문과 따로): 얼굴로 찾은 인물 faces.json · 추천 장면 highlights.json
    faces = models.JSONField(default=list, blank=True)  # [{id(char-<배우 id>), tmdb_person_id, score, scene_count, thumb_key, samples}]
    highlights = models.JSONField(default=list, blank=True)  # [{id(hl-1), rank, start_sec, end_sec, line_ids, cuts, characters, title, …}]

    @classmethod
    def of(cls, video: Video) -> "DramaEpisode":
        """영상의 회차 정보. 없으면 빈 값 (저장 안 함)."""
        return getattr(video, "drama", None) or cls(video=video)


class FaceState(models.TextChoices):
    AUTO = "auto", "자동으로 맞춤"
    CHECK = "check", "확인 필요"
    NONE = "none", "못 맞춤"
    FIXED = "fixed", "고침"


class Cast(models.Model):
    """TMDB 출연진 한 명 (영상마다 tmdb_query 로 찾아 저장)."""

    game = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="cast")
    tmdb_person_id = models.PositiveIntegerField()
    role = models.CharField(max_length=200, blank=True)  # 배역 이름
    actor = models.CharField(max_length=200)
    photo_url = models.URLField(blank=True)
    order = models.PositiveIntegerField(default=0)

    class Meta:
        ordering = ["order", "id"]
        unique_together = [("game", "tmdb_person_id")]


class Face(models.Model):
    """영상 속 얼굴 묶음(F1, F2…) → 배우. analyzer characters 단계 결과를 넣고, 사람이 고친다."""

    game = models.ForeignKey(Video, on_delete=models.CASCADE, related_name="faces")
    face_id = models.CharField(max_length=20)
    thumb_url = models.TextField(blank=True)  # 대표 얼굴 이미지 주소 (MinIO faces/ 공개 URL, 12-01. 옛 결과는 data URI)
    scene_count = models.PositiveIntegerField(default=0)
    cast = models.ForeignKey(Cast, null=True, blank=True, on_delete=models.SET_NULL)
    score = models.FloatField(null=True, blank=True)  # analyzer 가 준 닮은 정도 0~1
    state = models.CharField(max_length=10, choices=FaceState.choices, default=FaceState.NONE)
    # 사람이 뺀 구간 [[시작, 끝], ...]: 이 컷 구간에서는 이 얼굴 묶음이 아님 (31번, 12-06). analyzer 가 그 구간의 얼굴 검출을 뺀다
    removed_cuts = models.JSONField(default=list, blank=True)

    class Meta:
        ordering = ["face_id"]
        unique_together = [("game", "face_id")]
