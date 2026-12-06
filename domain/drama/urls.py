"""드라마 엔드포인트: 등장인물 (영상 얼굴 ↔ TMDB 출연진)."""
from django.urls import path

from domain.drama import views as drama

urlpatterns = [
    path("games/<int:pk>/characters", drama.game_characters),                      # GET 등장인물: 영상 얼굴 ↔ TMDB 출연진 (23번)
    path("games/<int:pk>/characters/<str:face_id>", drama.game_character_review),  # POST 등장인물 고치기·확정 {cast_id} (24번)
    path("games/<int:pk>/characters/<str:face_id>/cuts", drama.game_character_cut),  # POST 이 컷에서 얼굴 빼기·되살리기 (31번)
]
