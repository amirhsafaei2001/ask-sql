import pytest

from acceptance.databases import build_library
from ask_sql.sample_data import generate


@pytest.fixture(scope="session")
def clinic_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("clinic") / "clinics.db"
    generate.build(path)
    return path


@pytest.fixture(scope="session")
def library_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("library") / "my library.db"
    build_library(path)
    return path
