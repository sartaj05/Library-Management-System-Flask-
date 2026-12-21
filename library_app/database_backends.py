"""Database connection backends used by the application database module."""

import re
import sqlite3


def is_postgresql_database(value):
    return isinstance(value, str) and value.lower().startswith(("postgresql://", "postgres://"))


class _Row(dict):
    def __init__(self, columns, values):
        super().__init__(zip(columns, values))
        self._values = tuple(values)

    def __getitem__(self, key):
        return self._values[key] if isinstance(key, int) else super().__getitem__(key)


def _translate_sql(statement):
    statement = statement.replace("BEGIN IMMEDIATE", "BEGIN")
    statement = re.sub(r"\s+COLLATE\s+NOCASE\b", "", statement, flags=re.IGNORECASE)
    statement = re.sub(r"\bINTEGER\s+PRIMARY\s+KEY\s+AUTOINCREMENT\b", "SERIAL PRIMARY KEY", statement, flags=re.IGNORECASE)
    statement = statement.replace("?", "%s")
    if re.match(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", statement, re.IGNORECASE):
        statement = re.sub(r"^\s*INSERT\s+OR\s+IGNORE\s+INTO\b", "INSERT INTO", statement, count=1, flags=re.IGNORECASE)
        statement = statement.rstrip().rstrip(";") + " ON CONFLICT DO NOTHING"
    return statement


class PostgresCursor:
    def __init__(self, connection, cursor=None, rows=None):
        self.connection = connection
        self.cursor = cursor
        self.rows = rows

    @property
    def rowcount(self):
        return len(self.rows) if self.rows is not None else self.cursor.rowcount

    @property
    def lastrowid(self):
        try:
            with self.connection.raw.cursor() as cursor:
                cursor.execute("SELECT LASTVAL()")
                return cursor.fetchone()[0]
        except Exception:
            return None

    def _convert(self, row):
        if row is None:
            return None
        columns = [column.name for column in self.cursor.description]
        return _Row(columns, row)

    def fetchone(self):
        if self.rows is not None:
            return self.rows.pop(0) if self.rows else None
        return self._convert(self.cursor.fetchone())

    def fetchall(self):
        if self.rows is not None:
            rows, self.rows = self.rows, []
            return rows
        return [self._convert(row) for row in self.cursor.fetchall()]

    def __iter__(self):
        return iter(self.fetchall())


class PostgresConnection:
    backend = "postgres"

    def __init__(self, dsn):
        try:
            import psycopg
        except ImportError as exc:
            raise RuntimeError("Install psycopg[binary] to use a PostgreSQL LIBRARY_DATABASE URL.") from exc
        self.raw = psycopg.connect(dsn)
        self.execute("CREATE TABLE IF NOT EXISTS library_schema_version (version INTEGER NOT NULL)")
        self.execute("INSERT INTO library_schema_version (version) SELECT 0 WHERE NOT EXISTS (SELECT 1 FROM library_schema_version)")
        self.commit()

    @property
    def row_factory(self):
        return None

    @row_factory.setter
    def row_factory(self, value):
        return None

    def execute(self, statement, parameters=()):
        normalized = statement.strip().lower()
        if normalized == "pragma user_version":
            row = self.raw.execute("SELECT version FROM library_schema_version LIMIT 1").fetchone()
            return PostgresCursor(self, rows=[_Row(("user_version",), (row[0],))])
        match = re.fullmatch(r"pragma user_version\s*=\s*(\d+)", normalized)
        if match:
            return PostgresCursor(self, self.raw.execute(
                "UPDATE library_schema_version SET version = %s", (int(match.group(1)),)
            ))
        try:
            cursor = self.raw.cursor()
            cursor.execute(_translate_sql(statement), parameters)
            return PostgresCursor(self, cursor)
        except Exception as exc:
            self.raw.rollback()
            if exc.__class__.__name__.endswith("IntegrityError"):
                raise sqlite3.IntegrityError(str(exc)) from exc
            raise sqlite3.DatabaseError(str(exc)) from exc

    def executemany(self, statement, parameters):
        try:
            cursor = self.raw.cursor()
            cursor.executemany(_translate_sql(statement), parameters)
            return PostgresCursor(self, cursor)
        except Exception as exc:
            self.raw.rollback()
            raise sqlite3.DatabaseError(str(exc)) from exc

    def create_function(self, *args, **kwargs):
        return None

    def commit(self):
        self.raw.commit()

    def rollback(self):
        self.raw.rollback()

    def close(self):
        self.raw.close()

    def __enter__(self):
        return self

    def __exit__(self, exc_type, exc, traceback):
        if exc_type:
            self.rollback()
        else:
            self.commit()
        self.close()


def connect_postgresql(dsn):
    return PostgresConnection(dsn)

