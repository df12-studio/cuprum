"""Contracts for snapshot capture, timing causes, and snapshot reads.

Command outcomes and writes are covered in the record tests; these cover the
snapshot values themselves: the probe detail that accompanies a timing or
size, and the typed cause a snapshot read reports when it cannot be used.
"""

from __future__ import annotations

import json
import typing as typ
from pathlib import Path

import pytest

from scripts import compiler_cache_evidence as writer
from scripts import compiler_cache_probe as probe
from scripts import compiler_cache_snapshots as snapshots_reader
from tests.helpers.ci_compiler_evidence import (
    FakeSccache,
    environment,
    stats_document,
)

if typ.TYPE_CHECKING:
    import os


def _fail_scan(path: Path) -> list[os.DirEntry[str]]:
    """Fail the scan of the cache root, as an unreadable directory does."""
    if path.name == "sccache":
        message = "permission denied"
        raise OSError(message)
    return probe.directory_scan(path)


def _snapshots(
    environ: dict[str, str],
    bracket: str,
    *,
    scan: probe.Scan = probe.directory_scan,
) -> None:
    """Write one bracket's pre and post snapshots through ``scan``."""
    edge = writer.WriterEdge(scan=scan, runner=FakeSccache([stats_document()]))
    for phase in ("pre", "post"):
        writer.snapshot(
            {**environ, "EVIDENCE_BRACKET": bracket, "EVIDENCE_PHASE": phase},
            edge=edge,
        )


def test_the_probe_detail_reaches_the_bundle_and_snapshot(tmp_path: Path) -> None:
    """An unreadable size stays distinguishable from an absent one."""
    cache = tmp_path / ".cache" / "sccache"
    cache.mkdir(parents=True)
    (cache / "object").write_bytes(b"x")
    environ = environment(tmp_path)
    _snapshots(environ, "typecheck", scan=_fail_scan)
    snapshot = json.loads(
        (tmp_path / "evidence" / "snapshots" / "typecheck-pre.json").read_text(
            encoding="utf-8"
        )
    )
    assert snapshot["restore_bytes_detail"] == "unreadable", snapshot
    unreadable = writer.gather_observation(
        environ, edge=writer.WriterEdge(scan=_fail_scan)
    )
    assert unreadable.save_bytes_detail == "unreadable", unreadable
    absent_root = tmp_path / "absent"
    absent_root.mkdir()
    absent_environ = environment(absent_root)
    _snapshots(absent_environ, "typecheck")
    absent = writer.gather_observation(absent_environ)
    assert absent.save_bytes_detail == "absent", absent


def test_a_snapshot_without_counters_is_invalid_evidence(tmp_path: Path) -> None:
    """A malformed snapshot is invalid evidence, not a missing directory."""
    environ = environment(tmp_path)
    snapshots = tmp_path / "evidence" / "snapshots"
    snapshots.mkdir(parents=True)
    for phase in ("pre", "post"):
        (snapshots / f"typecheck-{phase}.json").write_text(
            json.dumps({"bracket": "typecheck", "phase": phase}), encoding="utf-8"
        )
    observed = writer.record(environ)
    assert observed.outcome == "omitted", observed
    assert "evidence directory" not in observed.warning.lower(), observed
    assert "invalid evidence" in observed.warning.lower(), observed


def _write_marks(environ: dict[str, str], marks: dict[str, str]) -> None:
    """Write the supplied timing markers for one record round."""
    directory = Path(environ["EVIDENCE_DIR"]) / "marks"
    directory.mkdir(parents=True, exist_ok=True)
    for name, value in marks.items():
        (directory / name).write_text(f"{value}\n", encoding="utf-8")


class _TimingCase(typ.NamedTuple):
    """The expected timing values and their shared detail cause."""

    restore: float | None
    save: float | None
    detail: str


@pytest.mark.parametrize(
    ("marks", "case"),
    [
        (
            {
                "restore-start": "10",
                "restore-end": "12",
                "save-start": "20",
                "save-end": "23",
            },
            _TimingCase(2.0, 3.0, "measured"),
        ),
        ({}, _TimingCase(None, None, "absent")),
        (
            {
                "restore-start": "start",
                "restore-end": "12",
                "save-start": "20",
                "save-end": "end",
            },
            _TimingCase(None, None, "unreadable"),
        ),
    ],
    ids=["measured", "absent", "unreadable"],
)
def test_timing_details_reach_the_record(
    tmp_path: Path, marks: dict[str, str], case: _TimingCase
) -> None:
    """A timing value and its cause reach the record and the snapshot."""
    environ = environment(tmp_path)
    _write_marks(environ, marks)
    _snapshots(environ, "typecheck")
    status = writer.record(environ)
    assert status.outcome == "persisted", status
    line = json.loads(
        (tmp_path / "evidence" / "records.jsonl").read_text(encoding="utf-8")
    )
    assert line["restore_seconds_detail"] == case.detail, line
    assert line["save_seconds_detail"] == case.detail, line
    if case.restore is not None:
        assert line["restore_seconds"] == pytest.approx(case.restore), line
    if case.save is not None:
        assert line["save_seconds"] == pytest.approx(case.save), line
    snapshot = json.loads(
        (tmp_path / "evidence" / "snapshots" / "typecheck-pre.json").read_text(
            encoding="utf-8"
        )
    )
    assert snapshot["restore_seconds_detail"] == case.detail, snapshot


def test_snapshot_reads_name_their_cause(tmp_path: Path) -> None:
    """Absent, unreadable, invalid, and non-object snapshots differ by type."""
    absent = snapshots_reader.read_snapshot(tmp_path / "missing.json")
    assert absent.record is None, absent
    assert absent.detail == "absent", absent

    def fail_read(_path: Path) -> str:
        """Fail the read as an unreadable file would."""
        message = "permission denied"
        raise OSError(message)

    unreadable = snapshots_reader.read_snapshot(tmp_path / "any.json", read=fail_read)
    assert unreadable.record is None, unreadable
    assert unreadable.detail == "unreadable", unreadable

    invalid = tmp_path / "invalid.json"
    invalid.write_text("not json", encoding="utf-8")
    invalid_read = snapshots_reader.read_snapshot(invalid)
    assert invalid_read.detail == "invalid-json", invalid_read

    listed = tmp_path / "list.json"
    listed.write_text("[]", encoding="utf-8")
    listed_read = snapshots_reader.read_snapshot(listed)
    assert listed_read.detail == "not-object", listed_read

    measured = tmp_path / "measured.json"
    measured.write_text('{"counters": {}}', encoding="utf-8")
    observed = snapshots_reader.read_snapshot(measured)
    assert observed.detail == "measured", observed
    assert observed.record == {"counters": {}}, observed
