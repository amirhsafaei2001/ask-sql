# Ask SQL

دستیار هوشمند و عمومی تحلیل داده برای دیتابیس‌های SQL. در حال توسعه؛ فعلاً دیتابیس نمونه، شناخت Schema، دروازهٔ امنیت، موتور Insight، نمودارها، سرور MCP و رابط چت آماده است؛ مستندات استقرار در راه است.

## راه‌اندازی (Windows PowerShell)

```powershell
py -3.12 -m venv "$HOME\.venvs\ask-sql"
& "$HOME\.venvs\ask-sql\Scripts\Activate.ps1"
python -m pip install -e ".[dev]"
python -m sample_data.generate
python -m pytest
```

برای بازکردن رابط، دستور زیر را اجرا کنید و به `http://localhost:8501` بروید:

```powershell
python -m ask_sql.ui
```

دیتابیس در `~/.ask_sql/clinics.db` ساخته می‌شود؛ مسیر با `ASK_SQL_DATA_DIR` قابل تغییر است. همهٔ داده‌ها ساختگی‌اند.

## اتصال Claude از طریق MCP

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

سپس یک Session تازه باز کنید. همهٔ فایل‌های SQLite داخل `ASK_SQL_DATA_DIR` با نامشان در دسترس‌اند. ستون‌های حساس همیشه بسته‌اند و ردیف‌های تکی فقط با `ASK_SQL_SHARE_ROWS_WITH_CLOUD=true` نمایش داده می‌شوند.

معماری و نقشه راه: [docs/architecture.md](docs/architecture.md)
