# -*- coding: utf-8 -*-
"""
เปรียบเทียบ FinBERT: title-only vs title+article (URL content)
วัดว่าการดึง URL มาช่วยให้ sentiment ต่างจากเดิมแค่ไหน
"""
import sys, os, time, requests
sys.stdout.reconfigure(encoding="utf-8")

os.environ["HF_API_KEY"]      = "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"
os.environ["FINNHUB_API_KEY"] = "d78krkhr01qp0fl5j9i0d78krkhr01qp0fl5j9ig"

from gold_agent import (
    _finbert_sentiment,
    _fetch_article_text,
    _cached,
    get_yahoo_gold_news,
    get_finnhub_market_news,
)

SEP = "=" * 70


def run_comparison(limit_each=3):
    # ดึงข่าวจาก cache
    yahoo_items   = list(_cached("yahoo",   30, lambda: get_yahoo_gold_news(limit=limit_each)))
    finnhub_items = list(_cached("finnhub", 60, lambda: get_finnhub_market_news(limit=limit_each)))
    all_items = yahoo_items + finnhub_items

    print(f"\n{SEP}")
    print(f"  ดึง article จาก URL...")
    print(SEP)

    # --- ดึง article content ---
    articles = []
    for item in all_items:
        t0      = time.time()
        content = _fetch_article_text(item.get("url", ""))
        elapsed = time.time() - t0
        articles.append(content)
        status  = f"{len(content)} chars" if content else "FAILED"
        print(f"  [{status:12}] ({elapsed:.1f}s)  {item['title'][:60]}")

    # --- Mode A: title only ---
    titles_only = [item["title"] for item in all_items]
    sent_title  = _finbert_sentiment(titles_only)

    # --- Mode B: title + article ---
    texts_full = []
    for item, article in zip(all_items, articles):
        if article:
            texts_full.append(f"{item['title']}. {article}"[:512])
        else:
            texts_full.append(item["title"])
    sent_full = _finbert_sentiment(texts_full)

    # --- แสดงผลเปรียบเทียบ ---
    print(f"\n{SEP}")
    print(f"  {'#':<3} {'SOURCE':<12} {'TITLE-ONLY':<10} {'TITLE+URL':<10} {'CHANGED?':<8}  TITLE")
    print(SEP)

    changed = 0
    for i, (item, st, sf, article) in enumerate(zip(all_items, sent_title, sent_full, articles), 1):
        diff   = st != sf
        if diff:
            changed += 1
        mark   = "<<< DIFF" if diff else ""
        src    = item.get("source", "?")[:10]
        title  = item["title"][:52]
        url_ok = "url" if article else "title"
        print(f"  {i:<3} {src:<12} {st:<10} {sf:<10} {url_ok:<8}  {title}  {mark}")

    print(f"\n{SEP}")
    print(f"  รวม {len(all_items)} ข่าว | เปลี่ยนผล: {changed} ข่าว | ไม่เปลี่ยน: {len(all_items)-changed} ข่าว")

    # --- Net score เปรียบเทียบ ---
    score_map = {"Bullish": +1, "Bearish": -1, "Neutral": 0}
    net_title = sum(score_map.get(s, 0) for s in sent_title)
    net_full  = sum(score_map.get(s, 0) for s in sent_full)
    overall_t = "Bullish" if net_title > 0 else "Bearish" if net_title < 0 else "Neutral"
    overall_f = "Bullish" if net_full  > 0 else "Bearish" if net_full  < 0 else "Neutral"

    print(f"\n  Net score (title-only) : {net_title:+d} → {overall_t}")
    print(f"  Net score (title+url)  : {net_full:+d}  → {overall_f}")

    if net_title == net_full:
        print(f"\n  => Net score ไม่ต่างกัน (URL content ไม่เปลี่ยน signal รวม)")
    else:
        print(f"\n  => Net score ต่างกัน! URL content ทำให้ signal รวมเปลี่ยน")


if __name__ == "__main__":
    run_comparison(limit_each=3)
