"""Five handwritten analyses for the sample clinic database, in both languages."""

import re
from dataclasses import dataclass

from ask_sql.charts.spec import ChartSpec
from ask_sql.db.schema import Schema
from ask_sql.text import current_language


@dataclass(frozen=True)
class Preset:
    id: str
    question: str
    sql: str
    chart: ChartSpec
    tables: frozenset[str]


PRESETS = (
    Preset(
        "monthly_visits_by_clinic",
        "تعداد نوبت‌های هر درمانگاه در طول زمان چه تغییری کرده است؟",
        """SELECT strftime('%Y-%m', a.scheduled_at) AS "ماه", c.name AS "درمانگاه",
       count(*) AS "تعداد نوبت"
FROM appointments AS a
JOIN doctors AS d ON d.id = a.doctor_id
JOIN clinics AS c ON c.id = d.clinic_id
GROUP BY 1, 2
ORDER BY 1, 2""",
        ChartSpec(
            type="line",
            x="ماه",
            y="تعداد نوبت",
            series="درمانگاه",
            title="نوبت‌های ماهانهٔ هر درمانگاه",
        ),
        frozenset({"appointments", "doctors", "clinics"}),
    ),
    Preset(
        "seasonality_by_specialty",
        "تقاضای کدام تخصص فصلی است؟",
        """SELECT strftime('%Y-%m', a.scheduled_at) AS "ماه", s.name AS "تخصص",
       count(*) AS "تعداد نوبت"
FROM appointments AS a
JOIN doctors AS d ON d.id = a.doctor_id
JOIN specialties AS s ON s.id = d.specialty_id
GROUP BY 1, 2
ORDER BY 1, 2""",
        ChartSpec(
            type="heatmap",
            x="ماه",
            y="تعداد نوبت",
            series="تخصص",
            title="نوبت‌های ماهانه به تفکیک تخصص",
        ),
        frozenset({"appointments", "doctors", "specialties"}),
    ),
    Preset(
        "billing_by_clinic",
        "کدام درمانگاه بیشترین مبلغ خدمات را ثبت کرده است؟",
        """SELECT c.name AS "درمانگاه", sum(x.quantity * x.unit_price) AS "مبلغ خدمات (تومان)"
FROM appointment_services AS x
JOIN appointments AS a ON a.id = x.appointment_id
JOIN doctors AS d ON d.id = a.doctor_id
JOIN clinics AS c ON c.id = d.clinic_id
GROUP BY c.id, c.name
ORDER BY 2 DESC""",
        ChartSpec(
            type="bar",
            x="درمانگاه",
            y="مبلغ خدمات (تومان)",
            title="مبلغ خدمات ثبت‌شده در هر درمانگاه",
        ),
        frozenset({"appointment_services", "appointments", "doctors", "clinics"}),
    ),
    Preset(
        "no_show_by_lead_time",
        "آیا رزرو زودتر باعث غیبت بیشتر بیماران می‌شود؟",
        """SELECT CAST(julianday(date(scheduled_at)) - julianday(booked_on) AS INTEGER)
         AS "فاصلهٔ رزرو تا نوبت (روز)",
       round(100.0 * avg(status = 'no_show'), 1) AS "نرخ غیبت (درصد)"
FROM appointments
GROUP BY 1
HAVING count(*) >= 100
ORDER BY 1""",
        ChartSpec(
            type="scatter",
            x="فاصلهٔ رزرو تا نوبت (روز)",
            y="نرخ غیبت (درصد)",
            title="نرخ غیبت بر اساس فاصلهٔ رزرو تا نوبت",
        ),
        frozenset({"appointments"}),
    ),
    Preset(
        "payments_above_bill",
        "کدام پرداخت‌های بیماران از سهم واقعی آن‌ها بیشتر است؟",
        """WITH bills AS (
    SELECT appointment_id, sum(quantity * unit_price) AS total
    FROM appointment_services
    GROUP BY appointment_id
), shares AS (
    SELECT p.id, p.paid_on, p.amount,
           b.total - b.total * coalesce(i.coverage_percent, 0) / 100 AS due
    FROM payments AS p
    JOIN bills AS b ON b.appointment_id = p.appointment_id
    JOIN appointments AS a ON a.id = p.appointment_id
    JOIN patients AS t ON t.id = a.patient_id
    LEFT JOIN insurers AS i ON i.id = t.insurer_id
    WHERE p.payer = 'patient'
)
SELECT 'پرداخت ' || id AS "پرداخت", date(paid_on) AS "تاریخ", due AS "سهم بیمار (تومان)",
       amount - due AS "مازاد (تومان)", round(1.0 * amount / due, 2) AS "نسبت پرداخت به سهم"
FROM shares
WHERE amount > due
ORDER BY amount - due DESC""",
        ChartSpec(
            type="bar",
            x="پرداخت",
            y="مازاد (تومان)",
            title="پرداخت‌های بیشتر از سهم بیمار",
        ),
        frozenset({"payments", "appointment_services", "appointments", "patients", "insurers"}),
    ),
)


ENGLISH = {  # id -> (question, chart title)
    "monthly_visits_by_clinic": (
        "How have visits to each clinic changed over time?",
        "Monthly visits to each clinic",
    ),
    "seasonality_by_specialty": (
        "Which specialty has seasonal demand?",
        "Monthly visits by specialty",
    ),
    "billing_by_clinic": (
        "Which clinic billed the most for services?",
        "Services billed by each clinic",
    ),
    "no_show_by_lead_time": (
        "Do patients miss more visits when they book earlier?",
        "No-show rate by days between booking and visit",
    ),
    "payments_above_bill": (
        "Which patients paid more than their real share?",
        "Payments above the patient's share",
    ),
}
ENGLISH_NAMES = {
    "فاصلهٔ رزرو تا نوبت (روز)": "Days from booking to visit",
    "نسبت پرداخت به سهم": "Paid to due ratio",
    "سهم بیمار (تومان)": "Patient share (Toman)",
    "مبلغ خدمات (تومان)": "Billed (Toman)",
    "نرخ غیبت (درصد)": "No-show rate (percent)",
    "مازاد (تومان)": "Excess (Toman)",
    "تعداد نوبت": "Visits",
    "درمانگاه": "Clinic",
    "پرداخت": "Payment",
    "تاریخ": "Date",
    "تخصص": "Specialty",
    "ماه": "Month",
}


def _english(preset: Preset) -> Preset:
    question, title = ENGLISH[preset.id]
    names = re.compile("|".join(map(re.escape, ENGLISH_NAMES)))  # longest first

    def translate(text: str | None) -> str | None:
        return text and names.sub(lambda match: ENGLISH_NAMES[match[0]], text)

    chart = preset.chart.model_copy(
        update={"title": title}
        | {name: translate(getattr(preset.chart, name)) for name in ("x", "y", "series")}
    )
    return Preset(preset.id, question, translate(preset.sql), chart, preset.tables)


PRESETS_EN = tuple(_english(preset) for preset in PRESETS)


def available_presets(schema: Schema) -> tuple[Preset, ...]:
    """Presets whose tables exist in this database."""
    if schema.dialect != "sqlite":
        return ()  # their SQL is written for the sample file
    tables = {table.name for table in schema.tables}
    presets = PRESETS_EN if current_language() == "en" else PRESETS
    return tuple(p for p in presets if p.tables <= tables)
