"""Tests for timestamp normalization (M2 + M3).

records.timestamp is normalized to canonical UTC on import so lexicographic
order equals chronological order and --since/--until slices are correct.
The exact original string is preserved in records.timestamp_original (NULL
when unchanged) and written back on export, so the directory form stays
lossless.
"""

import json
import sqlite3
import subprocess
import sys

import pytest

from arkiv.database import Database
from arkiv.record import normalize_timestamp
from arkiv.timefilter import build_time_filter


class TestNormalizeTimestamp:
    def test_offset_converted_to_utc_with_original(self):
        norm, orig = normalize_timestamp("2024-01-01T08:00:00-05:00")
        assert norm == "2024-01-01T13:00:00.000000Z"
        assert orig == "2024-01-01T08:00:00-05:00"

    def test_positive_offset(self):
        norm, orig = normalize_timestamp("2024-01-01T02:00:00+05:00")
        assert norm == "2023-12-31T21:00:00.000000Z"
        assert orig == "2024-01-01T02:00:00+05:00"

    def test_z_without_fraction_is_not_yet_canonical(self):
        # Spec section 6: the canonical form always has six fraction digits.
        norm, orig = normalize_timestamp("2024-01-01T08:00:00Z")
        assert norm == "2024-01-01T08:00:00.000000Z"
        assert orig == "2024-01-01T08:00:00Z"

    def test_explicit_utc_offset_spelled_back_to_z(self):
        norm, orig = normalize_timestamp("2024-01-01T08:00:00+00:00")
        assert norm == "2024-01-01T08:00:00.000000Z"
        assert orig == "2024-01-01T08:00:00+00:00"

    def test_naive_left_untouched(self):
        # No zone: cannot normalize without assuming one.
        norm, orig = normalize_timestamp("2024-01-01T08:00:00")
        assert norm == "2024-01-01T08:00:00"
        assert orig is None

    def test_date_only_left_untouched(self):
        norm, orig = normalize_timestamp("2024-01-15")
        assert norm == "2024-01-15"
        assert orig is None

    def test_none_and_unparseable(self):
        assert normalize_timestamp(None) == (None, None)
        assert normalize_timestamp("not a date") == ("not a date", None)


class TestImportNormalizes:
    def test_stored_timestamp_is_utc_original_preserved(self, tmp_path):
        f = tmp_path / "data.jsonl"
        f.write_text(
            '{"content": "a", "timestamp": "2024-01-01T08:00:00-05:00"}\n'
        )
        db = Database(tmp_path / "a.db")
        db.import_jsonl(f, collection="data")
        row = db.conn.execute(
            "SELECT timestamp, timestamp_original FROM records"
        ).fetchone()
        db.close()
        assert row["timestamp"] == "2024-01-01T13:00:00.000000Z"
        assert row["timestamp_original"] == "2024-01-01T08:00:00-05:00"

    def test_order_by_timestamp_is_chronological(self, tmp_path):
        f = tmp_path / "data.jsonl"
        # -05:00 record is 13:00Z (LATER); Z record is 08:00Z (EARLIER).
        # Raw lexicographic order would put '-05:00' first (wrong).
        f.write_text(
            '{"content": "later",  "timestamp": "2024-01-01T08:00:00-05:00"}\n'
            '{"content": "earlier","timestamp": "2024-01-01T08:00:00Z"}\n'
        )
        db = Database(tmp_path / "a.db")
        db.import_jsonl(f, collection="data")
        rows = db.query(
            "SELECT content FROM records ORDER BY timestamp"
        )
        db.close()
        assert [r["content"] for r in rows] == ["earlier", "later"]

    def test_insert_record_normalizes(self, tmp_path):
        db = Database(tmp_path / "a.db")
        db.insert_record(
            "data", "x", timestamp="2024-06-01T00:00:00-04:00"
        )
        row = db.conn.execute(
            "SELECT timestamp, timestamp_original FROM records"
        ).fetchone()
        db.close()
        assert row["timestamp"] == "2024-06-01T04:00:00.000000Z"
        assert row["timestamp_original"] == "2024-06-01T00:00:00-04:00"


class TestExportPreservesOriginal:
    def test_roundtrip_keeps_original_timestamp(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.jsonl").write_text(
            '{"content": "a", "timestamp": "2024-01-01T08:00:00-05:00"}\n'
        )
        (src / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        db = Database(tmp_path / "a.db")
        db.import_readme(src / "README.md")
        out = tmp_path / "out"
        db.export(out)
        db.close()
        text = (out / "data.jsonl").read_text()
        assert "2024-01-01T08:00:00-05:00" in text  # original, not the UTC form

    def test_canonical_utc_original_is_kept_for_export(self, tmp_path):
        src = tmp_path / "src"
        src.mkdir()
        (src / "data.jsonl").write_text(
            '{"content": "a", "timestamp": "2024-01-01T08:00:00Z"}\n'
        )
        (src / "README.md").write_text(
            "---\ncontents:\n- path: data.jsonl\n---\n"
        )
        db = Database(tmp_path / "a.db")
        db.import_readme(src / "README.md")
        row = db.conn.execute(
            "SELECT timestamp_original FROM records"
        ).fetchone()
        out = tmp_path / "out"
        db.export(out)
        db.close()
        # Spec section 6: a bare ...Z is rewritten to the six-digit form, so
        # the exact input is kept in timestamp_original and exported.
        assert row["timestamp_original"] == "2024-01-01T08:00:00Z"
        assert "2024-01-01T08:00:00Z" in (out / "data.jsonl").read_text()


class TestTemporalSliceAcrossOffsets:
    def _seed(self, tmp_path, ts):
        db = Database(tmp_path / "a.db")
        f = tmp_path / "data.jsonl"
        f.write_text(f'{{"content": "x", "timestamp": "{ts}"}}\n')
        db.import_jsonl(f, collection="data")
        return db

    def test_since_includes_offset_record_that_belongs_in_range(
        self, tmp_path
    ):
        # 2023-12-31T20:00:00-05:00 == 2024-01-01T01:00:00Z: it IS in 2024.
        db = self._seed(tmp_path, "2023-12-31T20:00:00-05:00")
        out = tmp_path / "out"
        db.export(out, since="2024-01-01")
        db.close()
        assert (out / "data.jsonl").exists()
        assert "2023-12-31T20:00:00-05:00" in (out / "data.jsonl").read_text()

    def test_since_excludes_offset_record_outside_range(self, tmp_path):
        # 2024-01-01T02:00:00+05:00 == 2023-12-31T21:00:00Z: NOT in 2024.
        db = self._seed(tmp_path, "2024-01-01T02:00:00+05:00")
        out = tmp_path / "out"
        db.export(out, since="2024-01-01")
        db.close()
        assert not (out / "data.jsonl").exists()


class TestBackwardCompat:
    def test_export_old_db_without_timestamp_original_column(self, tmp_path):
        # A genuine pre-migration database: records table has no
        # timestamp_original column. Opened read-only, export must not raise.
        db_path = tmp_path / "old.db"
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT, "
            "mimetype TEXT, uri TEXT, content TEXT, timestamp TEXT, "
            "metadata JSON);"
            "CREATE TABLE _schema (collection TEXT, key_path TEXT, type TEXT, "
            "count INTEGER, sample_values TEXT, description TEXT);"
            "CREATE TABLE _metadata (key TEXT PRIMARY KEY, value TEXT);"
        )
        conn.execute(
            "INSERT INTO records (collection, content, timestamp) "
            "VALUES ('data', 'a', '2024-01-01T08:00:00Z')"
        )
        conn.commit()
        conn.close()

        db = Database(db_path, read_only=True)
        out = tmp_path / "out"
        db.export(out)  # must not raise despite missing timestamp_original
        db.close()
        assert "2024-01-01T08:00:00Z" in (out / "data.jsonl").read_text()

    def test_open_old_db_read_write_migrates_column(self, tmp_path):
        # Opening a pre-migration db read-write adds the column.
        db_path = tmp_path / "old.db"
        conn = sqlite3.connect(str(db_path))
        conn.executescript(
            "CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT, "
            "mimetype TEXT, uri TEXT, content TEXT, timestamp TEXT, "
            "metadata JSON);"
            "CREATE TABLE _schema (collection TEXT, key_path TEXT, type TEXT, "
            "count INTEGER, sample_values TEXT, description TEXT);"
            "CREATE TABLE _metadata (key TEXT PRIMARY KEY, value TEXT);"
        )
        conn.commit()
        conn.close()

        db = Database(db_path)  # read-write: _ensure_tables migrates
        cols = {r[1] for r in db.conn.execute("PRAGMA table_info(records)")}
        db.close()
        assert "timestamp_original" in cols


class TestCanonicalForm:
    """Spec section 6: one six-digit canonical form on every Python."""

    @pytest.mark.parametrize(
        "raw, canonical",
        [
            ("2024-01-01T00:00:00Z", "2024-01-01T00:00:00.000000Z"),
            ("2024-01-01T00:00:00z", "2024-01-01T00:00:00.000000Z"),
            ("2024-01-01 05:00:00+05:00", "2024-01-01T00:00:00.000000Z"),
            ("2024-01-01T00:00:00.5Z", "2024-01-01T00:00:00.500000Z"),
            ("2024-01-01T00:00:00.123456789Z", "2024-01-01T00:00:00.123456Z"),
            ("2023-12-31T23:30:00-01:00", "2024-01-01T00:30:00.000000Z"),
        ],
    )
    def test_zoned_inputs_canonicalize(self, raw, canonical):
        assert normalize_timestamp(raw) == (canonical, raw)

    def test_canonical_input_is_unchanged(self):
        assert normalize_timestamp("2024-01-01T00:00:00.000000Z") == (
            "2024-01-01T00:00:00.000000Z",
            None,
        )

    @pytest.mark.parametrize(
        "raw",
        [
            "2024-01-01T00:00:00",
            "2024-01-01",
            "20240101T000000Z",
            "2024-1-1T00:00:00Z",
            "2024-01-01T00:00Z",
            "2024-01-01T00:00:00+0500",
            "0001-01-01T00:00:00+01:00",
            # Ruling 24 (SPEC 1.1): a fraction has 1 to 9 digits.
            "2024-01-01T00:00:00.1234567890Z",
            "2024-01-01T00:00:00.123456789012+01:00",
            "nonsense",
        ],
    )
    def test_not_zoned_is_stored_as_given(self, raw):
        assert normalize_timestamp(raw) == (raw, None)

    @pytest.mark.parametrize(
        "raw",
        [
            "2024-13-01T00:00:00Z",  # month out of range
            "2024-02-30T00:00:00Z",  # no such day
            "2024-01-01T24:00:00Z",  # hour out of range
            "2024-01-01T00:00:00+24:00",  # offset out of range
            "2024-01-01T00:00:00.Z",  # empty fraction
            "2024-01-01X00:00:00Z",  # bad separator
            " 024-01-01T00:00:00Z",  # strptime would accept padding
            "2024-01-01T00:00:00 Z",
        ],
    )
    def test_invalid_zoned_shapes_are_stored_as_given(self, raw):
        assert normalize_timestamp(raw) == (raw, None)

    def test_non_ascii_digits_are_not_zoned(self):
        raw = "\u0662024-01-01T00:00:00Z"
        assert normalize_timestamp(raw) == (raw, None)

    def test_space_separated_bound(self):
        clause, params = build_time_filter(since="2024-01-01 05:00:00+05:00")
        assert params == ["2024-01-01T00:00:00.000000Z"]

    def test_until_with_zoned_value_is_inclusive(self):
        clause, params = build_time_filter(until="2024-01-01 05:00:00+05:00")
        assert "<=" in clause
        assert params == ["2024-01-01T00:00:00.000000Z"]

    def test_until_date_prefix_is_exclusive(self):
        clause, params = build_time_filter(until="2024-01-01")
        assert "<" in clause and "<=" not in clause
        assert params == ["2024-01-02"]

    def test_naive_full_timestamp_bound_passes_through(self):
        # Spec section 6: naive input keeps 0.4 behavior (compared as given).
        clause, params = build_time_filter(since="2024-06-15T10:30:00")
        assert params == ["2024-06-15T10:30:00"]
        clause, params = build_time_filter(until="2024-06-15T10:30:00")
        assert "<=" in clause
        assert params == ["2024-06-15T10:30:00"]

    def test_cli_accepts_naive_full_timestamp_bound(self, tmp_path):
        import subprocess
        import sys

        src = tmp_path / "data.jsonl"
        src.write_text(
            '{"timestamp": "2023-06-01T00:00:00Z", "content": "old"}\n'
            '{"timestamp": "2024-06-01T00:00:00Z", "content": "new"}\n'
        )
        db_path = tmp_path / "a.db"
        out = tmp_path / "out"
        for args in (
            ["convert", str(src), str(db_path)],
            ["convert", str(db_path), str(out), "--since", "2024-01-01T00:00:00"],
        ):
            r = subprocess.run(
                [sys.executable, "-m", "arkiv.cli", *args],
                capture_output=True,
                text=True,
            )
            assert r.returncode == 0, r.stderr
        assert len((out / "data.jsonl").read_text().strip().split("\n")) == 1

    def test_since_requires_year(self):
        with pytest.raises(ValueError):
            build_time_filter(since="T12:00:00")

    def test_insert_record_default_timestamp_is_canonical(self, tmp_path):
        db = Database(tmp_path / "a.db")
        db.insert_record("data", "x")
        row = db.conn.execute(
            "SELECT timestamp, timestamp_original FROM records"
        ).fetchone()
        db.close()
        assert len(row["timestamp"]) == len("2024-01-01T00:00:00.000000Z")
        assert row["timestamp"].endswith("Z")
        assert normalize_timestamp(row["timestamp"]) == (row["timestamp"], None)
        assert row["timestamp_original"] is None


def _make_old_db(path, rows):
    """A 0.4-era database: raw rows, no timestamp_form marker."""
    conn = sqlite3.connect(str(path))
    conn.executescript(
        "CREATE TABLE records (id INTEGER PRIMARY KEY, collection TEXT, "
        "mimetype TEXT, uri TEXT, content TEXT, timestamp TEXT, "
        "timestamp_original TEXT, metadata JSON);"
        "CREATE TABLE _metadata (key TEXT PRIMARY KEY, value TEXT);"
    )
    for ts, orig in rows:
        conn.execute(
            "INSERT INTO records (collection, content, timestamp, "
            "timestamp_original) VALUES ('data', 'a', ?, ?)",
            (ts, orig),
        )
    conn.commit()
    conn.close()


def _timestamps(path):
    conn = sqlite3.connect(str(path))
    rows = conn.execute(
        "SELECT timestamp, timestamp_original FROM records ORDER BY id"
    ).fetchall()
    form = conn.execute(
        "SELECT value FROM _metadata WHERE key = 'timestamp_form'"
    ).fetchall()
    conn.close()
    return rows, form


class TestMigration:
    def test_old_database_migrates_on_writable_open(self, tmp_path):
        path = tmp_path / "old.db"
        _make_old_db(
            path,
            [
                ("2024-01-01T00:00:00Z", None),
                ("2024-01-01T00:00:00Z", "2024-01-01T05:00:00+05:00"),
                ("2024-01-01T08:00:00", None),  # naive: stays as given
                (None, None),
            ],
        )
        Database(path).close()
        rows, form = _timestamps(path)
        assert rows == [
            ("2024-01-01T00:00:00.000000Z", "2024-01-01T00:00:00Z"),
            ("2024-01-01T00:00:00.000000Z", "2024-01-01T05:00:00+05:00"),
            ("2024-01-01T08:00:00", None),
            (None, None),
        ]
        assert form == [("0.3",)]
        # A second open changes nothing.
        Database(path).close()
        assert _timestamps(path) == (rows, form)

    def test_migration_is_skipped_once_marked(self, tmp_path):
        path = tmp_path / "old.db"
        _make_old_db(path, [("2024-01-01T00:00:00Z", None)])
        Database(path).close()
        conn = sqlite3.connect(str(path))
        conn.execute("UPDATE records SET timestamp = '2024-01-01T00:00:00Z'")
        conn.commit()
        conn.close()
        Database(path).close()
        assert _timestamps(path)[0][0][0] == "2024-01-01T00:00:00Z"

    def test_fresh_database_is_marked(self, tmp_path):
        path = tmp_path / "new.db"
        Database(path).close()
        assert _timestamps(path)[1] == [("0.3",)]

    def test_read_only_open_does_not_migrate(self, tmp_path):
        path = tmp_path / "old.db"
        _make_old_db(path, [("2024-01-01T00:00:00Z", None)])
        Database(path, read_only=True).close()
        rows, form = _timestamps(path)
        assert rows == [("2024-01-01T00:00:00Z", None)]
        assert form == []


def _exported_timestamps(db_path, out, **bounds):
    """Export *db_path* read-only (as `arkiv convert db dir` opens it) with
    the given since/until bounds; return the exported timestamps in order."""
    db = Database(db_path, read_only=True)
    try:
        db.export(out, **bounds)
    finally:
        db.close()
    jsonl = out / "data.jsonl"
    if not jsonl.exists():
        return []
    return [json.loads(line).get("timestamp") for line in jsonl.open()]


class TestUnmigratedFilter:
    """An unmigrated 0.4 database holds whole seconds as `...SSZ`, while
    bounds are canonical `...SS.ffffffZ`; the filter must compare the
    canonical form of each row, not the stored text (Codex review P2)."""

    def _old_db(self, tmp_path):
        path = tmp_path / "old.db"
        _make_old_db(
            path,
            [
                ("2024-01-01T07:00:00Z", None),
                ("2024-01-01T08:00:00Z", None),
                ("2024-01-01T08:00:00.500000Z", None),
                ("2024-01-01T09:00:00Z", "2024-01-01T10:00:00+01:00"),
                (None, None),
            ],
        )
        return path

    def test_inclusive_until_keeps_the_record_at_the_bound(self, tmp_path):
        got = _exported_timestamps(
            self._old_db(tmp_path), tmp_path / "out", until="2024-01-01T08:00:00Z"
        )
        assert got == ["2024-01-01T07:00:00Z", "2024-01-01T08:00:00Z", None]

    def test_fractional_since_drops_the_earlier_whole_second(self, tmp_path):
        got = _exported_timestamps(
            self._old_db(tmp_path), tmp_path / "out", since="2024-01-01T08:00:00.5Z"
        )
        assert got == [
            "2024-01-01T08:00:00.500000Z",
            "2024-01-01T10:00:00+01:00",
            None,
        ]

    def test_filter_reads_the_original_input(self, tmp_path):
        # The +01:00 row is 09:00Z; its original input is what is compared.
        got = _exported_timestamps(
            self._old_db(tmp_path),
            tmp_path / "out",
            since="2024-01-01T09:00:00Z",
            until="2024-01-01T09:00:00Z",
        )
        assert got == ["2024-01-01T10:00:00+01:00", None]

    def test_matches_the_migrated_database(self, tmp_path):
        old = self._old_db(tmp_path)
        migrated = tmp_path / "migrated.db"
        migrated.write_bytes(old.read_bytes())
        Database(migrated).close()  # writable open migrates
        bounds = {"since": "2024-01-01T08:00:00Z", "until": "2024-01-01T09:00:00Z"}
        assert _exported_timestamps(
            old, tmp_path / "a", **bounds
        ) == _exported_timestamps(migrated, tmp_path / "b", **bounds)

    def test_cli_until_on_unmigrated_database(self, tmp_path):
        old = self._old_db(tmp_path)
        out = tmp_path / "out"
        subprocess.run(
            [
                sys.executable,
                "-m",
                "arkiv.cli",
                "convert",
                str(old),
                str(out),
                "--until",
                "2024-01-01T08:00:00Z",
            ],
            check=True,
            capture_output=True,
        )
        lines = (out / "data.jsonl").read_text().splitlines()
        assert [json.loads(line).get("timestamp") for line in lines] == [
            "2024-01-01T07:00:00Z",
            "2024-01-01T08:00:00Z",
            None,
        ]


class TestTimeFilterColumn:
    def test_default_column_is_timestamp(self):
        clause, _ = build_time_filter(since="2024")
        assert clause == "(timestamp IS NULL OR timestamp >= ?)"

    def test_column_expression_is_used_on_both_sides(self):
        clause, params = build_time_filter(
            since="2024", until="2024-06", column="ts(x)"
        )
        assert clause == (
            "(ts(x) IS NULL OR ts(x) >= ?) AND (ts(x) IS NULL OR ts(x) < ?)"
        )
        assert params == ["2024", "2024-07"]
