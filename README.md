<div align="center">

<img src="docs/assets/icon.svg" width="72" alt="">

# Ask SQL: chat with your SQLite or PostgreSQL database in plain language

**Ask a question in English or Persian. Get the answer, a chart and the SQL behind it.**

[Website](https://amirhsafaei2001.github.io/ask-sql/?lang=en) · English · [فارسی](README.fa.md)

</div>

Ask SQL is a free, open-source data analyst for SQLite and PostgreSQL. You type a question; it writes one SQL query, runs it read-only on your data, and shows the answer, a chart and the query. It runs on Windows, macOS and Linux with a local [Ollama](https://ollama.com) model or with Claude, and it is also an [MCP server](https://modelcontextprotocol.io) for both.

![Ask SQL answering "What stands out in this data?": a 77% drop in appointments at one clinic, with a line chart marking the month](docs/assets/app-en.jpg)

- **Text to SQL you can check.** Every answer shows the query that ran.
- **Automatic exploration.** On the sample database it ran 96 queries by itself and ranked 7 findings, without a language model.
- **Read-only by design.** Ask it to delete everything and it refuses.
- **English and Persian.** Interface, findings, numbers and charts, including right-to-left layout and Jalali dates.

## Install Ask SQL with one line

Windows, in PowerShell or Command Prompt:

```powershell
powershell -c "irm https://amirhsafaei2001.github.io/ask-sql/install.ps1 | iex"
```

macOS and Linux, in a terminal:

```bash
curl -fsSL https://amirhsafaei2001.github.io/ask-sql/install.sh | sh
```

That is all. The app opens in your browser with a sample database ready to explore. It brings its own Python and needs no administrator rights. Next time, just type:

```
ask-sql
```

To remove it: `uv tool uninstall ask-sql`. To update it, run the install line again.

## What to try first

1. Click "What stands out in this data?". Ask SQL runs dozens of queries by itself and ranks what it finds. No model needed.
2. Add your own SQLite file from the database menu, the first button in the header.
3. Type a question, or paste a `SELECT`.
4. Ask it to delete everything. It will refuse.

The interface opens in Persian in Iran and Afghanistan or when your browser is set to Persian, and in English everywhere else. The button in the header switches it.

## Connect a PostgreSQL database

1. Create a user that can only read. Ask SQL refuses administrator accounts.

```sql
CREATE ROLE ask_sql LOGIN PASSWORD 'choose-a-password' CONNECTION LIMIT 10;
GRANT USAGE ON SCHEMA public TO ask_sql;
GRANT SELECT ON ALL TABLES IN SCHEMA public TO ask_sql;
```

2. Put the address in `~/.ask_sql/.env` and start `ask-sql` again. Write special characters in the password in URL form, such as `%40` for `@`.

```
ASK_SQL_POSTGRES_URL=postgresql://ask_sql:choose-a-password@127.0.0.1:5432/shop
```

3. Choose PostgreSQL from the Database menu.

One schema is read, `public` unless you add `?schema=NAME`. Everyone who can open the page can ask this database questions, so read [the deployment guide](docs/deployment.md) before sharing it.

## Chat with a database using a local LLM, or Claude

The automatic exploration, the suggestions and your own SQL work without a model. For free questions, connect one:

| Model | Setup | Acceptance test |
|---|---|---|
| Claude Sonnet 5.6 | Put `ANTHROPIC_API_KEY=...` in `~/.ask_sql/.env` | 19 of 20 after review, 17 by automatic grading, over MCP |
| Ollama, `llama3.1:8b` | `ollama pull llama3.1:8b` | 5 of 19: private, but check its SQL |

The 20 test questions were asked in Persian. With Ollama your data stays on your computer. A cloud model sees table structure, value ranges, category values and summaries. Single rows are sent only if you allow it, and columns recognised as personal are closed.

## Is it safe to let an AI query your database?

- **It cannot change your data.** The model only proposes text. Only one `SELECT` gets through, a default-deny list guards tables, columns and functions, and the database is opened read-only. On PostgreSQL the query is also written anew from its checked parts, without the columns that are closed.
- **The numbers are computed, not written by a model.** If a model's sentence contains a number that is not in the result, the sentence is dropped.
- **It stays quiet when there is nothing to say.** On ten databases of pure noise the automatic exploration reported no findings.
- **Everything shows its SQL.**

The full test record, including what failed, is in [reports](reports/step-08.md) (in Persian).

## Use it as an MCP server for SQLite and PostgreSQL

Any MCP client can list your databases, read the schema, run read-only queries and draw charts. After installing, add this to your client's MCP configuration:

```json
{ "mcpServers": { "ask-sql": { "command": "ask-sql-mcp" } } }
```

SQLite files placed in `~/.ask_sql` become available by name, and PostgreSQL as `postgres`.

## Limits

- SQLite and PostgreSQL. MySQL is not supported yet.
- The model scores above were measured on SQLite, not on PostgreSQL.
- Conversations are not saved.
- There is no login page. Read [the deployment guide](docs/deployment.md) before putting it on the internet.

## Questions people ask

**How do I query a SQLite database without writing SQL?**
Install Ask SQL, add your `.db` or `.sqlite` file from the Database menu and type your question. You get the result with a chart and the SQL.

**Does it work with PostgreSQL, MySQL or CSV files?**
PostgreSQL yes, SQLite files too. MySQL and CSV not yet.

**Does my data leave my computer?**
With Ollama, no. With Claude, the model sees structure and summaries; you decide whether it may see single rows.

**Is it free?**
Yes, under the MIT licence. If you choose Claude, Anthropic bills your own API key.

## Settings

Put these in `~/.ask_sql/.env`, or set them as environment variables. [.env.example](.env.example) lists them all.

| Variable | Default |
|---|---|
| `ANTHROPIC_API_KEY` | not set |
| `ASK_SQL_POSTGRES_URL` | not set |
| `ASK_SQL_LANGUAGE` | `auto` (or `en`, `fa`) |
| `ASK_SQL_CLAUDE_MODEL` | `claude-sonnet-5-6` |
| `ASK_SQL_OLLAMA_MODEL` | `llama3.1:8b` |
| `ASK_SQL_OLLAMA_URL` | `http://127.0.0.1:11434` |
| `ASK_SQL_SHARE_ROWS_WITH_CLOUD` | `false` |

## Docker

```bash
git clone https://github.com/amirhsafaei2001/ask-sql && cd ask-sql
docker compose up --build
```

## Develop

```bash
git clone https://github.com/amirhsafaei2001/ask-sql && cd ask-sql
uv venv --python 3.12
uv pip install -c constraints.txt -e ".[dev]"
uv run --no-sync pytest -n 6
```

[How it is built](docs/architecture.md) (in Persian).

## Licence

[MIT](LICENSE). The Vazirmatn typeface is included under the [OFL](docs/assets/Vazirmatn-OFL.txt). All sample data is synthetic.
