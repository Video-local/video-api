"""장르와 상관없는 영상 엔드포인트: 영상 등록·분석, 대사·컷 검수, 숏폼"""
from django.urls import path

from domain.common import shorts_views as shorts
from domain.common import sources_views
from domain.common.games import views as games

urlpatterns = [
    path("games", games.game_list),                                                        # GET 영상 목록 · POST 영상 등록 + 분석 시작 (1·8번)
    path("games/<int:pk>", games.game_detail),                                             # GET 영상 상세 + 단계 상태 + 경기 정보 (2번)
    path("games/<int:pk>/lines", games.game_lines),                                        # GET 대사 + 그 시점 화면 정보 + 검수 (4번)
    path("games/<int:pk>/lines/<int:line_id>/review", games.game_line_review),             # POST 대사 검수 저장: 고친 문장 · 통과·불통 · 시간 · 지움 (13번)
    path("games/<int:pk>/lines/<int:line_id>/merge", games.game_line_merge),               # POST 다음 대사와 합치기 (29번)
    path("games/<int:pk>/lines/<int:line_id>/unmerge", games.game_line_unmerge),           # POST 합친 대사 풀기 (30번)
    # POST games/<pk>/lines 는 대사 추가 (26번, 위 4번과 같은 경로)
    path("games/<int:pk>/lines/added/<int:added_id>", games.game_line_added),              # POST 추가한 대사 고치기 (27번)
    path("games/<int:pk>/lines/added/<int:added_id>/remove", games.game_line_added_remove),  # POST 추가한 대사 지우기 (28번)
    path("games/<int:pk>/analysis", games.game_analysis),                                  # GET 단계 결과 원본 JSON (5번)
    path("games/<int:pk>/analyze", games.game_analyze),                                    # POST 단계 다시 실행 (9번)
    path("games/<int:pk>/cancel", games.game_cancel),                                      # POST 분석 중지 (10번)
    path("genres", games.genre_list),                                                      # GET 장르 정의: 장르별 단계 (스펙 번호 없음)
    path("videos/<str:name>/file", sources_views.video_file),                               # GET 원본 영상 파일 (재생, Range)
    path("sources", games.source_list),                                                    # GET 고를 수 있는 원본 영상 목록 (12번)
    path("games/<int:pk>/cuts/reviews", games.game_cut_reviews),                           # GET 장면 전환 검수·수정 목록 (19번)
    path("games/<int:pk>/cuts/<int:transition_id>/review", games.game_cut_review),         # POST 장면 전환 검수·수정 저장 (20번)
    path("games/<int:pk>/cuts", games.game_cut_add),                                       # POST 놓친 장면 전환 추가 (21번)
    path("games/<int:pk>/cuts/added/<int:added_id>/remove", games.game_cut_added_remove),  # POST 추가한 장면 전환 지우기 (22번)
    path("games/<int:pk>/shorts", shorts.game_shorts),                                     # GET 숏폼 목록 (16번) · POST 숏폼 만들기 (15번)
    path("games/<int:pk>/scenes/search", shorts.game_scene_search),                       # POST 장면 검색 문장 → 장면 (18번)
    path("shorts/<int:pk>", shorts.short_detail),                                          # GET 숏폼 상태와 결과 (17번)
    path("shorts/<int:pk>/remove", shorts.short_remove),                                   # POST 숏폼 지우기 (25번)
]
