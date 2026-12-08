"""Cross-process contention, release, and integration tests for the lock.

Every case drives real child processes. The positive path uses handshake
signals only: a child announces the attempt, the owner releases, the child
announces acquisition. The negative control watches a bounded window for a
milestone that a working lock forbids, so a no-op lock fails the case instead
of passing on an idle directory.
"""

from __future__ import annotations

import sys
import typing as typ

import pytest

from benchmarks._artefact_lock import output_directory_lock
from cuprum.unittests._artefact_archive_support import zip_bytes
from cuprum.unittests._artefact_lock_support import (
    ChildRunner,
    assert_no_progress,
    assert_progress_order,
    payload_names,
    record_progress,
)

if typ.TYPE_CHECKING:
    import pathlib as pth


@pytest.mark.timeout(60)
def test_contender_blocks_until_the_owner_releases(tmp_path: pth.Path) -> None:
    """A contender cannot acquire while another process holds the lock."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        with output_directory_lock(output_root):
            contender = children.start("probe", output_root, progress)
            contender.expect("probe-attempting")
            assert_no_progress(contender, "probe-acquired")
            record_progress(progress, "owner-before-release")
        contender.expect("probe-acquired")
        contender.expect("probe-released")
        contender.wait()

    assert_progress_order(
        progress,
        ["probe-attempting", "owner-before-release", "probe-acquired"],
    )


@pytest.mark.timeout(60)
def test_normal_exit_releases_the_lock(tmp_path: pth.Path) -> None:
    """A child that acquires and exits normally leaves the lock available."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        owner = children.start("acquire-exit", output_root, progress)
        owner.expect("child-acquired")
        owner.expect("child-released")
        owner.wait()

        contender = children.start("probe", output_root, progress)
        contender.expect("probe-attempting")
        contender.expect("probe-acquired")
        contender.expect("probe-released")
        contender.wait()


@pytest.mark.timeout(60)
def test_exception_releases_the_lock(tmp_path: pth.Path) -> None:
    """A child that fails while holding the lock still releases it."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        owner = children.start("raise-in-lock", output_root, progress)
        owner.expect("child-locked")
        status = owner.wait()

        assert status != 0, "the failing child must exit non-zero"
        contender = children.start("probe", output_root, progress)
        contender.expect("probe-attempting")
        contender.expect("probe-acquired")
        contender.expect("probe-released")
        contender.wait()


@pytest.mark.timeout(60)
def test_owner_termination_releases_the_lock(tmp_path: pth.Path) -> None:
    """Forcible termination releases the lock through the operating system."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        holder = children.start("holder", output_root, progress)
        holder.expect("holder-locked")
        holder.process.kill()
        holder.wait()

        contender = children.start("probe", output_root, progress)
        contender.expect("probe-attempting")
        contender.expect("probe-acquired")
        contender.expect("probe-released")
        contender.wait()


@pytest.mark.timeout(60)
def test_equivalent_directory_paths_share_the_lock(tmp_path: pth.Path) -> None:
    """A path that resolves to the same root contends with the canonical path."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    equivalent = output_root / ".." / output_root.name
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        with output_directory_lock(output_root):
            contender = children.start("probe", equivalent, progress)
            contender.expect("probe-attempting")
            assert_no_progress(contender, "probe-acquired")
            record_progress(progress, "owner-before-release")
        contender.expect("probe-acquired")
        contender.expect("probe-released")
        contender.wait()

    assert_progress_order(
        progress,
        ["probe-attempting", "owner-before-release", "probe-acquired"],
    )


@pytest.mark.timeout(60)
def test_independent_directories_do_not_contend(tmp_path: pth.Path) -> None:
    """Holding one output root does not block an unrelated root."""
    held_root = tmp_path / "held"
    other_root = tmp_path / "other"
    held_root.mkdir()
    other_root.mkdir()
    progress = tmp_path / "progress.log"

    with ChildRunner() as children, output_directory_lock(held_root):
        contender = children.start("probe", other_root, progress)
        contender.expect("probe-attempting")
        contender.expect("probe-acquired")
        contender.expect("probe-released")
        contender.wait()


@pytest.mark.timeout(60)
def test_extraction_publishes_only_after_release(tmp_path: pth.Path) -> None:
    """A real extraction writes nothing until the held output lock is free."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    archive = tmp_path / "artefact.zip"
    archive.write_bytes(zip_bytes({"main-plan.json": b'{"dry_run": true}'}))
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        with output_directory_lock(output_root):
            extractor = children.start(
                "extract",
                output_root,
                progress,
                "--archive",
                archive,
            )
            extractor.expect("extract-attempting")
            assert_no_progress(extractor, "extract-done")
            assert payload_names(output_root) == [], (
                "extraction must not publish while the lock is held"
            )
        extractor.expect("extract-done")
        extractor.wait()

    assert payload_names(output_root) == ["main-plan.json"], (
        "the released extraction must publish its complete output"
    )


@pytest.mark.timeout(60)
def test_publication_moves_are_serialized(tmp_path: pth.Path) -> None:
    """An owner paused between moves blocks a contender's publication."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        owner = children.start(
            "publish-owner",
            output_root,
            progress,
            "--first",
            "first.json",
            "--second",
            "second.json",
        )
        owner.expect("owner-moved-first")
        contender = children.start(
            "publish-contender",
            output_root,
            progress,
            "--first",
            "first.json",
            "--second",
            "second.json",
        )
        contender.expect("contender-attempting")
        assert_no_progress(contender, "contender-acquired")
        owner.send("check")
        owner.expect("check-ok")
        owner.send("resume")
        owner.expect("owner-moved-second")
        owner.expect("owner-released")
        owner.wait()
        contender.expect("contender-acquired")
        contender.expect("contender-published")
        contender.expect("contender-released")
        contender.wait()

    assert (output_root / "first.json").read_text(encoding="utf-8") == (
        "contender:first.json"
    ), "the waiting contender must publish its complete replacement set"
    assert (output_root / "second.json").read_text(encoding="utf-8") == (
        "contender:second.json"
    ), "the contender must publish every file, not an interleaved subset"
    assert_progress_order(
        progress,
        [
            "owner-locked",
            "owner-moved-first",
            "contender-attempting",
            "owner-check-ok",
            "owner-moved-second",
            "owner-released",
            "contender-acquired",
            "contender-published",
        ],
    )


@pytest.mark.skipif(
    sys.platform != "win32",
    reason="Windows temp-directory independence",
)
@pytest.mark.timeout(60)
def test_windows_contention_ignores_child_temp_directories(
    tmp_path: pth.Path,
) -> None:
    """Different TEMP and TMP values do not move the Windows lock path."""
    output_root = tmp_path / "output"
    output_root.mkdir()
    temp_dir = tmp_path / "child-temp"
    other_temp = tmp_path / "other-temp"
    temp_dir.mkdir()
    other_temp.mkdir()
    progress = tmp_path / "progress.log"

    with ChildRunner() as children:
        with output_directory_lock(output_root):
            contender = children.start(
                "probe",
                output_root,
                progress,
                env={"TEMP": str(temp_dir), "TMP": str(other_temp)},
            )
            contender.expect("probe-attempting")
            assert_no_progress(contender, "probe-acquired")
            record_progress(progress, "owner-before-release")
        contender.expect("probe-acquired")
        contender.expect("probe-released")
        contender.wait()
