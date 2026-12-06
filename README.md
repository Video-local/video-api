# video-api

하이라이트 스튜디오의 **백엔드**입니다. 분석을 analyzer에 맡기고 결과를 저장하며, 사람 검수를 받고, 문장으로 장면을 찾고, 숏폼 렌더를 요청합니다.

![Django](https://img.shields.io/badge/Django-092E20?style=flat&logo=django&logoColor=white)
![DRF](https://img.shields.io/badge/DRF-A30000?style=flat&logo=django&logoColor=white)
![PostgreSQL](https://img.shields.io/badge/PostgreSQL-4169E1?style=flat&logo=postgresql&logoColor=white)
![MinIO](https://img.shields.io/badge/MinIO-C72E49?style=flat&logo=minio&logoColor=white)
![Docker](https://img.shields.io/badge/Docker%20Compose-2496ED?style=flat&logo=docker&logoColor=white)
![Gemini](https://img.shields.io/badge/Gemini-8E75B2?style=flat&logo=googlegemini&logoColor=white)

- **기간**: 2026.11 ~ 진행 중 · 개인 프로젝트
- **테스트**: 160개

## 하이라이트 스튜디오

| 레포 | 역할 |
| --- | --- |
| [video-analyzer](https://github.com/Video-local/video-analyzer) | 영상 분석, 장면 추천, 숏폼 렌더 (FastAPI) |
| **video-api** (여기) | 결과 저장, 사람 검수, 장면 검색, 숏폼 요청 (Django REST) |
| [video-ui](https://github.com/Video-local/video-ui) | 화면: 영상 올리기, 추천 장면, 검수, 숏폼 만들기 (Django 템플릿) |

세 레포를 같이 띄우는 `docker-compose.yml`이 이 레포에 있습니다.

## 주요 기능

| 기능 | 설명 |
| --- | --- |
| 영상 · 분석 | 영상 등록, 분석 시작·중지, 단계별 결과 |
| 사람 검수 | 장면 전환(통과·불통, 위치·종류 수정, 추가)과 대사(O/X, 고치기) |
| 장면 검색 | 문장 → 검색 조건 → 장면 (LoL, 드라마 모두) |
| 숏폼 | 고른 장면으로 숏폼 만들기, 목록, 지우기 |
| 드라마 등장인물 | 얼굴과 배우 맞추기 |

## 핵심 구현

### 1. 렌더를 기다리지 않는 숏폼 요청

- api는 렌더 작업만 등록하고 바로 응답하며, 렌더는 analyzer가 줄을 세워 처리 (새 요청 응답 **12ms**, 로컬 측정)
- 구간·자막·제목·분석 버전을 해시한 키에 DB 고유 제약을 걸어, 같은 요청은 렌더 없이 기존 숏폼을 돌려줌 (같은 요청 20번 응답 중간값 **4.3ms**)
- analyzer가 재시작돼 작업 기록을 잃으면 같은 내용으로 다시 맡기고, 결과는 임시 파일에 쓴 뒤 이름을 바꿔 반쯤 쓴 파일이 보이지 않게 함

### 2. 다시 분석해도 남는 검수

검수는 분석 결과와 따로 저장합니다. 다시 분석해도 원래 장면 전환·대사가 그대로면 검수가 남고, 원래 결과가 바뀐 수정만 버립니다.

### 3. 장르를 나눈 모델

LoL만 다루던 영상 표를 공통 `Video`와 장르별 정보(`LolGame`, `DramaEpisode`)로 나누고, 코드도 `domain/common`, `domain/esport/lol`, `domain/drama`로 정리했습니다. 장르 정의(단계, 입력 칸, 상세 탭)는 analyzer 한 곳에 두고, api와 화면은 그 정의(`config/genres.json`)를 그대로 읽습니다.

### 4. 스펙 먼저

엔드포인트는 구글 스펙 시트에 번호를 붙여 먼저 정리한 뒤 구현합니다. 코드의 `@extend_schema(summary="N. ...")` 번호가 시트 번호와 같습니다.

## 실행

```bash
cp .env.example .env
docker compose up --build        # ui :8000 + api :8002 + analyzer :8001 + MinIO :9000
docker compose exec api python manage.py test
```

OpenAPI 문서는 http://localhost:8002/api/docs/ 에서 볼 수 있습니다. 엔드포인트 묶음, 폴더 구조, MinIO 저장 위치는 [docs/DEVELOPMENT.md](docs/DEVELOPMENT.md)에 있습니다.
