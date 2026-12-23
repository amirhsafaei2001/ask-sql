# Ask SQL

دستیار فارسی تحلیل داده برای دیتابیس‌های SQL. سؤال را به زبان خودتان می‌پرسید و پاسخ، نمودار، یافته‌های آماری و SQL اجراشده را می‌بینید. دیتابیس همیشه فقط خوانده می‌شود.

![صفحهٔ آغاز](reports/images/step-07-opening.jpg)

## امکانات

- شناخت خودکار جدول‌ها، روابط و معنای ستون‌ها، حتی بدون کلید خارجی تعریف‌شده
- پرسش به زبان طبیعی با Claude یا مدل محلی Ollama، یا نوشتن مستقیم SQL
- کاوش خودکار: برنامه خودش مهم‌ترین نکته‌های داده را پیدا و رتبه‌بندی می‌کند، حتی بدون مدل
- یافته‌های آماری که با کد محاسبه می‌شوند، نه با مدل: روند، فصل، ناهنجاری، همبستگی
- نمودارهای سازگار با نوع داده و خوانا برای کوررنگ‌ها
- سرور MCP برای Claude و سایر کلاینت‌ها

## محدودیت‌های نسخهٔ فعلی

- فقط **SQLite** پشتیبانی می‌شود.
- سؤال‌های معمولی چت با یک کوئری پاسخ داده می‌شوند. سؤال دربارهٔ عوامل، ناهنجاری‌ها، ارتباط‌ها و نکته‌های مهم، کاوش خودکار با ده‌ها کوئری را شروع می‌کند.
- صفحهٔ ورود ندارد؛ پیش از استقرار عمومی [راهنمای استقرار](docs/deployment.md) را بخوانید.

## نصب

پیش‌نیاز: Python 3.12 یا جدیدتر.

Windows (PowerShell):

```powershell
py -3.12 -m venv "$HOME\.venvs\ask-sql"
& "$HOME\.venvs\ask-sql\Scripts\python.exe" -m pip install -c constraints.txt .
& "$HOME\.venvs\ask-sql\Scripts\python.exe" -m sample_data.generate
& "$HOME\.venvs\ask-sql\Scripts\python.exe" -m ask_sql.ui
```

Linux و macOS:

```bash
python3.12 -m venv ~/.venvs/ask-sql
source ~/.venvs/ask-sql/bin/activate
python -m pip install -c constraints.txt .
python -m sample_data.generate
ask-sql
```

سپس `http://localhost:8501` را باز کنید. دیتابیس نمونه کاملاً ساختگی است. فایل SQLite خودتان را از منوی «دیتابیس» اضافه کنید.

اگر برنامهٔ دیگری هم‌زمان در آن دیتابیس می‌نویسد (حالت WAL)، پیش از آپلود آن را ببندید؛ تغییرهایی که هنوز در فایل `-wal` هستند همراه فایل اصلی آپلود نمی‌شوند.

## انتخاب مدل

| مدل | راه‌اندازی | نتیجهٔ آزمون پذیرش |
|---|---|---|
| Claude Sonnet 5.6 | `ANTHROPIC_API_KEY` در `.env` یا محیط | 19 از 20 پس از داوری (نمرهٔ خودکار 17)، از راه MCP |
| `llama3.1:8b` | `ollama pull llama3.1:8b` | 5 از 19؛ برای تحلیل قابل‌اعتماد نیست |

مدل محلی دیگر را با `ASK_SQL_OLLAMA_MODEL` انتخاب کنید و پیش از اعتماد با `python -m acceptance.run ollama` بسنجید. بدون مدل هم سؤال‌های پیشنهادی و SQL دستی کار می‌کنند.

## تنظیمات

فایل [.env.example](.env.example) را با نام `.env` کپی کنید. در Production فایل `.env` خوانده نمی‌شود و باید متغیر محیطی بگذارید.

| متغیر | پیش‌فرض | کاربرد |
|---|---|---|
| `ASK_SQL_ENVIRONMENT` | `development` | `production` برای استقرار |
| `ASK_SQL_DATA_DIR` | `~/.ask_sql` | محل دیتابیس‌ها و فایل کاربران؛ در Production الزامی |
| `ANTHROPIC_API_KEY` | — | فعال‌کردن Claude در چت |
| `ASK_SQL_CLAUDE_MODEL` | `claude-sonnet-5-6` | |
| `ASK_SQL_OLLAMA_URL` | `http://127.0.0.1:11434` | |
| `ASK_SQL_OLLAMA_MODEL` | `llama3.1:8b` | |
| `ASK_SQL_SHARE_ROWS_WITH_CLOUD` | `false` | فرستادن ردیف‌های تکی به مدل ابری |
| `ASK_SQL_MAX_UPLOAD_MB` | `200` | حجم هر فایل |
| `ASK_SQL_QUESTIONS_PER_MINUTE` | `20` | برای هر نشست |
| `ASK_SQL_SESSION_HOURS` | `12` | عمر نشست بی‌استفاده |

## اتصال Claude از راه MCP

این تنظیم را در فایل `.mcp.json` پوشهٔ پروژه بگذارید و مسیر Python محیط مجازی خودتان را بنویسید. این فایل در Git ثبت نمی‌شود.

```json
{
  "mcpServers": {
    "ask-sql": {
      "command": "C:/Users/<you>/.venvs/ask-sql/Scripts/python.exe",
      "args": ["-m", "ask_sql.mcp_server.server"]
    }
  }
}
```

سپس یک نشست تازه باز کنید. همهٔ فایل‌های SQLite که مستقیم داخل `ASK_SQL_DATA_DIR` باشند با نامشان در دسترس‌اند. ستون‌هایی که حساس تشخیص داده شوند همیشه بسته‌اند.

## حریم خصوصی

- مدل محلی: داده فقط به نشانی `ASK_SQL_OLLAMA_URL` فرستاده می‌شود که به‌طور پیش‌فرض همین رایانه است.
- مدل ابری: ساختار جدول‌ها، بازهٔ عددها و تاریخ‌ها، مقدار ستون‌های دسته‌ای و نتایج تجمیعی را می‌بیند. ردیف‌های تکی فقط با اجازهٔ شما فرستاده می‌شوند.
- ستون‌های شخصی با نام و الگوی داده تشخیص داده می‌شوند و این تشخیص قطعی نیست. پیش از اتصال دادهٔ واقعی به مدل ابری، ستون‌ها را بررسی کنید.

## توسعه

```powershell
& "$HOME\.venvs\ask-sql\Scripts\python.exe" -m pip install -c constraints.txt -e ".[dev]"
& "$HOME\.venvs\ask-sql\Scripts\python.exe" -m pytest -n 6
& "$HOME\.venvs\ask-sql\Scripts\python.exe" -m ruff check .
```

- [معماری و راهنمای توسعه](docs/architecture.md)
- [استقرار آنلاین و Docker](docs/deployment.md)
- [نتیجهٔ آزمون پذیرش](reports/step-08.md)

فونت Vazirmatn با [مجوز OFL](src/ask_sql/ui/static/Vazirmatn-OFL.txt) همراه برنامه است.
