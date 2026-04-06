"""
ทดสอบ Gemini API — รันด้วย: python test_gemini.py
"""
import os
try:
    from dotenv import load_dotenv
    load_dotenv()
except ImportError:
    pass

from google import genai
from google.genai import types

API_KEY = os.getenv("GEMINI_API_KEY")
MODEL   = "gemini-2.5-pro"

def test():
    print(f"API Key : {API_KEY[:10]}...")
    print(f"Model   : {MODEL}")
    print("-" * 40)

    client = genai.Client(api_key=API_KEY)
    response = client.models.generate_content(
        model=MODEL,
        contents="Reply with only the word: OK",
        config=types.GenerateContentConfig(
            http_options=types.HttpOptions(timeout=30000)
        )
    )
    print(f"Response: {response.text.strip()}")
    print("-" * 40)
    print("SUCCESS — Gemini API is working")

if __name__ == "__main__":
    try:
        test()
    except Exception as e:
        print(f"ERROR: {e}")
