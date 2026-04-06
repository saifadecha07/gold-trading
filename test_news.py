# -*- coding: utf-8 -*-
"""
Test Section 3 + Section 5 News Pipeline
  Section 3 : get_yahoo_gold_news, get_finnhub_market_news, fetch_all_news
  Section 5 : _finbert_sentiment, fetch_news_with_sentiment, generate_news_state
"""
import sys, os
sys.stdout.reconfigure(encoding="utf-8")

os.environ.setdefault("FINNHUB_API_KEY", "d78krkhr01qp0fl5j9i0d78krkhr01qp0fl5j9ig")
os.environ.setdefault("HF_API_KEY",      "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")
# GEMINI_API_KEY ดึงจาก env ที่ตั้งไว้ใน system (ใช้สำหรับ sentiment + trading decision)

from gold_agent import (
    # Section 3
    get_yahoo_gold_news,
    get_finnhub_market_news,
    fetch_all_news,
    # Section 5
    _finbert_sentiment,
    fetch_news_with_sentiment,
    generate_news_state,
)

SEP  = "=" * 65
SEP2 = "-" * 65


# ==================================================================
# SECTION 3 — RAW NEWS FETCHING
# ==================================================================
def test_s3_yahoo():
    print(f"\n{SEP}")
    print("[ S3-1 ] get_yahoo_gold_news()")
    print(SEP)
    results = get_yahoo_gold_news(limit=5)
    if not results:
        print("  WARN: no data (timeout or RSS format changed)")
        return
    expected_keys = {"source", "title", "url", "date", "sentiment"}
    for i, item in enumerate(results, 1):
        missing = expected_keys - item.keys()
        ok = "OK" if not missing else f"FAIL missing={missing}"
        print(f"  [{ok}] #{i}  {item.get('title','')[:60]}")
        print(f"         date={item.get('date','')}  sentiment={item.get('sentiment')}")
    print(f"\n  => {len(results)} items")


def test_s3_finnhub():
    print(f"\n{SEP}")
    print("[ S3-2 ] get_finnhub_market_news()")
    print(SEP)
    key = os.environ.get("FINNHUB_API_KEY", "")
    if not key:
        print("  WARN: FINNHUB_API_KEY not set — skipped")
        return
    results = get_finnhub_market_news(limit=5)
    if not results:
        print("  WARN: no data (check API key / rate limit)")
        return
    for i, item in enumerate(results, 1):
        print(f"  [OK] #{i}  {item.get('title','')[:60]}")
        print(f"         date={item.get('date','')}  source={item.get('source','')}")
    print(f"\n  => {len(results)} items")


def test_s3_fetch_all():
    print(f"\n{SEP}")
    print("[ S3-3 ] fetch_all_news() — original formatted strings")
    print(SEP)
    result = fetch_all_news(limit_each=3)
    assert isinstance(result, dict), "Should return dict"
    assert "Yahoo_Gold" in result and "Finnhub_Macro" in result
    for source, text in result.items():
        print(f"\n  [{source}]")
        for entry in text.split(" | "):
            print(f"    * {entry[:90]}")
    print(f"\n  [OK] fetch_all_news keys: {set(result.keys())}")


# ==================================================================
# SECTION 5 — FINBERT SENTIMENT
# ==================================================================
def test_s5_finbert_direct():
    print(f"\n{SEP}")
    print("[ S5-1 ] _finbert_sentiment() — direct API call")
    print(SEP)
    titles = [
        "Gold surges to record high as inflation fears mount",
        "Dollar strengthens, gold falls sharply on Fed rate hike",
        "Gold prices steady ahead of US jobs report",
    ]
    results = _finbert_sentiment(titles)
    valid = {"Bullish", "Bearish", "Neutral"}
    all_ok = True
    for title, label in zip(titles, results):
        ok = label in valid
        if not ok:
            all_ok = False
        print(f"  [{'OK' if ok else 'FAIL'}] {label:8}  {title[:60]}")
    print(f"\n  => {'All valid' if all_ok else 'SOME INVALID'}")


def test_s5_finbert_edge():
    print(f"\n{SEP}")
    print("[ S5-2 ] _finbert_sentiment() — edge cases")
    print(SEP)
    r = _finbert_sentiment([])
    assert r == [], f"Expected [], got {r}"
    print("  [OK] empty list -> []")

    r = _finbert_sentiment(["Gold price update"])
    assert len(r) == 1 and r[0] in {"Bullish", "Bearish", "Neutral"}
    print(f"  [OK] single item -> {r[0]}")

    titles = [f"Gold news number {i}" for i in range(6)]
    r = _finbert_sentiment(titles)
    assert len(r) == 6
    print(f"  [OK] 6 items -> {r}")


def test_s5_fetch_news_with_sentiment():
    print(f"\n{SEP}")
    print("[ S5-3 ] fetch_news_with_sentiment()")
    print(SEP)
    result = fetch_news_with_sentiment(limit_each=3)

    assert {"Yahoo_Gold", "Finnhub_Macro", "sentiment_score"} <= result.keys()
    print(f"  [OK] keys: {set(result.keys())}")

    score = result["sentiment_score"]
    assert isinstance(score, int)
    print(f"  [OK] sentiment_score = {score:+d}")

    valid = {"Bullish", "Bearish", "Neutral"}
    for source in ("Yahoo_Gold", "Finnhub_Macro"):
        items = result[source]
        print(f"\n  [{source}] — {len(items)} items")
        for i, item in enumerate(items, 1):
            sent     = item.get("sentiment", "MISSING")
            txt_src  = item.get("_text_source", "?")
            ok       = sent in valid
            print(f"    [{'OK' if ok else 'FAIL'}] #{i} {sent:8} [{txt_src:10}]  {item.get('title','')[:50]}")
            assert ok, f"Invalid sentiment '{sent}'"

    print(f"\n  => fetch_news_with_sentiment passed")
    return result


def test_s5_generate_news_state(news: dict):
    print(f"\n{SEP}")
    print("[ S5-4 ] generate_news_state() — real data")
    print(SEP)
    output = generate_news_state(news)
    assert "# 3. NEWS SENTIMENT" in output
    assert "Overall sentiment score" in output
    assert "Yahoo/Gold" in output
    assert "Finnhub/Macro" in output
    print(output)
    print(f"\n  [OK] {len(output)} chars")


def test_s5_generate_empty():
    print(f"\n{SEP}")
    print("[ S5-5 ] generate_news_state() — empty input")
    print(SEP)
    output = generate_news_state({"Yahoo_Gold": [], "Finnhub_Macro": [], "sentiment_score": 0})
    assert "No update" in output
    print(output)
    print("  [OK]")


def test_s5_generate_mock():
    print(f"\n{SEP}")
    print("[ S5-6 ] generate_news_state() — mock data (no API)")
    print(SEP)
    mock = {
        "Yahoo_Gold": [
            {"source": "Yahoo", "title": "Gold hits all-time high", "url": "", "date": "2026-04-05", "sentiment": "Bullish"},
            {"source": "Yahoo", "title": "Gold retreats on profit taking", "url": "", "date": "2026-04-05", "sentiment": "Bearish"},
        ],
        "Finnhub_Macro": [
            {"source": "Reuters",    "title": "Fed holds rates steady",       "url": "", "date": "2026-04-05", "sentiment": "Neutral"},
            {"source": "Bloomberg",  "title": "US inflation cools, dollar falls", "url": "", "date": "2026-04-05", "sentiment": "Bullish"},
        ],
        "sentiment_score": 1,
    }
    output = generate_news_state(mock)
    assert "+1" in output and "-1" in output
    assert "Bullish" in output and "Bearish" in output and "Neutral" in output
    print(output)
    print("  [OK]")


# ==================================================================
if __name__ == "__main__":
    # --- Section 3 ---
    print(f"\n{'#'*65}")
    print("  SECTION 3 — RAW NEWS FETCHING")
    print(f"{'#'*65}")
    test_s3_yahoo()
    test_s3_finnhub()
    test_s3_fetch_all()

    # --- Section 5 ---
    print(f"\n{'#'*65}")
    print("  SECTION 5 — FINBERT SENTIMENT")
    print(f"{'#'*65}")
    test_s5_finbert_direct()
    test_s5_finbert_edge()
    news = test_s5_fetch_news_with_sentiment()
    test_s5_generate_news_state(news)
    test_s5_generate_empty()
    test_s5_generate_mock()

    print(f"\n{SEP}")
    print("All tests done.")
