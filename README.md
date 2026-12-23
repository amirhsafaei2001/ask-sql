# Ask SQL

دستیار هوشمند و عمومی تحلیل داده برای دیتابیس‌های SQL. در حال توسعه؛ فعلاً دیتابیس نمونه، شناخت Schema، دروازهٔ امنیت، موتور Insight و نمودارها آماده است.

## راه‌اندازی (Windows PowerShell)

```powershell
py -3.12 -m venv "$HOME\.venvs\ask-sql"
& "$HOME\.venvs\ask-sql\Scripts\Activate.ps1"
python -m pip install -e ".[dev]"
python -m sample_data.generate
python -m pytest
```

دیتابیس در `~/.ask_sql/clinics.db` ساخته می‌شود؛ مسیر با `ASK_SQL_DATA_DIR` قابل تغییر است. همهٔ داده‌ها ساختگی‌اند.

معماری و نقشه راه: [docs/architecture.md](docs/architecture.md)
