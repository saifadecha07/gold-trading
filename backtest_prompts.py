"""
backtest_prompts.py — Prompt Templates สำหรับ LLM Backtest
────────────────────────────────────────────────────────────
TRAIN : เพื่อนใส่ข้อมูล 1 ปี (ม.ค. 68 – ธ.ค. 68) เป็น few-shot examples
TEST  : ส่งข้อมูลทีละแท่งเทียน (ม.ค. 69 – เม.ย. 69) ให้ LLM ตัดสินใจ

⚠️  BLIND MODE (แนะนำเปิดเสมอ):
    แทนที่ด้วย T-index และ "Asset X" เพื่อลด Data Leakage
    LLM จะตัดสินใจจากตัวเลข ไม่ใช่จากความจำเหตุการณ์จริง
"""

# ══════════════════════════════════════════════════════════════
# PART 1 — SYSTEM PROMPT (ส่งเป็น system_instruction ครั้งเดียว)
# ══════════════════════════════════════════════════════════════

SYSTEM_PROMPT = """
You are a systematic trading AI for Asset X (an anonymized asset).
Your job is to analyze market indicators and return a structured BUY / SELL / HOLD decision.

IMPORTANT RULES:
- Use ONLY the numbers provided. Do NOT use memorized knowledge of historical events or prices.
- Dates are shown as T-index (e.g. T+0, T+1) — you do not know the actual calendar date.
- Asset name is anonymized — you do not know what asset this is.
- Always output valid JSON in the exact format specified.

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
SCORING SYSTEM (-14 to +14)
━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
Technical (-8 to +8):
  EMA14 > EMA30 → +2   |   EMA14 < EMA30 → -2
  MACD_hist > 0 → +2   |   MACD_hist < 0 → -2
  RSI < 30      → +3   |   RSI > 70      → -3   ← extreme (use only one tier per signal)
  RSI < 40      → +1   |   RSI > 60      → -1   ← moderate
  Price ≤ BB_Lower → +1 |  Price ≥ BB_Upper → -1

Macro (-4 to +4):
  DXY_ROC < 0   → +2   |   DXY_ROC > 0   → -2   ← primary driver
  USDTHB_ROC > 0→ +1   |   USDTHB_ROC < 0→ -1
  VIX > 20      → +1   |   VIX < 15      → -1

News/Catalyst (-2 to +2):
  Bullish signal → +1  |  Bearish signal → -1
  Major catalyst (same direction) → ±1 additional

Decision rule:
  score ≥ +2 → BUY  |  score ≤ -2 → SELL  |  else → HOLD

Regime adjustment:
  TRENDING → standard threshold ±2
  RANGING  → stricter threshold ±4  (EMA crossover in range = false signal)
"""


# ══════════════════════════════════════════════════════════════
# PART 2 — TRAIN PROMPT BUILDER
# ══════════════════════════════════════════════════════════════
# เพื่อนใส่ข้อมูล 1 ปี (ม.ค.68–ธ.ค.68) ผ่าน list ของ dict
# แต่ละ dict = 1 ตัวอย่างที่รู้ผลลัพธ์ที่ถูกต้องแล้ว

def build_train_prompt(examples: list[dict]) -> str:
    """
    สร้าง few-shot section จากข้อมูล 1 ปีที่เพื่อนให้มา

    examples = list of dict โดยแต่ละ dict มี keys:
      t_index      : int    — ลำดับแท่ง (0, 1, 2, ...)
      close        : float  — ราคาปิด
      ema14        : float
      ema30        : float
      macd_hist    : float
      rsi          : float
      bb_upper     : float
      bb_lower     : float
      atr          : float
      regime       : str    — "TRENDING" หรือ "RANGING"
      dxy_roc      : float  — % change
      usdthb_roc   : float  — % change
      vix          : float
      news_score   : int    — -2 ถึง +2
      correct_action: str   — "BUY" / "SELL" / "HOLD" (เฉลยจากข้อมูลจริง)
      score        : int    — score ที่คำนวณได้
      outcome      : str    — "WIN" / "LOSS" / "NEUTRAL" (ผลจริงหลังจากนั้น)
      reasoning    : str    — อธิบายสั้นๆ ว่าทำไมถึงตัดสินใจแบบนี้

    แนะนำ: ใส่ 5-10 ตัวอย่าง คัดที่มี signal ชัดเจน (WIN) และ 1-2 กรณี LOSS เพื่อให้ LLM รู้ว่า pattern ไหนควรระวัง
    """
    if not examples:
        return "# TRAINING EXAMPLES\n(No examples provided)"

    lines = ["# TRAINING EXAMPLES (ข้อมูลจากปี 68 — เรียนรู้รูปแบบนี้)"]
    lines.append("ตัวอย่างต่อไปนี้คือการตัดสินใจที่ถูกต้องจากข้อมูลในอดีต ใช้เป็นแนวทางการตัดสินใจ\n")

    for i, ex in enumerate(examples, 1):
        ema_label  = "EMA14 > EMA30 (bullish)" if ex["ema14"] > ex["ema30"] else "EMA14 < EMA30 (bearish)"
        macd_label = "positive" if ex["macd_hist"] > 0 else "negative"
        dxy_label  = "DXY falling (bullish)" if ex["dxy_roc"] < 0 else "DXY rising (bearish)"
        outcome_emoji = "✅" if ex.get("outcome") == "WIN" else "❌" if ex.get("outcome") == "LOSS" else "➖"

        lines.append(f"--- Example {i} {outcome_emoji} ({ex.get('outcome','')}) ---")
        lines.append(f"State (T{ex['t_index']:+d}):")
        lines.append(f"  {ema_label}")
        lines.append(f"  MACD_hist={ex['macd_hist']:+.2f} ({macd_label})")
        lines.append(f"  RSI={ex['rsi']:.1f}")
        lines.append(f"  BB_Upper={ex['bb_upper']:.2f} | BB_Lower={ex['bb_lower']:.2f} | Price={ex['close']:.2f}")
        lines.append(f"  {dxy_label} (ROC={ex['dxy_roc']:+.3f}%)")
        lines.append(f"  USDTHB_ROC={ex['usdthb_roc']:+.3f}% | VIX={ex['vix']:.1f}")
        lines.append(f"  News score={ex['news_score']:+d}")
        lines.append(f"  Regime={ex['regime']} | Calculated score={ex['score']:+d}")
        lines.append("Correct decision:")
        lines.append(f'  {{"action":"{ex["correct_action"]}","reasoning":"{ex.get("reasoning","")}"}}\n')

    return "\n".join(lines)


# ══════════════════════════════════════════════════════════════
# PART 3 — TEST PROMPT BUILDER (ส่งทีละแท่งช่วง ม.ค.69–เม.ย.69)
# ══════════════════════════════════════════════════════════════

def build_test_prompt(
    t_index:       int,
    close:         float,
    ema14:         float,
    ema30:         float,
    macd_hist:     float,
    rsi:           float,
    bb_upper:      float,
    bb_lower:      float,
    atr:           float,
    regime:        str,
    dxy_roc:       float,
    usdthb_roc:    float,
    vix:           float,
    news_score:    int,
    derived_score: int,
    blind_mode:    bool = True,
) -> str:
    """
    สร้าง prompt สำหรับ 1 แท่งเทียนในช่วง test (ม.ค.69–เม.ย.69)
    ส่ง SYSTEM_PROMPT + build_train_prompt() + build_test_prompt() รวมกันเป็น 1 request
    """
    date_label  = f"T{t_index:+d}" if blind_mode else f"candle #{t_index}"
    asset_label = "Asset X" if blind_mode else "XAU/USD"
    threshold   = 4 if regime == "RANGING" else 2

    return f"""
# CURRENT STATE TO EVALUATE ({asset_label} — {date_label})

Technical:
  Close    = {close:.2f}
  EMA14    = {ema14:.2f}  |  EMA30 = {ema30:.2f}  →  {"EMA14 > EMA30" if ema14 > ema30 else "EMA14 < EMA30"}
  MACD_hist= {macd_hist:+.3f}
  RSI      = {rsi:.1f}
  BB_Upper = {bb_upper:.2f}  |  BB_Lower = {bb_lower:.2f}
  ATR14    = {atr:.2f}
  Regime   = {regime}

Macro:
  DXY_ROC    = {dxy_roc:+.3f}%
  USDTHB_ROC = {usdthb_roc:+.3f}%
  VIX        = {vix:.1f}

News:
  Anonymized sentiment score = {news_score:+d}
  (+1=bullish | -1=bearish | 0=neutral)

Pre-calculated score (verify this): {derived_score:+d}
Required threshold for this candle: |score| ≥ {threshold} ({regime})

━━━━━━━━━━━━━━━━━━━━━━━━━━━━━━
REASONING CHAIN (ทำตามลำดับ):

STEP 1 — คำนวณ score ทีละกลุ่ม แล้วยืนยัน/แก้ไข derived score
STEP 2 — ตรวจ regime threshold: {regime} → ต้องการ |score| ≥ {threshold}
STEP 3 — ตัดสินใจ: ผ่าน threshold → BUY/SELL | ไม่ผ่าน → HOLD

Return ONLY valid JSON:
{{"action":"BUY"|"SELL"|"HOLD","confidence_score":<0.1-1.0>,"score_breakdown":{{"tech":<int>,"macro":<int>,"news":<int>,"total":<int>}},"reasoning":"[S1 score] [S2 threshold check] [S3 decision]"}}
"""


# ══════════════════════════════════════════════════════════════
# PART 4 — FULL PROMPT ASSEMBLER
# ══════════════════════════════════════════════════════════════
# รวม system + train + test เป็น 1 prompt พร้อมส่ง API

def assemble_full_prompt(train_examples: list[dict], test_kwargs: dict) -> str:
    """
    รวม 3 ส่วนเป็น 1 prompt สำหรับส่ง Gemini API ครั้งเดียว

    train_examples : list[dict] จาก build_train_prompt()
    test_kwargs    : dict ที่มี keys เดียวกับ build_test_prompt()
    """
    return "\n\n".join([
        SYSTEM_PROMPT,
        build_train_prompt(train_examples),
        build_test_prompt(**test_kwargs),
    ])


# ══════════════════════════════════════════════════════════════
# ตัวอย่าง structure ที่เพื่อนต้องเตรียมให้
# ══════════════════════════════════════════════════════════════
EXAMPLE_TRAIN_DATA_STRUCTURE = [
    {
        "t_index":       0,
        "close":         2485.3,
        "ema14":         2487.1,
        "ema30":         2463.5,
        "macd_hist":     2.8,
        "rsi":           41.2,
        "bb_upper":      2510.0,
        "bb_lower":      2460.0,
        "atr":           18.5,
        "regime":        "TRENDING",
        "dxy_roc":       -0.35,
        "usdthb_roc":    0.12,
        "vix":           21.3,
        "news_score":    1,
        "score":         7,
        "correct_action":"BUY",
        "outcome":       "WIN",
        "reasoning":     "EMA golden cross + DXY falling + oversold RSI — strong confluence",
    },
    # ใส่ตัวอย่างเพิ่มจากข้อมูลจริง ม.ค.68–ธ.ค.68 ที่เพื่อนเตรียมให้
]


if __name__ == "__main__":
    print("=== SYSTEM PROMPT ===")
    print(SYSTEM_PROMPT[:200], "...\n")

    print("=== TRAIN PROMPT (จาก example data) ===")
    print(build_train_prompt(EXAMPLE_TRAIN_DATA_STRUCTURE), "\n")

    print("=== TEST PROMPT (1 แท่งตัวอย่าง) ===")
    print(build_test_prompt(
        t_index=0, close=2485.3, ema14=2487.1, ema30=2463.5,
        macd_hist=2.8, rsi=41.2, bb_upper=2510.0, bb_lower=2460.0,
        atr=18.5, regime="TRENDING", dxy_roc=-0.35, usdthb_roc=0.12,
        vix=21.3, news_score=1, derived_score=7, blind_mode=True,
    ))
