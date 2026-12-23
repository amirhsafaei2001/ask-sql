import hashlib
import sqlite3
from contextlib import closing

import pytest

from sample_data import generate

EXPECTED_FOREIGN_KEYS = {
    ("doctors", "clinic_id", "clinics"),
    ("doctors", "specialty_id", "specialties"),
    ("patients", "insurer_id", "insurers"),
    ("services", "specialty_id", "specialties"),
    ("appointments", "patient_id", "patients"),
    ("appointments", "doctor_id", "doctors"),
    ("appointment_services", "appointment_id", "appointments"),
    ("appointment_services", "service_id", "services"),
    ("payments", "appointment_id", "appointments"),
}


def content_hash(path):
    digest = hashlib.sha256()
    with closing(sqlite3.connect(path)) as conn:
        for line in conn.iterdump():
            digest.update(line.encode())
    return digest.hexdigest()


@pytest.fixture(scope="module")
def db_path(tmp_path_factory):
    path = tmp_path_factory.mktemp("sample") / "clinics.db"
    generate.build(path)
    return path


@pytest.fixture(scope="module")
def query(db_path):
    with closing(sqlite3.connect(f"{db_path.as_uri()}?mode=ro", uri=True)) as conn:
        yield lambda sql, *params: conn.execute(sql, params).fetchall()


def test_same_seed_gives_same_content_and_other_seed_does_not(db_path, tmp_path):
    generate.build(tmp_path / "same.db")
    generate.build(tmp_path / "other.db", seed=1)
    assert content_hash(tmp_path / "same.db") == content_hash(db_path)
    assert content_hash(tmp_path / "other.db") != content_hash(db_path)


def test_relationships_are_declared_and_intact(query):
    tables = [r[0] for r in query("SELECT name FROM sqlite_master WHERE type = 'table'")]
    declared = {
        (table, fk[3], fk[2])
        for table in tables
        for fk in query(f"PRAGMA foreign_key_list({table})")
    }
    assert len(tables) == 9
    assert declared == EXPECTED_FOREIGN_KEYS
    assert query("PRAGMA foreign_key_check") == []
    assert query("PRAGMA integrity_check") == [("ok",)]


@pytest.mark.parametrize(
    "violations",
    [
        # booked after the visit
        "SELECT count(*) FROM appointments WHERE booked_on > date(scheduled_at)",
        # booked before the patient registered, or registered before birth
        """SELECT count(*) FROM appointments a JOIN patients p ON p.id = a.patient_id
           WHERE a.booked_on < p.registered_on OR p.registered_on < p.birth_date""",
        # seen by a doctor who was not hired yet
        """SELECT count(*) FROM appointments a JOIN doctors d ON d.id = a.doctor_id
           WHERE date(a.scheduled_at) < d.hired_on""",
        # paid before the visit, or for a visit that did not happen
        """SELECT count(*) FROM payments p JOIN appointments a ON a.id = p.appointment_id
           WHERE p.paid_on < date(a.scheduled_at) OR a.status <> 'completed'""",
        # service outside the doctor's specialty
        """SELECT count(*) FROM appointment_services x
           JOIN appointments a ON a.id = x.appointment_id JOIN doctors d ON d.id = a.doctor_id
           JOIN services s ON s.id = x.service_id WHERE s.specialty_id <> d.specialty_id""",
        # completed visits have services and a waiting time; others have neither
        """SELECT count(*) FROM appointments a WHERE (a.status = 'completed') <>
           (a.wait_minutes IS NOT NULL AND EXISTS
            (SELECT 1 FROM appointment_services x WHERE x.appointment_id = a.id))""",
        # open on a Friday
        "SELECT count(*) FROM appointments WHERE strftime('%w', scheduled_at) = '5'",
        # insurer payment for an uninsured patient
        """SELECT count(*) FROM payments p JOIN appointments a ON a.id = p.appointment_id
           JOIN patients t ON t.id = a.patient_id
           WHERE p.payer = 'insurer' AND t.insurer_id IS NULL""",
    ],
)
def test_data_is_logically_consistent(query, violations):
    assert query(violations) == [(0,)]


def test_planted_outage(query):
    counts = dict(
        query(
            """SELECT strftime('%m', a.scheduled_at), count(*) FROM appointments a
               JOIN doctors d ON d.id = a.doctor_id
               WHERE d.clinic_id = ? AND a.scheduled_at >= '2025-06' AND a.scheduled_at < '2025-09'
               GROUP BY 1""",
            generate.OUTAGE_CLINIC_ID,
        )
    )
    assert counts["07"] < 0.4 * (counts["06"] + counts["08"]) / 2


def test_planted_no_show_rises_with_lead_time(query):
    rate = """SELECT avg(status = 'no_show') FROM appointments
              WHERE julianday(date(scheduled_at)) - julianday(booked_on) BETWEEN ? AND ?"""
    assert query(rate, 21, 45)[0][0] > 2 * query(rate, 0, 3)[0][0]


def test_planted_satisfaction_falls_with_waiting(query):
    score = "SELECT avg(satisfaction) FROM appointments WHERE wait_minutes BETWEEN ? AND ?"
    assert query(score, 0, 10)[0][0] - query(score, 40, 999)[0][0] > 1


def test_planted_winter_peak(query):
    visits = """SELECT count(*) * 1.0 / count(DISTINCT date(scheduled_at)) FROM appointments a
                JOIN doctors d ON d.id = a.doctor_id WHERE d.specialty_id = ?
                AND (strftime('%m', scheduled_at) IN ('12', '01', '02')) = ?"""
    specialty = generate.WINTER_SPECIALTY_ID
    assert query(visits, specialty, 1)[0][0] > 1.4 * query(visits, specialty, 0)[0][0]


def test_planted_price_rise(query):
    prices = """SELECT avg(unit_price) FROM appointment_services x
                JOIN appointments a ON a.id = x.appointment_id
                WHERE service_id = 1 AND strftime('%Y', scheduled_at) = ?"""
    ratio = query(prices, "2025")[0][0] / query(prices, "2024")[0][0]
    assert ratio == pytest.approx(generate.PRICE_RISE_2025, abs=0.01)


def test_planted_payment_outliers_are_the_only_overpayments(query):
    overpaid = query(
        """SELECT p.amount * 1.0 / (b.total - b.total * coalesce(i.coverage_percent, 0) / 100)
           FROM payments p
           JOIN (SELECT appointment_id, sum(quantity * unit_price) AS total
                 FROM appointment_services GROUP BY 1) b USING (appointment_id)
           JOIN appointments a ON a.id = p.appointment_id
           JOIN patients t ON t.id = a.patient_id
           LEFT JOIN insurers i ON i.id = t.insurer_id
           WHERE p.payer = 'patient'
             AND p.amount <> b.total - b.total * coalesce(i.coverage_percent, 0) / 100"""
    )
    assert overpaid == [(generate.OUTLIER_FACTOR,)] * generate.OUTLIER_PAYMENTS


def test_rebuild_replaces_own_file(tmp_path):
    path = tmp_path / "clinics.db"
    generate.build(path, seed=1)
    before = content_hash(path)
    generate.build(path, seed=2)
    assert content_hash(path) != before
    assert [p.name for p in tmp_path.iterdir()] == ["clinics.db"]


def test_foreign_database_is_never_replaced(tmp_path):
    path = tmp_path / "clinics.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.execute("CREATE TABLE precious (x)")
    before = path.read_bytes()
    with pytest.raises(FileExistsError):
        generate.build(path)
    assert path.read_bytes() == before


def test_failed_build_keeps_the_old_file(tmp_path, monkeypatch):
    path = tmp_path / "clinics.db"
    generate.build(path)
    before = path.read_bytes()
    broken = {"clinics": [(1, "a", "b", "c"), (1, "a", "b", "c")]}
    monkeypatch.setattr(generate, "_generate", lambda seed: broken)
    with pytest.raises(sqlite3.IntegrityError):
        generate.build(path)
    assert path.read_bytes() == before
    assert [p.name for p in tmp_path.iterdir()] == ["clinics.db"]
