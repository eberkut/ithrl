"""Existing-store validation never initializes or repairs preparation inputs."""

from __future__ import annotations

import os
import sqlite3
import stat
import subprocess
import sys
from contextlib import closing
from functools import partial
from pathlib import Path
from typing import Any

import pytest

import ithrl.observations as observations
from ithrl.case.filesystem import file_identity
from ithrl.observations import (
    ObservationStore,
    ObservationStoreError,
    ObservationStoreRecoveryRequiredError,
)


def _layout(directory: Path) -> dict[str, tuple[int, bytes | str | None]]:
    result: dict[str, tuple[int, bytes | str | None]] = {}
    for path in (directory, *sorted(directory.rglob("*"))):
        mode = path.lstat().st_mode
        content = (
            str(path.readlink())
            if stat.S_ISLNK(mode)
            else path.read_bytes()
            if stat.S_ISREG(mode)
            else None
        )
        result[str(path.relative_to(directory))] = (mode, content)
    return result


@pytest.mark.parametrize("collision", ["existing", "at-open", "after-path-check"])
def test_exclusive_store_initialization_never_opens_or_modifies_an_existing_file(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    collision: str,
) -> None:
    path = tmp_path / "observations.sqlite3"

    def competing_file() -> None:
        path.write_bytes(b"FOREIGN_PRIVATE_DATABASE")
        path.chmod(0o640)

    if collision == "at-open":
        original_open = os.open

        def create_race(target: Any, flags: int, mode: int, **kwargs: Any) -> int:
            if Path(target) == path:
                competing_file()
            return original_open(target, flags, mode, **kwargs)

        monkeypatch.setattr(os, "open", create_race)
    elif collision == "after-path-check":
        is_symlink = Path.is_symlink

        def create_after_check(target: Path) -> bool:
            if target == path:
                competing_file()
            return is_symlink(target)

        monkeypatch.setattr(Path, "is_symlink", create_after_check)
    else:
        competing_file()

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        pytest.fail("exclusive initialization opened an existing SQLite file")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    with pytest.raises(ObservationStoreError, match="database already exists"):
        ObservationStore(path).initialize(require_new=True)
    assert path.read_bytes() == b"FOREIGN_PRIVATE_DATABASE"
    if os.name == "posix":
        assert stat.S_IMODE(path.stat().st_mode) == 0o640


def test_nonexclusive_initialization_preserves_store_created_at_open(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path = tmp_path / "observations.sqlite3"
    original_open = os.open
    competing_store: list[tuple[tuple[int, int], bytes]] = []

    def competing_open(target: Any, flags: int, mode: int, **kwargs: Any) -> int:
        if target == path and flags & os.O_EXCL:
            assert mode == 0o600
            monkeypatch.setattr(os, "open", original_open)
            ObservationStore(path).initialize(require_new=True)
            competing_store.append((file_identity(path.stat()), path.read_bytes()))
        return original_open(target, flags, mode, **kwargs)

    monkeypatch.setattr(os, "open", competing_open)
    store = ObservationStore(path)
    store.initialize(require_new=False)
    store.validate_existing()
    assert competing_store == [(file_identity(path.stat()), path.read_bytes())]


def test_existing_store_validation_reads_schema_without_writes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    before = _layout(tmp_path)
    connect = sqlite3.connect
    statements: list[str] = []
    opened: list[tuple[str, bool]] = []

    def read_connection(database: str, **kwargs: Any):
        connection = connect(database, **kwargs)
        if database != ":memory:":
            opened.append((database, kwargs.get("uri", False)))
            connection.set_trace_callback(statements.append)
        return connection

    def unexpected_mutation(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("existing-store validation must not initialize or chmod")

    monkeypatch.setattr(observations.sqlite3, "connect", read_connection)
    monkeypatch.setattr(store, "initialize", unexpected_mutation)
    monkeypatch.setattr(Path, "chmod", unexpected_mutation)
    assert store.validate_existing() is None

    assert opened == [(store.path.absolute().as_uri() + "?mode=ro", True)]
    assert all(sql.lstrip().startswith(("BEGIN", "SELECT", "PRAGMA")) for sql in statements)
    assert _layout(tmp_path) == before


@pytest.mark.parametrize("dangling", [False, True])
def test_existing_store_rejects_a_relative_database_symlink_without_following_it(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, dangling: bool
) -> None:
    target = tmp_path / "target.sqlite3"
    if not dangling:
        ObservationStore(target).initialize()
    linked = tmp_path / "linked.sqlite3"
    linked.symlink_to(target)
    before = _layout(tmp_path)
    monkeypatch.chdir(tmp_path)
    with pytest.raises(ObservationStoreError) as error:
        ObservationStore(Path(linked.name)).validate_existing()
    assert str(error.value) == f"observation database path contains a symbolic link: {linked}"
    assert _layout(tmp_path) == before


@pytest.mark.parametrize(
    "kind",
    ["missing", "missing-parent", "empty", "non-database", "corrupt-sqlite", "foreign-schema"],
)
def test_invalid_existing_store_is_refused_without_creating_or_modifying_files(
    tmp_path: Path, kind: str
) -> None:
    path = tmp_path / "observations.sqlite3"
    if kind == "missing-parent":
        path = tmp_path / "missing" / path.name
    elif kind == "empty":
        path.touch(mode=0o600)
    elif kind == "non-database":
        path.write_bytes(b"private non-database content")
        path.chmod(0o600)
    elif kind == "foreign-schema":
        with closing(sqlite3.connect(path)) as connection:
            connection.execute("CREATE TABLE foreign_data (value TEXT)")
        path.chmod(0o600)
    elif kind == "corrupt-sqlite":
        ObservationStore(path).initialize()
        data = bytearray(path.read_bytes())
        data[100] = 255  # Invalid first-page b-tree type, retaining a SQLite header.
        path.write_bytes(data)
    before = _layout(tmp_path)

    with pytest.raises(ObservationStoreError):
        ObservationStore(path).validate_existing()

    assert _layout(tmp_path) == before


@pytest.mark.skipif(os.name != "posix", reason="POSIX private-mode and ownership contract")
@pytest.mark.parametrize("leaf", ["", "-journal", "-wal", "-shm", ".sampling.lock"])
@pytest.mark.parametrize("fault", ["public", "hardlink", "symlink", "foreign-owner"])
def test_existing_store_refuses_unsafe_main_and_lifecycle_leaves(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, leaf: str, fault: str
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    path = store.path.with_name(store.path.name + leaf)
    if leaf:
        path.touch(mode=0o600)
    if fault == "public":
        path.chmod(0o644)
    elif fault == "hardlink":
        os.link(path, tmp_path / "alias")
    elif fault == "symlink":
        target = tmp_path / "private-target"
        path.rename(target)
        path.symlink_to(target)
    elif fault == "foreign-owner":
        lstat = Path.lstat

        def foreign_metadata(self: Path, **kwargs: Any):
            metadata = lstat(self, **kwargs)
            if self == path:
                fields = list(metadata)
                fields[4] = os.geteuid() + 1
                return os.stat_result(fields)
            return metadata

        monkeypatch.setattr(Path, "lstat", foreign_metadata)
    before = _layout(tmp_path)

    with pytest.raises(ObservationStoreError):
        store.validate_existing()

    assert _layout(tmp_path) == before


def test_existing_store_refuses_symlinked_controlling_directory(tmp_path: Path) -> None:
    directory = tmp_path / "private"
    store = ObservationStore(directory / "observations.sqlite3")
    store.initialize()
    alias = tmp_path / "alias"
    alias.symlink_to(directory, target_is_directory=True)
    before = _layout(tmp_path)

    with pytest.raises(ObservationStoreError):
        ObservationStore(alias / store.path.name).validate_existing()

    assert _layout(tmp_path) == before


@pytest.mark.skipif(os.name != "posix", reason="POSIX directory-control contract")
def test_existing_store_refuses_publicly_writable_controlling_directory(tmp_path: Path) -> None:
    directory = tmp_path / "shared"
    store = ObservationStore(directory / "observations.sqlite3")
    store.initialize()
    directory.chmod(0o777)
    before = _layout(tmp_path)

    with pytest.raises(ObservationStoreError):
        store.validate_existing()

    assert _layout(tmp_path) == before


def test_existing_store_refuses_wal_without_opening_or_changing_its_files(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    with closing(sqlite3.connect(store.path)) as writer:
        assert writer.execute("PRAGMA journal_mode=WAL").fetchone() == ("wal",)
        writer.execute("INSERT INTO ithrl_metadata VALUES ('private-extra', 'wal-only')")
        writer.commit()
        for leaf in (
            store.path,
            store.path.with_name(store.path.name + "-wal"),
            store.path.with_name(store.path.name + "-shm"),
        ):
            leaf.chmod(0o600)
        before = _layout(tmp_path)

        def unexpected_sqlite(*_args: Any, **_kwargs: Any) -> None:
            raise AssertionError("WAL must be refused before SQLite opens")

        monkeypatch.setattr(observations.sqlite3, "connect", unexpected_sqlite)
        with pytest.raises(ObservationStoreError, match="rollback-journal"):
            store.validate_existing()
        assert _layout(tmp_path) == before


def _hot_store(tmp_path: Path) -> tuple[ObservationStore, tuple[int, int]]:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    with closing(sqlite3.connect(store.path)) as connection:
        connection.executemany(
            "INSERT INTO ithrl_metadata (key, value) VALUES (?, ?)",
            ((f"fixture-{index}", "A" * 2048) for index in range(200)),
        )
        connection.commit()
    identity = file_identity(store.path.lstat())
    source = """\
import os
import sqlite3
import sys

connection = sqlite3.connect(sys.argv[1])
connection.execute('PRAGMA cache_size=1')
connection.execute('BEGIN IMMEDIATE')
connection.execute("UPDATE ithrl_metadata SET value = 'B' || value WHERE key != 'schema_version'")
os._exit(0)
"""
    subprocess.run(  # noqa: S603 - fixed interpreter, fixture script and private fixture path.
        [sys.executable, "-c", source, str(store.path)],
        check=True,
        capture_output=True,
        timeout=10,
    )
    return store, identity


def test_hot_journal_pure_validation_preserves_inputs_and_bound_recovery_restores_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store, identity = _hot_store(tmp_path)
    journal = store.path.with_name(store.path.name + "-journal")
    assert journal.stat().st_size > 512
    before = _layout(tmp_path)
    with pytest.raises(ObservationStoreRecoveryRequiredError, match="rollback recovery"):
        store.validate_existing()
    assert _layout(tmp_path) == before

    def unexpected_mutation(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("bound recovery must not initialize or chmod")

    monkeypatch.setattr(store, "initialize", unexpected_mutation)
    monkeypatch.setattr(Path, "chmod", unexpected_mutation)
    store.recover_existing(expected_identity=identity)

    assert not journal.exists()
    assert file_identity(store.path.lstat()) == identity
    assert store.path.stat().st_mode & 0o777 == 0o600
    assert store.validate_existing() is None
    with closing(sqlite3.connect(store.path.absolute().as_uri() + "?mode=ro", uri=True)) as reader:
        assert reader.execute(
            "SELECT COUNT(*) FROM ithrl_metadata WHERE key LIKE 'fixture-%' AND value = ?",
            ("A" * 2048,),
        ).fetchone() == (200,)


@pytest.mark.parametrize(
    "kind", ["missing", "empty", "foreign-schema", "public", "hardlink", "symlink", "swapped"]
)
def test_bound_recovery_refuses_invalid_or_replaced_store_without_mutation(
    tmp_path: Path, kind: str
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    identity = file_identity(store.path.lstat())
    if kind == "missing":
        store.path.unlink()
    elif kind == "empty":
        store.path.write_bytes(b"")
    elif kind == "foreign-schema":
        with closing(sqlite3.connect(store.path)) as connection:
            connection.execute("CREATE TABLE foreign_data (value TEXT)")
    elif kind == "public":
        store.path.chmod(0o644)
    elif kind == "hardlink":
        os.link(store.path, tmp_path / "alias")
    elif kind == "symlink":
        target = tmp_path / "target.sqlite3"
        store.path.rename(target)
        store.path.symlink_to(target)
    elif kind == "swapped":
        other = ObservationStore(tmp_path / "other.sqlite3")
        other.initialize()
        other.path.replace(store.path)
    before = _layout(tmp_path)

    with pytest.raises(ObservationStoreError):
        store.recover_existing(expected_identity=identity)

    assert _layout(tmp_path) == before


def test_bound_recovery_refuses_hot_journal_with_foreign_physical_identity(tmp_path: Path) -> None:
    store, (device, inode) = _hot_store(tmp_path)
    before = _layout(tmp_path)

    with pytest.raises(ObservationStoreError, match="identity differs"):
        store.recover_existing(expected_identity=(device, inode + 1))

    assert _layout(tmp_path) == before


def test_unrelated_sqlite_failure_never_authorizes_writable_recovery(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    identity = file_identity(store.path.lstat())
    before = _layout(tmp_path)
    opened: list[str] = []

    def fail_connection(database: str, **_kwargs: Any):
        opened.append(database)
        error = sqlite3.OperationalError("content-safe synthetic read failure")
        error.sqlite_errorcode = sqlite3.SQLITE_READONLY
        raise error

    monkeypatch.setattr(observations.sqlite3, "connect", fail_connection)
    with pytest.raises(ObservationStoreError) as caught:
        store.recover_existing(expected_identity=identity)

    assert not isinstance(caught.value, ObservationStoreRecoveryRequiredError)
    assert opened == [store.path.absolute().as_uri() + "?mode=ro"]
    assert _layout(tmp_path) == before


def test_bound_recovery_of_healthy_store_is_read_only_noop(tmp_path: Path) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    before = _layout(tmp_path)

    store.recover_existing(expected_identity=file_identity(store.path.lstat()))

    assert _layout(tmp_path) == before


def _reference_read(store: ObservationStore, operation: str) -> object:
    from ithrl.observations import ObservationArm, ObservationIdentity, ObservationRole

    if operation == "get":
        return store.get("missing-reference")
    if operation == "get_many":
        return store.get_many(())
    if operation == "get_attempt":
        return store.get_attempt(
            ObservationIdentity(
                case_digest="case",
                experiment_digest="experiment",
                runner_fingerprint="runner",
                execution_plan_digest="plan",
                target_digest="target",
                algorithm_digest="algorithm",
            ),
            candidate_digest="candidate",
            role=ObservationRole.CALIBRATION,
            arm=ObservationArm.BASELINE,
            attempt=1,
        )
    with store.acquire_sampling_lock(recover=False):
        return None


@pytest.mark.parametrize("operation", ["get", "get_many", "get_attempt", "sampling_lock"])
def test_authoritative_reads_refuse_hot_journal_without_recovery_or_permission_repair(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    store, _ = _hot_store(tmp_path)
    # Keep the existing private lock in the snapshot too; acquiring it may not
    # modify the database or journal and grants no rollback-recovery authority.
    store.path.with_name(store.path.name + ".sampling.lock").touch(mode=0o600)
    before = _layout(tmp_path)

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("reference reads must not initialize, recover or chmod")

    monkeypatch.setattr(store, "initialize", forbidden)
    monkeypatch.setattr(store, "recover_existing", forbidden)
    monkeypatch.setattr(Path, "chmod", forbidden)
    with pytest.raises(ObservationStoreError):
        _reference_read(store, operation)
    assert _layout(tmp_path) == before


@pytest.mark.parametrize("operation", ["get", "get_many", "get_attempt"])
def test_authoritative_reference_reads_use_one_read_only_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    before = _layout(tmp_path)
    connect = sqlite3.connect
    opened: list[tuple[str, bool]] = []
    statements: list[str] = []

    def traced(database: str, **kwargs: Any):
        connection = connect(database, **kwargs)
        if database != ":memory:":
            opened.append((database, kwargs.get("uri", False)))
            connection.set_trace_callback(statements.append)
        return connection

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("reference resolution must not initialize or chmod")

    monkeypatch.setattr(observations.sqlite3, "connect", traced)
    monkeypatch.setattr(store, "initialize", forbidden)
    monkeypatch.setattr(Path, "chmod", forbidden)
    result = _reference_read(store, operation)
    assert result == (() if operation == "get_many" else None)
    assert opened == [(store.path.absolute().as_uri() + "?mode=ro", True)]
    assert statements.count("BEGIN") == 1
    assert all(sql.lstrip().startswith(("BEGIN", "SELECT", "PRAGMA")) for sql in statements)
    assert _layout(tmp_path) == before


@pytest.mark.parametrize("operation", ["get", "get_many", "get_attempt", "sampling_lock"])
def test_missing_reference_store_is_never_created(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str
) -> None:
    store = ObservationStore(tmp_path / "absent" / "observations.sqlite3")
    before = _layout(tmp_path)

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("missing reference storage must not initialize or open SQLite")

    monkeypatch.setattr(store, "initialize", forbidden)
    monkeypatch.setattr(sqlite3, "connect", forbidden)
    with pytest.raises(ObservationStoreError):
        _reference_read(store, operation)
    assert _layout(tmp_path) == before


@pytest.mark.skipif(os.name != "posix", reason="POSIX private-mode contract")
@pytest.mark.parametrize("operation", ["get", "get_many", "get_attempt", "sampling_lock"])
@pytest.mark.parametrize("leaf", ["", ".sampling.lock"])
def test_reference_reads_refuse_public_leaves_before_sqlite_or_lock_mutation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, leaf: str
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    path = store.path.with_name(store.path.name + leaf)
    if leaf:
        path.write_bytes(b"PRIVATE_LOCK_CONTENT")
    path.chmod(0o644)
    before = _layout(tmp_path)

    def forbidden(*_args: Any, **_kwargs: Any) -> None:
        raise AssertionError("unsafe storage must be refused before SQLite opens")

    monkeypatch.setattr(sqlite3, "connect", forbidden)
    with pytest.raises(ObservationStoreError):
        _reference_read(store, operation)
    assert _layout(tmp_path) == before


def test_sampling_lock_owns_store_before_read_only_schema_validation(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from filelock import Timeout

    from ithrl.path_safety import private_file_lock

    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    competitor = private_file_lock(store.path.with_name(store.path.name + ".sampling.lock"))
    validate = store.validate_existing
    validated: list[bool] = []

    def validate_while_owned(*, strict_layout: bool = True) -> None:
        with pytest.raises(Timeout):
            competitor.acquire()
        validated.append(True)
        validate(strict_layout=strict_layout)

    monkeypatch.setattr(store, "validate_existing", validate_while_owned)
    with store.acquire_sampling_lock(recover=False):
        assert validated == [True]
    with competitor:
        assert competitor.is_locked


def test_legacy_sampling_lock_recovers_hot_journal_only_while_owned(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from filelock import Timeout

    from ithrl.path_safety import private_file_lock

    store, identity = _hot_store(tmp_path)
    journal = store.path.with_name(store.path.name + "-journal")
    competitor = private_file_lock(store.path.with_name(store.path.name + ".sampling.lock"))
    initialize = store.initialize
    initialized: list[bool] = []

    def initialize_while_owned() -> None:
        with pytest.raises(Timeout):
            competitor.acquire()
        assert journal.exists()
        initialized.append(True)
        initialize()

    monkeypatch.setattr(store, "initialize", initialize_while_owned)
    with store.acquire_sampling_lock():
        assert initialized == [True]
        assert not journal.exists()
        assert file_identity(store.path.lstat()) == identity
    with competitor:
        assert competitor.is_locked
    with closing(sqlite3.connect(store.path.absolute().as_uri() + "?mode=ro", uri=True)) as reader:
        assert reader.execute(
            "SELECT COUNT(*) FROM ithrl_metadata WHERE key LIKE 'fixture-%' AND value = ?",
            ("A" * 2048,),
        ).fetchone() == (200,)


@pytest.mark.parametrize("operation", ["validate", "snapshot"])
@pytest.mark.parametrize("interleave", ["initialize", "private-journal"])
@pytest.mark.skipif(os.name != "posix", reason="POSIX chmod updates the strict physical snapshot")
def test_strict_exports_reject_benign_physical_changes_after_the_transaction(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    operation: str,
    interleave: str,
) -> None:
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    before = store.path.read_bytes()
    read_layout = store._rollback_read_layout
    reads = 0

    def post_read_layout() -> dict[Path, tuple[int, ...]]:
        nonlocal reads
        reads += 1
        if reads == 2:
            if interleave == "initialize":
                store.initialize()
            else:
                store.path.with_name(store.path.name + "-journal").touch(mode=0o600)
        return read_layout()

    monkeypatch.setattr(store, "_rollback_read_layout", post_read_layout)
    read = (
        store.validate_existing
        if operation == "validate"
        else partial(store.read_snapshot, case_digest="case", experiment_digest="experiment")
    )
    with pytest.raises(ObservationStoreError, match="changed during read"):
        read()
    assert reads == 2
    assert store.path.read_bytes() == before


@pytest.mark.parametrize("operation", ["get", "get_many", "get_attempt"])
@pytest.mark.parametrize("fault", ["replaced", "public", "wal-header", "public-journal", "missing"])
def test_reference_queries_recheck_identity_and_safety_after_the_transaction(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, operation: str, fault: str
) -> None:
    if os.name != "posix" and fault in {"public", "public-journal"}:
        pytest.skip("POSIX private-mode contract")
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    replacement = ObservationStore(tmp_path / "replacement.sqlite3")
    if fault == "replaced":
        replacement.initialize()
    read_layout = store._rollback_read_layout
    reads = 0

    def post_read_layout() -> dict[Path, tuple[int, ...]]:
        nonlocal reads
        reads += 1
        if reads == 2:
            if fault == "replaced":
                replacement.path.replace(store.path)
            elif fault == "public":
                store.path.chmod(0o644)
            elif fault == "wal-header":
                data = bytearray(store.path.read_bytes())
                data[18:20] = b"\x02\x02"
                store.path.write_bytes(data)
            elif fault == "public-journal":
                journal = store.path.with_name(store.path.name + "-journal")
                journal.touch(mode=0o644)
                journal.chmod(0o644)
            else:
                store.path.unlink()
        return read_layout()

    monkeypatch.setattr(store, "_rollback_read_layout", post_read_layout)
    with pytest.raises(ObservationStoreError):
        _reference_read(store, operation)
    assert reads == 2


@pytest.mark.parametrize("fault", ["moved-database", "unsafe-parent"])
def test_sampling_lock_normalizes_prelock_metadata_races_without_creating_a_lock(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, fault: str
) -> None:
    if os.name != "posix" and fault == "unsafe-parent":
        pytest.skip("POSIX controlling-directory contract")
    store = ObservationStore(tmp_path / "observations.sqlite3")
    store.initialize()
    before = store.path.read_bytes()
    mode = stat.S_IMODE(store.path.stat().st_mode)
    parent_mode = stat.S_IMODE(tmp_path.stat().st_mode)
    moved = tmp_path / "moved.sqlite3"
    read_layout = store._existing_read_layout

    def unavailable_layout() -> dict[Path, tuple[int, ...]]:
        if fault == "moved-database":
            store.path.rename(moved)
        else:
            tmp_path.chmod(0o777)
        return read_layout()

    monkeypatch.setattr(store, "_existing_read_layout", unavailable_layout)
    try:
        with (
            pytest.raises(ObservationStoreError, match="unavailable or unsafe") as caught,
            store.acquire_sampling_lock(recover=False),
        ):
            pytest.fail("unavailable storage was locked")
    finally:
        tmp_path.chmod(parent_mode)
    assert str(tmp_path) not in str(caught.value)
    protected = moved if fault == "moved-database" else store.path
    assert protected.read_bytes() == before
    assert stat.S_IMODE(protected.stat().st_mode) == mode
    assert not store.path.with_name(store.path.name + ".sampling.lock").exists()
