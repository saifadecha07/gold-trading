# -*- coding: utf-8 -*-
"""
Test FinBERT Sentiment API (ProsusAI/finbert via HuggingFace router)
"""
import sys, os
sys.stdout.reconfigure(encoding="utf-8")

os.environ["HF_API_KEY"] = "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"

from gold_agent import _finbert_sentiment

SEP = "=" * 65


def test_bullish_bearish_neutral():
    """ทดสอบว่า model แยก Bullish / Bearish / Neutral ได้"""
    print(f"\n{SEP}")
    print("[ 1 ] Bullish / Bearish / Neutral classification")
    print(SEP)

    cases = [
        ("Gold surges to record high amid inflation fears",          "Bullish"),
        ("Gold rallies as safe-haven demand spikes on war fears",    "Bullish"),
        ("Dollar plunges, gold jumps on Fed pivot expectations",     "Bullish"),
        ("Gold tumbles as strong jobs data boosts dollar",           "Bearish"),
        ("Gold sells off sharply after Fed signals more rate hikes", "Bearish"),
        ("Investors dump gold as risk appetite returns",             "Bearish"),
        ("Gold prices little changed ahead of US CPI data",         "Neutral"),
        ("Gold trades sideways in thin holiday market",              "Neutral"),
    ]

    titles  = [c[0] for c in cases]
    results = _finbert_sentiment(titles)

    correct = 0
    for (title, expected), got in zip(cases, results):
        match = got == expected
        if match:
            correct += 1
        mark = "OK" if match else f"MISMATCH (expected {expected})"
        print(f"  [{mark}]")
        print(f"    title    : {title}")
        print(f"    got      : {got}")

    print(f"\n  => {correct}/{len(cases)} correct")


def test_gold_specific_news():
    """ทดสอบกับ headline ข่าวทองคำจริงๆ"""
    print(f"\n{SEP}")
    print("[ 2 ] Gold-specific headlines")
    print(SEP)

    titles = [
        "XAU/USD climbs above $3,100 as geopolitical tensions escalate",
        "Gold ETF inflows hit 6-month high on recession fears",
        "Central banks increase gold reserves for 13th consecutive month",
        "Gold drops 2% as Treasury yields jump to 5%",
        "IMF warns of global recession; gold seen as safe haven",
    ]

    results = _finbert_sentiment(titles)
    for title, label in zip(titles, results):
        print(f"  {label:8}  {title}")


def test_macro_news():
    """ทดสอบกับข่าว macro ที่กระทบทองคำ"""
    print(f"\n{SEP}")
    print("[ 3 ] Macro headlines affecting gold")
    print(SEP)

    titles = [
        "US CPI rises more than expected, fueling inflation concerns",
        "Federal Reserve cuts interest rates by 25 basis points",
        "US nonfarm payrolls beat forecasts; unemployment falls",
        "China stimulus package boosts global risk sentiment",
        "Iran nuclear talks collapse, Middle East tensions rise",
        "US debt ceiling deal reached, markets stabilize",
    ]

    results = _finbert_sentiment(titles)
    for title, label in zip(titles, results):
        print(f"  {label:8}  {title}")


def test_edge_cases():
    """ทดสอบ edge cases"""
    print(f"\n{SEP}")
    print("[ 4 ] Edge cases")
    print(SEP)

    # empty list
    r = _finbert_sentiment([])
    assert r == [], f"Expected [], got {r}"
    print("  [OK] empty list -> []")

    # single title
    r = _finbert_sentiment(["Gold"])
    assert len(r) == 1 and r[0] in {"Bullish", "Bearish", "Neutral"}
    print(f"  [OK] single word 'Gold' -> {r[0]}")

    # long title
    long_title = "Gold prices are expected to remain elevated throughout the year as central banks continue to accumulate reserves amid persistent inflation and geopolitical uncertainty in Eastern Europe and the Middle East"
    r = _finbert_sentiment([long_title])
    assert r[0] in {"Bullish", "Bearish", "Neutral"}
    print(f"  [OK] long title ({len(long_title)} chars) -> {r[0]}")

    # batch of 10
    titles = [f"Gold news item number {i}" for i in range(10)]
    r = _finbert_sentiment(titles)
    assert len(r) == 10
    assert all(x in {"Bullish", "Bearish", "Neutral"} for x in r)
    print(f"  [OK] batch 10 items -> {r}")


if __name__ == "__main__":
    test_bullish_bearish_neutral()
    test_gold_specific_news()
    test_macro_news()
    test_edge_cases()

    print(f"\n{SEP}")
    print("All FinBERT tests done.")
