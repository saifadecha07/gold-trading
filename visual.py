import yfinance as yf
import pandas as pd
import matplotlib.pyplot as plt

# 1. กำหนดสัญลักษณ์ของทองคำ (Gold Futures)
ticker = "GC=F"

# 2. ดึงข้อมูลย้อนหลัง
# "1y", "10y", "max" start="2020-01-01", end="2024-01-01" 
print("Downloading Gold data")
gold_data = yf.download(ticker, period="5y")

# 3. แสดงข้อมูล 5 วันแรก  DataFrame ของ Pandas
print("\nFirst 5 days of Gold data:")
print(gold_data.head())

# 4. พล็อตดูกราฟแนวโน้มราคาปิด (Close Price)
plt.figure(figsize=(12, 6))
plt.plot(gold_data.index, gold_data['Close'], label='Gold Close Price', color='orange')

plt.title('Gold Price History (Last 5 Years)')
plt.xlabel('Date')
plt.ylabel('Price (USD)')
plt.legend()
plt.grid(True)
plt.show()