"""Adapter — Google Gemini LLM client."""
from __future__ import annotations
import json
import re
import time

from ...config.settings import (
    GEMINI_API_KEY, GEMINI_TRADING_MODEL, GEMINI_FALLBACK_MODEL,
    GEMINI_THINKING_LEVEL, GEMINI_FALLBACK_THINKING_LEVEL, LLM_MAX_RETRIES,
)


class GeminiClient:
    def __init__(self):
        from google import genai
        self._client = genai.Client(api_key=GEMINI_API_KEY)

    def call(self, prompt: str) -> dict:
        """Call LLM, return parsed decision dict.  Retries with fallback model."""
        models = [
            (GEMINI_TRADING_MODEL, GEMINI_THINKING_LEVEL),
            (GEMINI_TRADING_MODEL, GEMINI_THINKING_LEVEL),
            (GEMINI_FALLBACK_MODEL, GEMINI_FALLBACK_THINKING_LEVEL),
        ]
        last_err = None
        for attempt, (model, thinking) in enumerate(models[:LLM_MAX_RETRIES]):
            try:
                from google.genai import types
                config = types.GenerateContentConfig(
                    thinking_config=types.ThinkingConfig(thinking_budget=_thinking_budget(thinking)),
                    temperature=0.0,
                )
                response = self._client.models.generate_content(
                    model=model,
                    contents=prompt,
                    config=config,
                )
                text = response.text or ""
                return self._parse(text)
            except Exception as e:
                last_err = e
                print(f"[LLM] attempt {attempt+1} failed ({model}): {e}")
                if attempt < LLM_MAX_RETRIES - 1:
                    time.sleep(2 ** attempt)
        raise last_err

    @staticmethod
    def _parse(text: str) -> dict:
        match = re.search(r"\{.*\}", text, re.DOTALL)
        if not match:
            raise ValueError(f"LLM response has no JSON: {text[:200]}")
        return json.loads(match.group())


def _thinking_budget(level: str) -> int:
    return {"low": 1024, "medium": 8192, "high": 24576}.get(level, 8192)
