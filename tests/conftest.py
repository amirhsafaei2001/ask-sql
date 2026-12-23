import sqlite3
from contextlib import closing

import pytest

from sample_data import generate


@pytest.fixture(scope="session")
def clinic_db(tmp_path_factory):
    path = tmp_path_factory.mktemp("clinic") / "clinics.db"
    generate.build(path)
    return path


@pytest.fixture(scope="session")
def library_db(tmp_path_factory):
    """A deliberately different database: CamelCase, no declared keys, mixed date formats."""
    path = tmp_path_factory.mktemp("library") / "my library.db"
    with closing(sqlite3.connect(path)) as conn:
        conn.executescript(
            """
            CREATE TABLE Branches (BranchId INTEGER PRIMARY KEY, Title TEXT, Region TEXT);
            CREATE TABLE Members (
                MemberId INTEGER PRIMARY KEY, Name TEXT, Email TEXT, HomeBranchId INTEGER,
                JoinedJalali TEXT, IsActive INTEGER, ReferrerMemberId INTEGER);
            CREATE TABLE Categories (CategoryId INTEGER PRIMARY KEY, Name TEXT);
            CREATE TABLE Books (
                ISBN TEXT PRIMARY KEY, Title TEXT, CategoryId INTEGER, PublishYear INTEGER,
                Price TEXT, Summary TEXT, Cover BLOB);
            CREATE TABLE Loans (
                LoanId INTEGER PRIMARY KEY, MemberId INTEGER, BookIsbn TEXT, LoanedAt INTEGER,
                ReturnedAt INTEGER, FineAmount REAL, WarehouseId INTEGER);
            CREATE TABLE "سفارش ها" ("شناسه" INTEGER PRIMARY KEY, "تاریخ" TEXT, "مبلغ" INTEGER,
                "وضعیت" TEXT, "a ""quoted"" col" TEXT);
            CREATE TABLE Archive (Note TEXT, CreatedAt DATETIME);
            CREATE VIEW ActiveMembers AS SELECT * FROM Members WHERE IsActive = 1;
            """
        )
        rows = range(1, 201)
        many = conn.executemany
        many(
            "INSERT INTO Branches VALUES (?,?,?)",
            [(i, f"Branch {i}", ["North", "South"][i % 2]) for i in range(1, 7)],
        )
        many("INSERT INTO Categories VALUES (?,?)", [(i, f"Genre {i}") for i in range(1, 9)])
        many(
            "INSERT INTO Members VALUES (?,?,?,?,?,?,?)",
            [
                (i, f"Member {i}", f"m{i}@example.com", i % 6 + 1)
                + (f"140{i % 4}/{i % 12 + 1:02d}/{i % 29 + 1:02d}", int(i % 5 > 0))
                + (i - 1 if i % 3 == 0 else None,)
                for i in rows
            ],
        )
        many(
            "INSERT INTO Books VALUES (?,?,?,?,?,?,?)",
            [
                (f"978-{i:09d}", f"Book {i}", i % 8 + 1, 1950 + i % 70, f"{i * 3}.50")
                + (f"A long description of book number {i}. " * 3, b"\x00\x01")
                for i in rows
            ],
        )
        many(
            "INSERT INTO Loans VALUES (?,?,?,?,?,?,?)",
            [
                (i, i % 200 + 1, f"978-{i % 200 + 1:09d}", 1_700_000_000 + i * 86400)
                + (1_700_500_000 + i * 86400 if i % 4 else None, (i % 7) * 1.5, 9000 + i)
                for i in range(1, 1001)
            ],
        )
        many(
            'INSERT INTO "سفارش ها" VALUES (?,?,?,?,?)',
            [(i, f"1403-{i % 12 + 1:02d}-15", i * 1000, ["باز", "بسته"][i % 2], "x") for i in rows],
        )
        conn.commit()
    return path
