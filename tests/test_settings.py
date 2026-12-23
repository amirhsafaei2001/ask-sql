from pathlib import Path

import pytest
from pydantic import ValidationError

from ask_sql.config import load_settings


@pytest.fixture(autouse=True)
def clean_env(monkeypatch, tmp_path):
    monkeypatch.delenv("ASK_SQL_ENVIRONMENT", raising=False)
    monkeypatch.delenv("ASK_SQL_DATA_DIR", raising=False)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(Path, "home", lambda: tmp_path / "home")


def test_development_defaults_to_home():
    assert load_settings().data_dir == (Path.home() / ".ask_sql").resolve()


def test_data_dir_comes_from_environment(monkeypatch, tmp_path):
    monkeypatch.setenv("ASK_SQL_DATA_DIR", str(tmp_path / "my data"))
    assert load_settings().sample_db_path == (tmp_path / "my data" / "clinics.db").resolve()


def test_dotenv_is_read_in_development(tmp_path):
    (tmp_path / ".env").write_text(f"ASK_SQL_DATA_DIR={(tmp_path / 'x').as_posix()}\n")
    assert load_settings().data_dir == (tmp_path / "x").resolve()


def test_dotenv_in_the_data_folder_is_read_and_the_local_one_wins(tmp_path):
    folder = tmp_path / "home" / ".ask_sql"
    folder.mkdir(parents=True)
    (folder / ".env").write_text("ANTHROPIC_API_KEY=from-home\nASK_SQL_OLLAMA_MODEL=home\n")
    (tmp_path / ".env").write_text("ASK_SQL_OLLAMA_MODEL=local\n")
    settings = load_settings()
    assert settings.anthropic_api_key.get_secret_value() == "from-home"
    assert settings.ollama_model == "local"


def test_production_requires_data_dir_and_ignores_dotenv(monkeypatch, tmp_path):
    (tmp_path / ".env").write_text("ASK_SQL_DATA_DIR=from-dotenv\n")
    monkeypatch.setenv("ASK_SQL_ENVIRONMENT", "production")
    with pytest.raises(ValidationError, match="ASK_SQL_DATA_DIR is required"):
        load_settings()


def test_invalid_value_is_not_echoed(monkeypatch):
    monkeypatch.setenv("ASK_SQL_ENVIRONMENT", "s3cret-value")
    with pytest.raises(ValidationError) as error:
        load_settings()
    assert "s3cret-value" not in str(error.value)


def test_empty_api_key_from_compose_means_no_key(monkeypatch, tmp_path):
    """compose.yaml passes an empty string when the key is not set."""
    monkeypatch.setenv("ANTHROPIC_API_KEY", "")
    assert not load_settings().anthropic_api_key
