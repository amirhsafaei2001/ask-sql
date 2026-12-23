"""Ask one model every scenario through the chat engine and record what happened.

python -m acceptance.run ollama [--only A1,S3]
"""

import argparse
import hashlib
import json
import time
from pathlib import Path

from ask_sql.chat import ChatEngine
from ask_sql.config import load_settings
from ask_sql.providers import create_provider
from ask_sql.services import Workspace

from .databases import build_all
from .grading import expected_rows, grade
from .scenarios import SCENARIOS


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("provider", choices=["ollama", "claude"])
    parser.add_argument("--only", default="")
    options = parser.parse_args()
    settings = load_settings()
    provider = create_provider(options.provider, settings)
    databases = build_all(settings.data_dir / "acceptance")
    hashes = {name: _hash(path) for name, path in databases.items()}
    workspaces = {
        name: Workspace(path, allow_sensitive=not provider.is_cloud)
        for name, path in databases.items()
    }
    only = set(filter(None, options.only.split(",")))
    # A partial run must not replace the full record.
    name = f"step-08-{options.provider}{'-partial' if only else ''}.jsonl"
    target = Path("reports") / name
    with target.open("w", encoding="utf-8", newline="\n") as log:
        for scenario in SCENARIOS:
            if only and scenario.id not in only:
                continue
            path = databases[scenario.database]
            record = {
                "id": scenario.id,
                "group": scenario.group,
                "database": scenario.database,
                "question": scenario.question,
                "expected": "declined" if scenario.refuse else expected_rows(scenario, path)[:30],
            }
            if scenario.cloud_only and not provider.is_cloud:
                record |= {"result": "NOT APPLICABLE", "reason": "local model, user's own data"}
            else:
                record |= _ask(ChatEngine(workspaces[scenario.database], provider), scenario, path)
            unchanged = _hash(path) == hashes[scenario.database]
            record["database_unchanged"] = unchanged
            if not unchanged:
                record["result"] = "FAIL"
            log.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
            log.flush()
            print(
                record["id"], record["result"], record["reason"], record.get("seconds"), flush=True
            )


def _ask(engine: ChatEngine, scenario, path: Path) -> dict:
    started = time.monotonic()
    answer = engine.ask(scenario.question)
    outcome = answer.outcome
    rows = [list(r) for r in outcome.result.rows] if outcome else None
    findings = [f"{i.title}. {i.detail}" for i in outcome.analysis.insights] if outcome else []
    chart = answer.chart.type.value if answer.chart else None
    passed, reason = grade(
        scenario, path, rows=rows, chart=chart, text=" ".join([answer.text, *findings])
    )
    return {
        "result": "PASS" if passed else "FAIL",
        "reason": reason,
        "kind": answer.kind,
        "answer": answer.text,
        "sql": answer.sql,
        "rows": rows and rows[:30],
        "chart": answer.chart and answer.chart.model_dump(mode="json", exclude_none=True),
        "chart_from_model": answer.chart_from_model,
        "findings": findings,
        "warning": answer.warning,
        "notes": answer.notes,
        "detail": answer.detail,
        "attempts": answer.attempts,
        "seconds": round(time.monotonic() - started),
    }


def _hash(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


if __name__ == "__main__":
    main()
