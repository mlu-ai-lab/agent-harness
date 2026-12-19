"""DuckDB behind the query port (A4, ADR 0114)."""

import json
import math
import re
from base64 import b64encode
from datetime import UTC, date, datetime, time
from decimal import Decimal
from hashlib import file_digest, sha256
from pathlib import Path
from threading import RLock, Timer
from time import monotonic
from typing import Any

from pydantic import JsonValue

from contract.data import QueryEngine, QueryResult
from contract.extras import extra_imports

with extra_imports("data"):
    import duckdb

_SELECT = re.compile(rb"(?:SELECT|WITH)\b", re.IGNORECASE)
_READERS = {".csv": "read_csv", ".parquet": "read_parquet"}


def _identifier(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def _without_location(node: dict) -> dict:
    node.pop("query_location", None)
    return node


def _json_cell(value: Any) -> JsonValue:
    if isinstance(value, Decimal):
        value = float(value)
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, bytes):
        return b64encode(value).decode("ascii")
    if isinstance(value, (list, tuple)):
        return [_json_cell(item) for item in value]
    if isinstance(value, dict):
        return {str(key): _json_cell(item) for key, item in value.items()}
    if isinstance(value, (date, time)):
        return value.isoformat()
    if value is None or isinstance(value, (str, int, float)):
        return value
    return str(value)


class DuckDBEngine(QueryEngine):
    """A lazy, in-memory snapshot of the configured CSV and Parquet files."""

    def __init__(self, folder: Path):
        self._folder = Path(folder)
        self._lock = RLock()
        self._connection: duckdb.DuckDBPyConnection | None = None
        self._views_by_table: dict[str, str] = {}
        self._data_hash = b""

    @property
    def connection(self) -> duckdb.DuckDBPyConnection:
        with self._lock:
            if self._connection is None:
                self._connection = self._open()
            else:
                # A failed or interrupted statement can abort the transaction.
                self._connection.rollback()
            self._connection.execute("BEGIN TRANSACTION READ ONLY")
            return self._connection

    def _open(self) -> duckdb.DuckDBPyConnection:
        connection = duckdb.connect(
            config={
                "autoload_known_extensions": "false",
                "autoinstall_known_extensions": "false",
                "allow_unsigned_extensions": "false",
                "allow_persistent_secrets": "false",
                "python_enable_replacements": "false",
                "temp_directory": "",
                "threads": "2",
            }
        )
        try:
            names: set[str] = set()
            views_by_table: dict[str, str] = {}
            digest = sha256()
            connection.execute("CREATE SCHEMA source_data")
            for path in sorted(self._folder.resolve().iterdir()):
                reader = _READERS.get(path.suffix.lower())
                if reader is None or path.is_symlink() or not path.is_file():
                    continue
                name = path.stem
                key = _catalog_key(name)
                if key in names:
                    raise ValueError(f"Data files have the same view name: {name!r}")
                view = _identifier(name)
                table = f"source_data.file_{len(names)}"
                with path.open("rb") as stream:
                    content_hash = file_digest(stream, "sha256").digest()
                digest.update(path.name.encode() + b"\0" + content_hash)
                connection.execute(
                    f"CREATE TABLE {table} AS SELECT * FROM {reader}(?)",
                    [str(path)],
                )
                connection.execute(f"CREATE VIEW main.{view} AS SELECT * FROM {table}")
                names.add(key)
                views_by_table[f"memory.{table}"] = name
            # With no allowed paths, even the input files cannot be read or
            # replaced by SQL. Disabling external access also blocks extensions.
            connection.execute("SET enable_external_access = false")
            connection.execute("SET explain_output = 'all'")
            connection.execute("SET lock_configuration = true")
        except BaseException:
            connection.close()
            raise
        self._views_by_table = views_by_table
        self._data_hash = digest.digest()
        return connection

    def tables(self) -> list[str]:
        with self._lock:
            if self._connection is None:
                _ = self.connection
            return list(self._views_by_table.values())

    def query(self, sql: str, *, max_rows: int, timeout_s: float) -> QueryResult:
        if max_rows < 1 or not math.isfinite(timeout_s) or timeout_s <= 0:
            raise ValueError("max_rows and timeout_s must be positive and finite")
        deadline = monotonic() + timeout_s
        if not self._lock.acquire(timeout=timeout_s):
            raise TimeoutError("SQL query timed out")
        try:
            # Opening the trusted snapshot is separate from executing model SQL.
            connection = self.connection
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise TimeoutError("SQL query timed out")
            timer = Timer(remaining, connection.interrupt)
            timer.start()
            try:
                result = self._query(connection, sql, max_rows, deadline)
            except duckdb.InterruptException as exc:
                raise TimeoutError("SQL query timed out") from exc
            except (
                duckdb.BinderException,
                duckdb.CatalogException,
                duckdb.InvalidInputException,
                duckdb.ParserException,
                duckdb.PermissionException,
                duckdb.ConversionException,
            ) as exc:
                raise ValueError(str(exc)) from exc
            finally:
                timer.cancel()
                timer.join()
            if monotonic() >= deadline:
                raise TimeoutError("SQL query timed out")
            return result
        finally:
            self._lock.release()

    def _query(
        self,
        connection: duckdb.DuckDBPyConnection,
        sql: str,
        max_rows: int,
        deadline: float,
    ) -> QueryResult:
        tokens = duckdb.tokenize(sql)
        if not tokens or not _SELECT.match(sql.encode(), tokens[0][0]):
            raise ValueError("SQL must be a single SELECT")
        statements = connection.extract_statements(sql)
        if len(statements) != 1 or statements[0].type != duckdb.StatementType.SELECT:
            raise ValueError("SQL must be a single SELECT")
        serialized = connection.execute(
            "SELECT json_serialize_sql(?)", [sql]
        ).fetchone()
        assert serialized is not None
        syntax = json.loads(serialized[0], object_hook=_without_location)
        if syntax["error"]:
            raise ValueError(syntax["error_message"])
        normalised = json.dumps(syntax["statements"], separators=(",", ":")).encode()
        # Bind joins, CTEs and qualified names against the real catalog. Use
        # the logical plan so an optimized-away scan still cites its source.
        plans = dict(connection.execute("EXPLAIN (FORMAT JSON) " + sql).fetchall())
        nodes = json.loads(plans["logical_plan"])
        tables = set()
        while nodes:
            node = nodes.pop()
            table = node["extra_info"].get("Table")
            if node["name"] == "SEQ_SCAN" and table in self._views_by_table:
                tables.add(self._views_by_table[table])
            nodes.extend(node["children"])
        if monotonic() >= deadline:
            raise TimeoutError("SQL query timed out")

        at = datetime.now(UTC).isoformat()
        cursor = connection.execute(statements[0])
        columns = [column[0] for column in cursor.description]
        rows: list[list[JsonValue]] = []
        row_count = 0
        while batch := cursor.fetchmany(2048):
            row_count += len(batch)
            rows.extend(
                [_json_cell(cell) for cell in row]
                for row in batch[: max_rows - len(rows)]
            )
            if monotonic() >= deadline:
                raise TimeoutError("SQL query timed out")
        return QueryResult(
            query_id=sha256(self._data_hash + normalised).hexdigest()[:16],
            tables=sorted(tables),
            at=at,
            columns=columns,
            rows=rows,
            row_count=row_count,
            truncated=row_count > len(rows),
        )


def _catalog_key(name: str) -> str:
    # DuckDB identifiers are case-insensitive for ASCII, including quoted names.
    return name.translate(
        str.maketrans("ABCDEFGHIJKLMNOPQRSTUVWXYZ", "abcdefghijklmnopqrstuvwxyz")
    )
