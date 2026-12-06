"""MinIO(S3 호환) 접근.

- 클라이언트: api 컨테이너 → MinIO (S3_ENDPOINT_URL). 조회·삭제·버킷 관리
- 브라우저용 주소는 S3_PUBLIC_ENDPOINT_URL 로 만든다 (public_url, 공개 경로만)

버킷 구조 (12-04, analyzer 가 결과를 올리고 api 는 읽기만 한다. analyzer pipeline/store.py)
- raw/<영상>/manifest.json   가장 최근 실행과 실행 목록(시간순)
- raw/<영상>/<실행>/      실행 하나(4자리 해시)의 중간 결과를 파일마다 따로 (work/*.json, 드라마 옆 파일, scene_index.json, faces/)
- lol/… · drama/…/<영상>/<실행>/analyzer.json   최종 결과 (위치는 raw/<영상>/manifest.json 의 bundle_key). 다시 분석해도 덮어쓰지 않음
- shorts/<key>.mp4       숏폼 (analyzer 가 렌더해 올림)
- config/genres.json     장르 정의 (analyzer pipeline/genres.py export)

공개 범위
- shorts/ 는 공개 읽기 (버킷 정책). 브라우저가 숏폼 mp4 를 서명 없는 public_url 로 바로 재생한다.
- raw/<영상>/<실행>/faces/ 도 공개 읽기: 드라마 등장인물 얼굴 썸네일 (DB 에 주소를 두고 오래 쓰므로 만료되는 presigned 가 아님).
- 나머지는 비공개. api 가 내부 클라이언트로 읽는다.

DB에는 key 만 저장한다 (예: shorts/<key>.mp4).
"""

import json
from fnmatch import fnmatchcase
from functools import cache

import boto3
from botocore.client import Config
from botocore.exceptions import ClientError
from django.conf import settings

PUBLIC_PATTERNS = ("shorts/*", "raw/*/faces/*")  # 숏폼 mp4 (브라우저가 바로 재생) · 등장인물 얼굴 썸네일

# 저장소가 꺼져 있거나 막혀 있을 때 오래 멈추지 않도록 짧게 둔다
_CONFIG = Config(
    signature_version="s3v4",
    s3={"addressing_style": "path"},
    connect_timeout=3,
    read_timeout=10,
    retries={"max_attempts": 2, "mode": "standard"},
)


def _client(endpoint: str):
    return boto3.client(
        "s3",
        endpoint_url=endpoint,
        aws_access_key_id=settings.S3_ACCESS_KEY,
        aws_secret_access_key=settings.S3_SECRET_KEY,
        region_name=settings.S3_REGION,
        config=_CONFIG,
    )


@cache
def client():
    """내부 접근용 S3 클라이언트."""
    return _client(settings.S3_ENDPOINT_URL)


def _error_code(e: ClientError) -> str:
    return str(e.response.get("Error", {}).get("Code", ""))


def ensure_bucket() -> bool:
    """버킷이 없으면 만든다. 새로 만들었으면 True.

    list_buckets(계정 전체 권한)가 아니라 head_bucket 으로 확인해서,
    버킷 하나만 허용된 외부 저장소 키에서도 동작한다.
    """
    s3, bucket = client(), settings.S3_BUCKET
    try:
        s3.head_bucket(Bucket=bucket)
        return False
    except ClientError as e:
        if _error_code(e) not in ("404", "NoSuchBucket", "NotFound"):
            raise
    try:
        s3.create_bucket(Bucket=bucket)
    except ClientError as e:  # 동시에 만들어진 경우
        if _error_code(e) not in ("BucketAlreadyOwnedByYou", "BucketAlreadyExists"):
            raise
        return False
    return True


def ensure_public_read() -> None:
    """PUBLIC_PATTERNS 에 맞는 객체를 누구나 읽을 수 있게 버킷 정책을 건다 (숏폼 재생용)."""
    bucket = settings.S3_BUCKET
    policy = {
        "Version": "2012-10-17",
        "Statement": [{
            "Sid": "PublicReadHls",
            "Effect": "Allow",
            "Principal": {"AWS": ["*"]},
            "Action": ["s3:GetObject"],
            "Resource": [f"arn:aws:s3:::{bucket}/{p}" for p in PUBLIC_PATTERNS],
        }],
    }
    client().put_bucket_policy(Bucket=bucket, Policy=json.dumps(policy))


def public_url(key: str | None) -> str | None:
    """공개 경로(shorts/)의 서명 없는 주소. key 가 없으면 None."""
    if not key:
        return None
    if not is_public(key):
        raise ValueError(f"공개 경로가 아님: {key}")
    return f"{settings.S3_PUBLIC_ENDPOINT_URL.rstrip('/')}/{settings.S3_BUCKET}/{key}"


def is_public(key: str) -> bool:
    return any(fnmatchcase(key, p) for p in PUBLIC_PATTERNS)


def get_json(key: str):
    """저장소의 json 파일을 읽는다. 없으면 None.

    Raises:
        botocore 오류: 저장소에 닿지 못함 (없는 파일이 아닌 경우).
    """
    try:
        body = client().get_object(Bucket=settings.S3_BUCKET, Key=key)["Body"].read()
    except ClientError as e:
        if _error_code(e) in ("NoSuchKey", "404", "NotFound"):
            return None
        raise
    return json.loads(body.decode("utf-8"))


def delete_file(key: str) -> None:
    """저장소 key 를 지운다 (없어도 오류 아님)."""
    client().delete_object(Bucket=settings.S3_BUCKET, Key=key)
