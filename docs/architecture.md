# معماری

## نمای کلی

```
Streamlit ──► ChatEngine ──┐
MCP Server ────────────────┼─► Workspace ─► SQLiteGate ─► SQLite (فقط‌خواندنی)
API آینده ─────────────────┘       ├─ analysis: یافته‌های آماری
                                   └─ charts: مشخصات، بررسی و رندر
```

| بسته | مسئولیت |
|---|---|
| `config` | تنظیمات و جداسازی توسعه از Production |
| `db` | شناخت Schema، روابط، معنای ستون‌ها و پیوندهای مشکوک |
| `security` | پارسر، Authorizer، محدودیت‌ها، پوشاندن اسرار |
| `analysis` | تبدیل نتیجه به DataFrame، یافته‌ها، تحلیل‌های آماده، سؤال‌های آغاز |
| `charts` | Chart Spec، پیشنهاد قاعده‌محور، رندر Plotly |
| `providers` | رابط مدل، Ollama و Claude |
| `chat` | گفت‌وگو، پرامپت‌ها، بررسی پاسخ مدل |
| `services` | Workspace، کاوش خودکار (`explorer.py`)، فهرست دیتابیس‌ها، نشست کاربران |
| `mcp_server` | ابزارهای MCP |
| `ui` | صفحهٔ Streamlit و هویت بصری |

## اصول

- هر SQL، از کاربر، مدل یا MCP، فقط از `SQLiteGate` به دیتابیس می‌رسد.
- امنیت در کد اعمال می‌شود، نه در پرامپت. دادهٔ دیتابیس و نام ستون‌ها نامعتمدند.
- عددها با کد محاسبه می‌شوند. توضیح مدل اگر عددی خارج از نتیجه داشته باشد کنار گذاشته می‌شود.
- نمودار مدل با ستون‌ها و نوع دادهٔ واقعی سنجیده می‌شود؛ در صورت رد، به کاربر گفته و نمودار قاعده‌محور استفاده می‌شود.
- رابط‌ها نازک‌اند و هستهٔ برنامه از Streamlit و MCP خبر ندارد.

## استفاده از هسته در API یا اسکریپت

```python
from pathlib import Path
from ask_sql.services import Workspace

workspace = Workspace(Path("shop.db"), allow_sensitive=False)
outcome = workspace.query("SELECT city, count(*) AS n FROM customers GROUP BY city")
print(outcome.result.rows, outcome.analysis.insights, outcome.charts)
```

## افزودن مدل تازه

کلاسی با `name`، `model`، `is_cloud` و متد `complete` بسازید (`providers/base.py`) و آن را در `providers/factory.py` ثبت کنید. خطاها را به `ProviderError` تبدیل کنید و پیش از استفاده آزمون پذیرش را اجرا کنید.

## افزودن PostgreSQL یا MySQL

دو قطعهٔ تازه لازم است؛ تحلیل، نمودار، چت و رابط تغییر نمی‌کنند:

1. **Inspector** مطابق `db/inspection.py` برای خواندن ساختار و پروفایل ستون‌ها.
2. **Gate** با همان متدهای `check` و `run`. Authorizer مخصوص SQLite است؛ اینجا کاربر دیتابیس فقط با حق `SELECT` روی جدول‌های مجاز، تراکنش `READ ONLY`، `statement_timeout` و فهرست مجاز توابع لازم است. پارسر به‌تنهایی کافی نیست.

`Workspace`، کاوش خودکار، چند پیشنهاد آماده و کنترل پیوندها فعلاً گویش SQLite را فرض می‌کنند و باید گویش را از Schema بگیرند.

## تصمیم‌های ثبت‌شده

- هستهٔ مستقل با رابط‌های نازک انتخاب شد. منطق داخل Streamlit برای API و MCP بازنویسی می‌خواست و سرویس‌های جدا برای MVP پیچیده بود.
- MVP صفحهٔ ورود ندارد؛ نشست‌ها جدا هستند و ورود با reverse proxy انجام می‌شود.
- مدل ابری به‌طور پیش‌فرض ردیف‌های تکی و ستون‌های حساس را نمی‌بیند.
- رابط کاربری فارسی است.
