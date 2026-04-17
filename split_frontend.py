import re

with open('index.html', 'r', encoding='utf-8') as f:
    content = f.read()

# Extract CSS
style_match = re.search(r'<style>(.*?)</style>', content, re.DOTALL)
if style_match:
    css_content = style_match.group(1).strip()
    
    # Add Toast CSS
    toast_css = """
/* ── Toast Notification ─────────────────────────────── */
#toastContainer {
  position: fixed;
  bottom: 20px;
  right: 20px;
  display: flex;
  flex-direction: column;
  gap: 10px;
  z-index: 9999;
}
.toast {
  background: #333;
  color: #fff;
  padding: 12px 20px;
  border-radius: 8px;
  box-shadow: 0 4px 12px rgba(0,0,0,0.15);
  font-size: 13px;
  opacity: 0;
  transform: translateY(20px);
  transition: all 0.3s ease;
  display: flex;
  align-items: center;
  gap: 8px;
}
.toast.show {
  opacity: 1;
  transform: translateY(0);
}
.toast.error { background: #ef4444; }
.toast.success { background: #22c55e; }
.toast.warning { background: #f59e0b; }
"""
    css_content += "\n" + toast_css
    
    with open('styles.css', 'w', encoding='utf-8') as f:
        f.write(css_content)

# Extract JS
script_match = re.search(r'<script>\n// ── Config(.*?)</script>', content, re.DOTALL)
if script_match:
    js_content = "// ── Config" + script_match.group(1).strip()
    
    # Add Toast JS
    toast_js = """
// ── Toast Notification ────────────────────────────────────────────────────────
function showToast(message, type = 'error') {
  const container = document.getElementById('toastContainer');
  if (!container) return;
  const toast = document.createElement('div');
  toast.className = `toast ${type}`;
  let icon = 'ℹ️';
  if (type === 'error') icon = '❌';
  if (type === 'success') icon = '✅';
  if (type === 'warning') icon = '⚠️';
  toast.innerHTML = `<span>${icon}</span> <span>${message}</span>`;
  container.appendChild(toast);
  
  setTimeout(() => toast.classList.add('show'), 10);
  
  setTimeout(() => {
    toast.classList.remove('show');
    setTimeout(() => toast.remove(), 300);
  }, 3000);
}
"""
    js_content = toast_js + "\n" + js_content
    
    # Replace console.error with showToast
    js_content = js_content.replace('console.error("[/api/market ERROR]", json.error);', 'showToast("เกิดข้อผิดพลาดในการดึงข้อมูลตลาด", "error"); console.error("[/api/market ERROR]", json.error);')
    js_content = js_content.replace('console.error("Market fetch error", e);', 'showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (Market)", "error"); console.error("Market fetch error", e);')
    js_content = js_content.replace('console.error("Macro sparklines error", e);', 'showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (Macro)", "error"); console.error("Macro sparklines error", e);')
    js_content = js_content.replace('console.error("News error", e);', 'showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (News)", "error"); console.error("News error", e);')
    js_content = js_content.replace('console.error("History error", e);', 'showToast("เชื่อมต่อเซิร์ฟเวอร์ไม่ได้ (History)", "error"); console.error("History error", e);')
    js_content = js_content.replace('document.getElementById("recSub").textContent = "เกิดข้อผิดพลาด — ลองใหม่อีกครั้ง";', 'document.getElementById("recSub").textContent = "เกิดข้อผิดพลาด — ลองใหม่อีกครั้ง"; showToast("เกิดข้อผิดพลาดในการดึงข้อมูล AI", "error");')
    js_content = js_content.replace('document.getElementById("recSub").textContent = "ไม่สามารถเชื่อมต่อ — กำลังลองใหม่...";', 'document.getElementById("recSub").textContent = "ไม่สามารถเชื่อมต่อ — กำลังลองใหม่..."; showToast("ไม่สามารถเชื่อมต่อระบบ AI ได้", "error");')
    js_content = js_content.replace('console.error("Latest decision error", e);', 'console.error("Latest decision error", e);')
    js_content = js_content.replace('console.error("loadCash error", e);', 'showToast("ดึงข้อมูลเงินสดผิดพลาด", "error"); console.error("loadCash error", e);')
    js_content = js_content.replace('console.error("Portfolio error", e);', 'showToast("ดึงข้อมูลพอร์ตโฟลิโอผิดพลาด", "error"); console.error("Portfolio error", e);')
    js_content = js_content.replace('console.error("Transactions error", e);', 'showToast("ดึงข้อมูลประวัติการทำรายการผิดพลาด", "error"); console.error("Transactions error", e);')
    js_content = js_content.replace('msgEl.textContent = "เกิดข้อผิดพลาด: " + json.error;', 'msgEl.textContent = "เกิดข้อผิดพลาด: " + json.error; showToast(json.error, "error");')
    js_content = js_content.replace('msgEl.textContent = "เกิดข้อผิดพลาด";', 'msgEl.textContent = "เกิดข้อผิดพลาด"; showToast("ไม่สามารถบันทึกรายการได้", "error");')
    js_content = js_content.replace('console.error("Delete error", e);', 'showToast("ลบรายการผิดพลาด", "error"); console.error("Delete error", e);')
    js_content = js_content.replace('console.error("Prediction accuracy error", e);', 'showToast("ดึงข้อมูลความแม่นยำผิดพลาด", "error"); console.error("Prediction accuracy error", e);')

    # Add success toast to submitTransaction
    js_content = js_content.replace('msgEl.textContent = "บันทึกสำเร็จ!";', 'msgEl.textContent = "บันทึกสำเร็จ!"; showToast("บันทึกรายการสำเร็จ", "success");')
    # Add success toast to deleteTransaction
    js_content = js_content.replace('if (json.ok) { loadTransactions(); loadPortfolio(); }', 'if (json.ok) { loadTransactions(); loadPortfolio(); showToast("ลบรายการสำเร็จ", "success"); }')

    with open('app.js', 'w', encoding='utf-8') as f:
        f.write(js_content)

# Update index.html
new_html = re.sub(r'<style>.*?</style>', '<link rel="stylesheet" href="styles.css">', content, flags=re.DOTALL)
new_html = re.sub(r'<script>\n// ── Config.*?</script>', '<script src="app.js"></script>', new_html, flags=re.DOTALL)

# Add toast container before closing body
new_html = new_html.replace('</body>', '<div id="toastContainer"></div>\n</body>')

with open('index.html', 'w', encoding='utf-8') as f:
    f.write(new_html)

print("Frontend split successfully!")
