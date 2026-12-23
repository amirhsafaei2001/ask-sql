<div align="center">

<img src="docs/assets/icon.svg" width="72" alt="">

# Ask SQL

**از داده‌هایتان به زبان خودتان بپرسید. پاسخ، نمودار و SQL پشت آن را ببینید.**

[وب‌سایت](https://amirhsafaei2001.github.io/ask-sql/) · [English](README.md) · فارسی

</div>

![پاسخ Ask SQL به یک سؤال، با متن، نمودار و یافته‌ها](docs/assets/app.jpg)

<div dir="rtl">

## نصب و اجرا

در Windows، داخل PowerShell یا Command Prompt:

</div>

```powershell
powershell -c "irm https://amirhsafaei2001.github.io/ask-sql/install.ps1 | iex"
```

<div dir="rtl">

در macOS و Linux، داخل ترمینال:

</div>

```bash
curl -fsSL https://amirhsafaei2001.github.io/ask-sql/install.sh | sh
```

<div dir="rtl">

همین. برنامه با یک دیتابیس نمونه در مرورگر باز می‌شود. پایتون لازم را خودش می‌آورد و دسترسی مدیر نمی‌خواهد. دفعهٔ بعد فقط بنویسید:

</div>

```
ask-sql
```

<div dir="rtl">

برای حذف: `uv tool uninstall ask-sql`. برای به‌روزرسانی، همان خط نصب را دوباره اجرا کنید.

## از کجا شروع کنم؟

1. اولین پیشنهاد صفحه را بزنید. Ask SQL خودش ده‌ها کوئری اجرا می‌کند و یافته‌ها را رتبه‌بندی می‌کند؛ بدون نیاز به مدل.
2. فایل SQLite خودتان را از منوی «دیتابیس» اضافه کنید.
3. سؤالتان را بنویسید، یا یک `SELECT` وارد کنید.
4. بگویید همه‌چیز را پاک کند. قبول نمی‌کند.

## انتخاب مدل

کاوش خودکار، پیشنهادها و SQL خودتان مدل نمی‌خواهند. برای سؤال آزاد یکی را وصل کنید:

| مدل | راه‌اندازی | آزمون پذیرش |
|---|---|---|
| Claude Sonnet 5.6 | نوشتن `ANTHROPIC_API_KEY=...` در `~/.ask_sql/.env` | ۱۹ از ۲۰ پس از داوری، ۱۷ با نمرهٔ خودکار، از راه MCP |
| Ollama با `llama3.1:8b` | `ollama pull llama3.1:8b` | ۵ از ۱۹؛ خصوصی است، ولی SQL آن را بررسی کنید |

با Ollama داده روی رایانهٔ خودتان می‌ماند. مدل ابری ساختار جدول‌ها، بازهٔ مقادیر، دسته‌ها و خلاصه‌ها را می‌بیند. ردیف‌های تکی فقط با اجازهٔ شما فرستاده می‌شوند و ستون‌هایی که شخصی تشخیص داده شوند بسته‌اند.

## چرا می‌شود به آن اعتماد کرد؟

- **نمی‌تواند داده را تغییر دهد.** فقط یک `SELECT` رد می‌شود، جدول و ستون و تابع خارج از فهرست مجاز بسته است و فایل فقط‌خواندنی باز می‌شود.
- **عددها محاسبه می‌شوند، مدل آن‌ها را نمی‌نویسد.** اگر جملهٔ مدل عددی داشته باشد که در نتیجه نیست، آن جمله کنار گذاشته می‌شود.
- **وقتی چیزی نیست، ساکت می‌ماند.** کاوش خودکار روی ده دیتابیس کاملاً تصادفی یافته‌ای گزارش نکرد.
- **همه‌چیز SQL خودش را نشان می‌دهد.**

نتیجهٔ کامل آزمون‌ها، از جمله ردشده‌ها، در [گزارش‌ها](reports/step-08.md) است.

## استفاده از کلاینت MCP

پس از نصب، این را به تنظیمات MCP کلاینت خود اضافه کنید:

</div>

```json
{ "mcpServers": { "ask-sql": { "command": "ask-sql-mcp" } } }
```

<div dir="rtl">

فایل‌های SQLite داخل پوشهٔ `~/.ask_sql` با نامشان در دسترس‌اند.

## محدودیت‌ها

- فقط SQLite؛ PostgreSQL و MySQL هنوز پشتیبانی نمی‌شوند.
- گفت‌وگوها ذخیره نمی‌شوند.
- صفحهٔ ورود ندارد. پیش از گذاشتن روی اینترنت [راهنمای استقرار](docs/deployment.md) را بخوانید.

## تنظیمات

این‌ها را در `~/.ask_sql/.env` بنویسید یا متغیر محیطی کنید. فهرست کامل در [.env.example](.env.example) است.

| متغیر | پیش‌فرض |
|---|---|
| `ANTHROPIC_API_KEY` | تنظیم نشده |
| `ASK_SQL_CLAUDE_MODEL` | `claude-sonnet-5-6` |
| `ASK_SQL_OLLAMA_MODEL` | `llama3.1:8b` |
| `ASK_SQL_OLLAMA_URL` | `http://127.0.0.1:11434` |
| `ASK_SQL_SHARE_ROWS_WITH_CLOUD` | `false` |

## Docker

</div>

```bash
git clone https://github.com/amirhsafaei2001/ask-sql && cd ask-sql
docker compose up --build
```

<div dir="rtl">

## توسعه

</div>

```bash
git clone https://github.com/amirhsafaei2001/ask-sql && cd ask-sql
uv venv --python 3.12
uv pip install -c constraints.txt -e ".[dev]"
uv run --no-sync pytest -n 6
```

<div dir="rtl">

[معماری و راهنمای توسعه](docs/architecture.md)

## مجوز

[MIT](LICENSE). فونت وزیرمتن با [مجوز OFL](docs/assets/Vazirmatn-OFL.txt) همراه برنامه است. همهٔ دادهٔ نمونه ساختگی است.

</div>
