"""Gemini REST 호출 (api 가 직접 부르는 LLM, 12-04: 장면 검색). analyzer pipeline/llm.py 와 같은 방식.

분석에 쓰는 LLM(번역·장면 설명·추천 장면)은 analyzer 가 부르고, 사용자의 요청에 바로 답하는 LLM(검색)은 api 가 부른다.
키는 GEMINI_API_KEY, 모델은 GEMINI_MODEL (기본 analyzer 와 같은 gemini-3.8-flash).
"""

import json
import os

import requests

from core.exceptions import ApiError

API = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODEL = "gemini-3.8-flash"


def generate_json(system: str, user: str, schema: dict, temperature: float = 0.1, timeout: float = 60) -> dict:
    """JSON 으로만 답하게 한다 (응답 스키마 지정). 실패하면 ApiError 502."""
    key = os.environ.get("GEMINI_API_KEY")
    if not key:
        raise ApiError("GEMINI_API_KEY 가 없어 문장 검색을 할 수 없습니다", 503)
    model = os.environ.get("GEMINI_MODEL", DEFAULT_MODEL)
    body = {"systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": temperature, "responseMimeType": "application/json", "responseSchema": schema}}
    try:
        r = requests.post(f"{API}/{model}:generateContent", json=body, headers={"x-goog-api-key": key}, timeout=timeout)
        r.raise_for_status()
        text = r.json()["candidates"][0]["content"]["parts"][0]["text"]
        return json.loads(text)
    except (requests.RequestException, KeyError, IndexError, ValueError) as e:
        raise ApiError(f"LLM 호출 실패: {type(e).__name__}", 502) from e
