<div align="center">

<img src="docs/assets/icon.svg" width="72" alt="">

# Ask SQL

**Ask your data in plain language. See the answer, the chart and the SQL behind it.**

[Website](https://amirhsafaei2001.github.io/ask-sql/) · English · [فارسی](README.fa.md)

</div>

![Ask SQL answering a question with text, a chart and findings](docs/assets/app.jpg)

## Install and start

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

1. Click the first suggestion. Ask SQL runs dozens of queries by itself and ranks what it finds. No model needed.
2. Add your own SQLite file from the database menu, the first button in the header.
3. Type a question, or paste a `SELECT`.
4. Ask it to delete everything. It will refuse.

The interface is in Persian. Questions can be asked in other languages too.

## Choose a model

The automatic search, the suggestions and your own SQL work without a model. For free questions, connect one:

| Model | Setup | Acceptance test |
|---|---|---|
| Claude Sonnet 5.6 | Put `ANTHROPIC_API_KEY=...` in `~/.ask_sql/.env` | 19 of 20 after review, 17 by automatic grading, over MCP |
| Ollama, `llama3.1:8b` | `ollama pull llama3.1:8b` | 5 of 19: private, but check its SQL |

With Ollama your data stays on your computer. A cloud model sees table structure, value ranges, category values and summaries. Single rows are sent only if you allow it, and columns recognised as personal are closed.

## Why you can trust it

- **It cannot change your data.** Only one `SELECT` gets through, a default-deny list guards tables, columns and functions, and the file is opened read-only.
- **The numbers are computed, not written by a model.** If a model's sentence contains a number that is not in the result, the sentence is dropped.
- **It stays quiet when there is nothing to say.** On ten databases of pure noise the automatic search reported no findings.
- **Everything shows its SQL.**

The full test record, including what failed, is in [reports](reports/step-08.md) (in Persian).

## Use it from an MCP client

After installing, add this to your client's MCP configuration:

```json
{ "mcpServers": { "ask-sql": { "command": "ask-sql-mcp" } } }
```

SQLite files placed in `~/.ask_sql` become available by name.

## Limits

- SQLite only. PostgreSQL and MySQL are not supported yet.
- Conversations are not saved.
- There is no login page. Read [the deployment guide](docs/deployment.md) before putting it on the internet.

## Settings

Put these in `~/.ask_sql/.env`, or set them as environment variables. [.env.example](.env.example) lists them all.

| Variable | Default |
|---|---|
| `ANTHROPIC_API_KEY` | not set |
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
