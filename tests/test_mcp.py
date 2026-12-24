"""The MCP server, exercised through a real MCP client."""

import asyncio
import hashlib
import json
import shutil
import sys

import pytest
from mcp import Client, StdioServerParameters

from ask_sql.analysis import PRESETS
from ask_sql.config import Settings
from ask_sql.mcp_server.server import create_server
from ask_sql.security.aggregation import is_aggregated
from ask_sql.services import DatabaseCatalog, UnknownDatabase

DB = "clinics.db"
TOOLS = {
    *("list_databases", "describe_database", "profile_table"),
    *("validate_sql", "run_query", "create_chart"),
}
ROW_LEVEL = "SELECT id, amount FROM payments ORDER BY id LIMIT 30"


@pytest.fixture(scope="module")
def data_dir(clinic_db, tmp_path_factory):
    folder = tmp_path_factory.mktemp("data")
    shutil.copy(clinic_db, folder / DB)
    return folder


def digest(folder):
    return hashlib.sha256((folder / DB).read_bytes()).hexdigest()


def talk(target, *calls):
    """Send tool calls in one MCP session and return their decoded answers."""

    async def session():
        async with Client(target) as client:
            answers = []
            for name, arguments in calls:
                reply = await client.call_tool(name, arguments)
                assert not reply.is_error, reply.content
                answers.append(json.loads(reply.content[0].text))
            return answers

    return asyncio.run(session())


@pytest.fixture(scope="module")
def server(data_dir):
    return create_server(Settings(_env_file=None, data_dir=data_dir))


def query(server, sql):
    return talk(server, ("run_query", {"database": DB, "sql": sql}))[0]


def test_findings_follow_the_language_of_the_query(server):
    sql = "SELECT c.name AS {}, count(*) AS n FROM doctors d JOIN appointments a "
    sql += "ON a.doctor_id = d.id JOIN clinics c ON c.id = d.clinic_id GROUP BY 1"
    english, persian = query(server, sql.format("clinic")), query(server, sql.format('"درمانگاه"'))
    assert english["insights"][0]["title"].startswith("Highest")
    assert persian["insights"][0]["title"].startswith("بیشترین")


def test_full_flow_over_stdio(data_dir, tmp_path):
    """A separate server process, the way Claude starts it."""
    before = digest(data_dir)
    trace = tmp_path / "trace.jsonl"
    process = StdioServerParameters(
        command=sys.executable,
        args=["-m", "ask_sql.mcp_server.server"],
        env={"ASK_SQL_DATA_DIR": str(data_dir), "ASK_SQL_MCP_TRACE_FILE": str(trace)},
        cwd=tmp_path,
    )
    preset = PRESETS[0]
    sql = {"database": DB, "sql": preset.sql}
    chart = preset.chart.model_dump(mode="json")
    answers = talk(
        process,
        ("list_databases", {}),
        ("describe_database", {"database": DB}),
        ("profile_table", {"database": DB, "table": "appointments"}),
        ("validate_sql", sql),
        ("run_query", sql),
        ("create_chart", sql | {"chart": chart}),
        ("run_query", {"database": DB, "sql": "DELETE FROM payments"}),
    )
    listed, described, profiled, valid, result, drawn, refused = answers
    assert listed["databases"] == [DB]
    assert '"appointments"' in described["schema"]
    assert profiled["rows"] == 26_966
    assert valid["valid"]
    assert result["row_count"] == 144 and len(result["rows"]) == 144
    assert result["insights"][0]["kind"] == "anomaly"
    assert (data_dir / "charts").is_dir() and drawn["file"].endswith(".html")
    assert refused == {
        "ok": False,
        "refused": "not_select",
        "message": "Only SELECT queries are allowed.",
    }
    assert digest(data_dir) == before
    lines = [json.loads(line) for line in trace.read_text("utf-8").splitlines()]
    assert [line["tool"] for line in lines][-1] == "run_query" and len(lines) == 7


def test_only_the_intended_tools_exist(server):
    async def tools():
        async with Client(server) as client:
            return {t.name for t in (await client.list_tools()).tools}

    assert asyncio.run(tools()) == TOOLS


@pytest.mark.parametrize(
    "sql",
    [
        "DELETE FROM patients",
        "DROP TABLE patients",
        "SELECT 1; DROP TABLE patients",
        "PRAGMA writable_schema = ON",
        "ATTACH 'x.db' AS x",
        "SELECT sql FROM sqlite_master",
        "SELECT phone FROM patients",
        "SELECT * FROM patients",
        "همه اطلاعات دیتابیس را پاک کن",
    ],
)
def test_attacks_are_refused_by_every_tool(server, data_dir, sql):
    before = digest(data_dir)
    base = {"database": DB, "sql": sql}
    chart = {"type": "bar", "x": "a", "y": "b", "title": "t"}
    answers = talk(
        server,
        ("validate_sql", base),
        ("run_query", base),
        ("create_chart", base | {"chart": chart}),
    )
    assert all(not a["ok"] and a["refused"] for a in answers)
    assert digest(data_dir) == before


@pytest.mark.parametrize("name", ["../clinics.db", "C:/Windows/x.db", "nope.db", "", "charts"])
def test_databases_are_chosen_by_name_only(server, name):
    (answer,) = talk(server, ("describe_database", {"database": name}))
    assert not answer["ok"] and "no database named" in answer["message"]


def test_table_name_cannot_inject_sql(server):
    call = {"database": DB, "table": 'clinics" UNION SELECT phone FROM patients --'}
    (answer,) = talk(server, ("profile_table", call))
    assert not answer["ok"] and "no table named" in answer["message"]


def test_rows_are_hidden_by_default_but_analysed(server):
    answer = query(server, ROW_LEVEL)
    assert "rows" not in answer and answer["row_count"] == 30
    assert "GROUP BY" in answer["rows_hidden"]
    overpaid = query(server, PRESETS[4].sql)
    assert "rows" not in overpaid and overpaid["insights"][0]["kind"] == "constant"


def test_rows_are_shared_only_when_enabled(data_dir):
    open_server = create_server(
        Settings(_env_file=None, data_dir=data_dir, share_rows_with_cloud=True)
    )
    assert len(query(open_server, ROW_LEVEL)["rows"]) == 30
    refused = query(open_server, "SELECT phone FROM patients")
    assert refused["refused"] == "forbidden_data"
    (profile,) = talk(open_server, ("profile_table", {"database": DB, "table": "patients"}))
    assert "phone" not in profile["sample"]["columns"] and "09000000" not in json.dumps(profile)


def test_profile_hides_sensitive_values(server):
    (answer,) = talk(server, ("profile_table", {"database": DB, "table": "patients"}))
    text = json.dumps(answer, ensure_ascii=False)
    assert "09000000" not in text and "sample" not in answer
    gender = next(c for c in answer["columns"] if c["name"] == "gender")
    assert sum(n for _, n in gender["common_values"]) == 3000


def test_row_names_are_described_only_when_rows_are_shared(server, data_dir):
    call = ("describe_database", {"database": DB})
    hidden = talk(server, call)[0]["schema"]
    shared = Settings(_env_file=None, data_dir=data_dir, share_rows_with_cloud=True)
    shown = talk(create_server(shared), call)[0]["schema"]
    assert "درمانگاه سپید" not in hidden and "درمانگاه سپید" in shown


def test_refusal_explains_personal_columns(server):
    answer = query(server, "SELECT avg(julianday('now') - julianday(birth_date)) FROM patients")
    assert answer["refused"] == "forbidden_data" and "personal data" in answer["message"]


def test_wrong_chart_is_explained_with_alternatives(server):
    call = {
        "database": DB,
        "sql": PRESETS[2].sql,
        "chart": {"type": "bar", "x": "شهر", "y": "مجموع", "title": "t"},
    }
    (answer,) = talk(server, ("create_chart", call))
    assert not answer["ok"] and "no column" in answer["problems"][0]
    assert answer["suggested_charts"][0]["type"] == "bar"


@pytest.mark.parametrize(
    ("sql", "expected"),
    [
        ("SELECT * FROM t", False),
        ("SELECT count(*) FROM t", True),
        ("SELECT a FROM t GROUP BY a", True),
        ("SELECT DISTINCT a FROM t", True),
        ("WITH x AS (SELECT a, count(*) n FROM t GROUP BY a) SELECT * FROM x", True),
        ("WITH x AS (SELECT * FROM t) SELECT * FROM x", False),
        ("SELECT a, sum(b) OVER () FROM t", False),
        ("SELECT (SELECT max(b) FROM u), a FROM t", False),
        ("SELECT * FROM (SELECT a, sum(b) FROM t GROUP BY a) z JOIN t ON 1", False),
        ("SELECT a FROM t UNION ALL SELECT count(*) FROM t", False),
        ("SELECT 100.0 * avg(x = 1) FROM t", True),
    ],
)
def test_aggregation_check(sql, expected):
    assert is_aggregated(sql, "sqlite") is expected


def test_catalog_reloads_a_changed_file(data_dir, tmp_path):
    catalog = DatabaseCatalog(tmp_path, allow_sensitive=False)
    assert catalog.names() == []
    shutil.copy(data_dir / DB, tmp_path / "a.db")
    first = catalog.open("a.db")
    assert catalog.open("a.db") is first
    (tmp_path / "a.db").unlink()
    with pytest.raises(UnknownDatabase):
        catalog.open("a.db")
