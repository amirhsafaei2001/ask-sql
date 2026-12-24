"""Build the synthetic clinic-network database.

Run with: python -m ask_sql.sample_data.generate

The data is fully synthetic and deterministic for a given seed. Known patterns are
planted on purpose (see the constants below) so later analyses can be checked
against a ground truth. Dates are Gregorian ISO-8601 text; amounts are Toman.
"""

import random
import sqlite3
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path

from ask_sql.config import load_settings
from ask_sql.text import PERSIAN

SEED = 1404
START = date(2024, 1, 1)
END = date(2025, 12, 31)
APPLICATION_ID = 0x41534B51  # "ASKQ": marks files this script may replace.

# Planted patterns.
OUTAGE_CLINIC_ID = 3
OUTAGE_MONTH = (2025, 7)
OUTAGE_FACTOR = 0.2
WINTER_SPECIALTY_ID = 1
WINTER_FACTOR = 1.8
PRICE_RISE_2025 = 1.25
OUTLIER_PAYMENTS = 12
OUTLIER_FACTOR = 10

PATIENT_COUNT = 3000

SCHEMA = """
CREATE TABLE clinics (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    city TEXT NOT NULL,
    opened_on TEXT NOT NULL
);
CREATE TABLE specialties (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE
);
CREATE TABLE insurers (
    id INTEGER PRIMARY KEY,
    name TEXT NOT NULL UNIQUE,
    coverage_percent INTEGER NOT NULL CHECK (coverage_percent BETWEEN 0 AND 100)
);
CREATE TABLE doctors (
    id INTEGER PRIMARY KEY,
    clinic_id INTEGER NOT NULL REFERENCES clinics(id),
    specialty_id INTEGER NOT NULL REFERENCES specialties(id),
    full_name TEXT NOT NULL,
    hired_on TEXT NOT NULL
);
CREATE TABLE patients (
    id INTEGER PRIMARY KEY,
    insurer_id INTEGER REFERENCES insurers(id),
    full_name TEXT NOT NULL,
    gender TEXT NOT NULL CHECK (gender IN ('female', 'male')),
    birth_date TEXT NOT NULL,
    city TEXT NOT NULL,
    phone TEXT NOT NULL,
    registered_on TEXT NOT NULL
);
CREATE TABLE services (
    id INTEGER PRIMARY KEY,
    specialty_id INTEGER NOT NULL REFERENCES specialties(id),
    name TEXT NOT NULL,
    base_price INTEGER NOT NULL CHECK (base_price > 0)
);
CREATE TABLE appointments (
    id INTEGER PRIMARY KEY,
    patient_id INTEGER NOT NULL REFERENCES patients(id),
    doctor_id INTEGER NOT NULL REFERENCES doctors(id),
    booked_on TEXT NOT NULL,
    scheduled_at TEXT NOT NULL,
    status TEXT NOT NULL CHECK (status IN ('completed', 'cancelled', 'no_show')),
    wait_minutes INTEGER CHECK (wait_minutes >= 0),
    satisfaction INTEGER CHECK (satisfaction BETWEEN 1 AND 5),
    UNIQUE (doctor_id, scheduled_at)
);
CREATE TABLE appointment_services (
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    service_id INTEGER NOT NULL REFERENCES services(id),
    quantity INTEGER NOT NULL CHECK (quantity > 0),
    unit_price INTEGER NOT NULL CHECK (unit_price > 0),
    PRIMARY KEY (appointment_id, service_id)
);
CREATE TABLE payments (
    id INTEGER PRIMARY KEY,
    appointment_id INTEGER NOT NULL REFERENCES appointments(id),
    paid_on TEXT NOT NULL,
    payer TEXT NOT NULL CHECK (payer IN ('patient', 'insurer')),
    method TEXT NOT NULL CHECK (method IN ('card', 'cash', 'online', 'transfer')),
    amount INTEGER NOT NULL CHECK (amount > 0)
);
CREATE INDEX idx_doctors_clinic ON doctors(clinic_id);
CREATE INDEX idx_appointments_patient ON appointments(patient_id);
CREATE INDEX idx_appointments_scheduled ON appointments(scheduled_at);
CREATE INDEX idx_payments_appointment ON payments(appointment_id);
"""

# (name, city, opened_on, relative demand)
CLINICS = [
    ("درمانگاه مهر", "تهران", "2015-04-12", 1.5),
    ("درمانگاه نسیم", "تهران", "2019-09-01", 1.2),
    ("درمانگاه سپید", "اصفهان", "2017-02-20", 1.1),
    ("درمانگاه آفتاب", "شیراز", "2018-06-10", 1.0),
    ("درمانگاه باران", "رشت", "2020-10-05", 0.8),
    ("درمانگاه توس", "مشهد", "2016-11-15", 1.1),
]
# specialty name -> [(service, base price)]
SPECIALTIES = {
    "داخلی": [("ویزیت داخلی", 250_000), ("نوار قلب", 180_000), ("تزریق سرم", 220_000)],
    "کودکان": [("ویزیت کودکان", 270_000), ("پایش رشد", 150_000), ("واکسیناسیون", 320_000)],
    "زنان": [("ویزیت زنان", 320_000), ("سونوگرافی", 650_000)],
    "پوست": [("ویزیت پوست", 330_000), ("لیزر درمانی", 1_400_000), ("کرایوتراپی", 480_000)],
    "دندان‌پزشکی": [("معاینهٔ دندان", 200_000), ("پرکردن دندان", 1_100_000), ("جرم‌گیری", 850_000)],
    "ارتوپدی": [("ویزیت ارتوپدی", 350_000), ("رادیوگرافی", 420_000), ("آتل‌بندی", 560_000)],
}
INSURERS = [
    ("بیمهٔ همگانی نمونه", 70),
    ("بیمهٔ کارکنان نمونه", 80),
    ("بیمهٔ تکمیلی نمونه", 90),
]
FEMALE_NAMES = "زهرا مریم سارا نرگس الهام نیلوفر فاطمه لیلا شیرین پریسا مهسا رؤیا".split()
MALE_NAMES = "علی رضا محمد امیر حسین کاوه آرش سعید مهدی بهرام نیما پویا".split()
LAST_NAMES = (
    "احمدی کریمی رضایی موسوی جعفری صادقی رحیمی قاسمی نوری شریفی "
    "کاظمی یوسفی اکبری محمدی مرادی زارعی باقری فرهادی"
).split()

_ENGLISH = {
    **{"درمانگاه مهر": "Mehr Clinic", "درمانگاه نسیم": "Nasim Clinic"},
    **{"درمانگاه سپید": "Sepid Clinic", "درمانگاه آفتاب": "Aftab Clinic"},
    **{"درمانگاه باران": "Baran Clinic", "درمانگاه توس": "Toos Clinic"},
    **{"تهران": "Tehran", "اصفهان": "Isfahan", "شیراز": "Shiraz", "رشت": "Rasht"},
    **{"مشهد": "Mashhad", "داخلی": "Internal medicine", "کودکان": "Pediatrics"},
    **{"زنان": "Gynecology", "پوست": "Dermatology", "دندان‌پزشکی": "Dentistry"},
    **{"ارتوپدی": "Orthopedics", "ویزیت داخلی": "Internal medicine visit"},
    **{"نوار قلب": "ECG", "تزریق سرم": "IV drip", "ویزیت کودکان": "Pediatric visit"},
    **{"پایش رشد": "Growth check", "واکسیناسیون": "Vaccination"},
    **{"ویزیت زنان": "Gynecology visit", "سونوگرافی": "Ultrasound"},
    **{"ویزیت پوست": "Dermatology visit", "لیزر درمانی": "Laser treatment"},
    **{"کرایوتراپی": "Cryotherapy", "معاینهٔ دندان": "Dental exam"},
    **{"پرکردن دندان": "Tooth filling", "جرم‌گیری": "Teeth scaling"},
    **{"ویزیت ارتوپدی": "Orthopedic visit", "رادیوگرافی": "X-ray", "آتل‌بندی": "Splinting"},
    **{"بیمهٔ همگانی نمونه": "Sample Public Insurance"},
    **{"بیمهٔ کارکنان نمونه": "Sample Employee Insurance"},
    **{"بیمهٔ تکمیلی نمونه": "Sample Supplementary Insurance"},
}
_LATIN_NAMES = dict(
    zip(
        FEMALE_NAMES + MALE_NAMES + LAST_NAMES,
        "Zahra Maryam Sara Narges Elham Niloufar Fatemeh Leila Shirin Parisa Mahsa Roya "
        "Ali Reza Mohammad Amir Hossein Kaveh Arash Saeed Mehdi Bahram Nima Pouya "
        "Ahmadi Karimi Rezaei Mousavi Jafari Sadeghi Rahimi Ghasemi Nouri Sharifi "
        "Kazemi Yousefi Akbari Mohammadi Moradi Zarei Bagheri Farhadi".split(),
        strict=True,
    )
)


def _to_english(value: object) -> object:
    """The same data with English names; numbers, dates and patterns do not change."""
    if not isinstance(value, str) or not PERSIAN.search(value):
        return value
    if value in _ENGLISH:
        return _ENGLISH[value]
    return " ".join(_LATIN_NAMES[word] for word in value.split())


def _doctors(rng: random.Random) -> list[tuple]:
    rows = []
    for clinic_id in range(1, len(CLINICS) + 1):
        for specialty_id in range(1, len(SPECIALTIES) + 1):
            name = f"{rng.choice(FEMALE_NAMES + MALE_NAMES)} {rng.choice(LAST_NAMES)}"
            hired = date(2021, 1, 1) + timedelta(days=rng.randrange(1000))
            rows.append((len(rows) + 1, clinic_id, specialty_id, name, hired.isoformat()))
    return rows


def _patients(rng: random.Random) -> list[dict]:
    cities = [clinic[1] for clinic in CLINICS]
    weights = [clinic[3] for clinic in CLINICS]
    rows = []
    for patient_id in range(1, PATIENT_COUNT + 1):
        gender = rng.choice(["female", "male"])
        first = rng.choice(FEMALE_NAMES if gender == "female" else MALE_NAMES)
        is_child = rng.random() < 0.2
        birth = (date(2012, 1, 1) if is_child else date(1945, 1, 1)) + timedelta(
            days=rng.randrange(3650 if is_child else 21000)
        )
        rows.append(
            {
                "id": patient_id,
                "insurer_id": rng.choices([None, 1, 2, 3], [25, 40, 25, 10])[0],
                "name": f"{first} {rng.choice(LAST_NAMES)}",
                "gender": gender,
                "birth": birth,
                "is_child": is_child,
                "city": rng.choices(cities, weights)[0],
                # 0900-000 prefix: clearly artificial numbers.
                "phone": f"0900000{patient_id:04d}",
                "registered": None,
            }
        )
    return rows


def _eligible(patient: dict, specialty: str) -> bool:
    if specialty == "کودکان":
        return patient["is_child"]
    if specialty == "زنان":
        return patient["gender"] == "female" and not patient["is_child"]
    return specialty == "دندان‌پزشکی" or not patient["is_child"]


def _demand(day: date, clinic_id: int, specialty_id: int) -> float:
    demand = 0.95 * CLINICS[clinic_id - 1][3]
    if day.year == 2025:
        demand *= 1.1
    if day.weekday() == 5:  # Saturday opens the Iranian work week.
        demand *= 1.25
    if specialty_id == WINTER_SPECIALTY_ID and day.month in (12, 1, 2):
        demand *= WINTER_FACTOR
    if clinic_id == OUTAGE_CLINIC_ID and (day.year, day.month) == OUTAGE_MONTH:
        demand *= OUTAGE_FACTOR
    return demand


def _generate(seed: int) -> dict[str, list[tuple]]:
    rng = random.Random(seed)
    doctors, patients = _doctors(rng), _patients(rng)
    specialty_names = list(SPECIALTIES)
    pools = {
        (city, specialty): [p for p in patients if p["city"] == city and _eligible(p, specialty)]
        for city in dict.fromkeys(clinic[1] for clinic in CLINICS)
        for specialty in specialty_names
    }
    services = []
    for specialty_id, items in enumerate(SPECIALTIES.values(), 1):
        for name, price in items:
            services.append((len(services) + 1, specialty_id, name, price))

    appointments, items, payments = [], [], []
    day = START
    while day <= END:
        if day.weekday() == 4:  # Clinics are closed on Fridays.
            day += timedelta(days=1)
            continue
        for doctor_id, clinic_id, specialty_id, _, _ in doctors:
            demand = _demand(day, clinic_id, specialty_id)
            count = int(demand) + (rng.random() < demand % 1)
            pool = pools[CLINICS[clinic_id - 1][1], specialty_names[specialty_id - 1]]
            for slot in sorted(rng.sample(range(27), count)):
                patient = rng.choice(pool)
                lead_days = min(int(rng.expovariate(1 / 8)), 45)
                booked = day - timedelta(days=lead_days)
                if patient["registered"] is None or booked < patient["registered"]:
                    patient["registered"] = booked
                draw = rng.random()
                no_show = 0.04 + 0.008 * lead_days
                status = (
                    "no_show"
                    if draw < no_show
                    else "cancelled"
                    if draw < no_show + 0.07
                    else "completed"
                )
                wait = satisfaction = None
                if status == "completed":
                    wait = max(0, round(rng.gauss(14 + slot * 0.9, 9)))
                    score = round(rng.gauss(4.9 - wait * 0.045, 0.6))
                    # Not every patient answers the survey.
                    satisfaction = min(5, max(1, score)) if rng.random() < 0.7 else None
                time = datetime(day.year, day.month, day.day, 8) + timedelta(minutes=20 * slot)
                appointment_id = len(appointments) + 1
                appointments.append(
                    (
                        appointment_id,
                        patient["id"],
                        doctor_id,
                        booked.isoformat(),
                        time.isoformat(sep=" "),
                        status,
                        wait,
                        satisfaction,
                    )
                )
                if status != "completed":
                    continue

                offered = [s for s in services if s[1] == specialty_id]
                chosen = [offered[0]] + [s for s in offered[1:] if rng.random() < 0.3]
                total = 0
                for service_id, _, _, base_price in chosen:
                    rise = PRICE_RISE_2025 if day.year == 2025 else 1
                    price = round(base_price * rise / 1000) * 1000
                    items.append((appointment_id, service_id, 1, price))
                    total += price

                insurer_id = patient["insurer_id"]
                coverage = INSURERS[insurer_id - 1][1] if insurer_id else 0
                insurer_share = total * coverage // 100
                if rng.random() >= 0.03:  # 3% of patient shares stay unpaid.
                    method = rng.choices(["card", "online", "cash"], [70, 20, 10])[0]
                    payments.append(
                        [appointment_id, day.isoformat(), "patient", method, total - insurer_share]
                    )
                settled = day + timedelta(days=rng.randint(15, 45))
                if insurer_share and settled <= END:
                    payments.append(
                        [appointment_id, settled.isoformat(), "insurer", "transfer", insurer_share]
                    )
        day += timedelta(days=1)

    for payment in rng.sample([p for p in payments if p[2] == "patient"], OUTLIER_PAYMENTS):
        payment[4] *= OUTLIER_FACTOR

    patient_rows = [
        (
            p["id"],
            p["insurer_id"],
            p["name"],
            p["gender"],
            p["birth"].isoformat(),
            p["city"],
            p["phone"],
            (p["registered"] or START).isoformat(),
        )
        for p in patients
    ]
    return {
        "clinics": [(i, *clinic[:3]) for i, clinic in enumerate(CLINICS, 1)],
        "specialties": list(enumerate(specialty_names, 1)),
        "insurers": [(i, *insurer) for i, insurer in enumerate(INSURERS, 1)],
        "doctors": doctors,
        "patients": patient_rows,
        "services": services,
        "appointments": appointments,
        "appointment_services": items,
        "payments": [(i, *p) for i, p in enumerate(payments, 1)],
    }


def _is_sample_database(path: Path) -> bool:
    try:
        with closing(sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)) as conn:
            return conn.execute("PRAGMA application_id").fetchone()[0] == APPLICATION_ID
    except sqlite3.DatabaseError:
        return False


def build(path: Path, seed: int = SEED, *, language: str = "fa") -> dict[str, int]:
    """Create the database at `path` and return row counts per table.

    An existing file is replaced only if this script created it, and only once
    the new database is complete.
    """
    path = Path(path)
    if path.exists() and not _is_sample_database(path):
        raise FileExistsError(f"Refusing to replace a file this script did not create: {path}")

    data = _generate(seed)
    if language == "en":
        data = {t: [tuple(map(_to_english, row)) for row in rows] for t, rows in data.items()}
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(path.name + ".partial")
    partial.unlink(missing_ok=True)
    try:
        with closing(sqlite3.connect(partial)) as conn:
            conn.execute("PRAGMA foreign_keys = ON")
            conn.execute(f"PRAGMA application_id = {APPLICATION_ID}")
            conn.executescript(SCHEMA)
            with conn:
                for table, rows in data.items():
                    marks = ", ".join("?" * len(rows[0]))
                    # Table names come from the constant keys above.
                    conn.executemany(f"INSERT INTO {table} VALUES ({marks})", rows)  # noqa: S608
        partial.replace(path)
    finally:
        partial.unlink(missing_ok=True)
    return {table: len(rows) for table, rows in data.items()}


if __name__ == "__main__":
    settings = load_settings()
    build(settings.sample_db_path_en, language="en")
    counts = build(settings.sample_db_path)
    print(f"Created {settings.sample_db_path} and {settings.sample_db_path_en.name}")
    for table_name, row_count in counts.items():
        print(f"  {table_name:<22}{row_count:>8,}")
