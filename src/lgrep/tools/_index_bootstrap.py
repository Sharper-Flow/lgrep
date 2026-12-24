"""First-use index bootstrap for the symbol query tools.

search_symbols, get_symbols, and search_references answer an
unindexed checkout with "Repository not indexed", which forces the caller
to run lgrep_index_symbols_folder first. Local git checkouts now build
their own index on the first query instead (``ensure_symbol_index``):

- The index is built under the checkout's own resolved-path key, so
  results always come from this checkout's files.
- When the queried path is itself a checkout root and another checkout
  root sharing the same git common directory (a linked worktree of the
  same repository) already has an index, the newest such root index seeds
  an in-memory incremental refresh that re-parses only files whose content
  hash differs. Nothing is stored under this checkout's key until the
  refresh publishes an index naming this checkout. Seeds are root-to-root
  only: index file sets are relative to the indexed path, so a subdirectory
  index shares no scope with a root checkout.
- The checkout's writer lock covers the recheck, seed, build and
  publication, so concurrent first queries share one build.
- Otherwise the first query runs a full index. A query against a
  subdirectory of a checkout keeps the "not indexed" error contract.

When a new index is created, indexes whose repo_path no longer exists on
disk are deleted. Deletion reuses ``prune_symbols`` (reason
``repo_path_enoent`` — grace-exempt, ``github:`` keys skipped) rather
than adding a second pruning mechanism.
"""

from __future__ import annotations

import subprocess
from pathlib import Path
from typing import TYPE_CHECKING

import structlog

from lgrep.storage.index_store import IndexStore, _version_tuple, normalize_repo_key

if TYPE_CHECKING:
    import threading

log = structlog.get_logger()

# Matches the git invocation timeout in storage._chunk_store.canonical_repo_key.
_GIT_TIMEOUT_S = 2.0


def git_common_dir(repo_path: Path) -> str | None:
    """Return the absolute git common dir for *repo_path*, or None.

    Linked worktrees of one repository share a common dir (the trunk's
    ``.git``), so two checkouts are siblings iff this value matches.
    ``--path-format=absolute`` requires Git >= 2.30 (January 2021); an
    older git, a missing git binary, or a non-checkout path returns None
    and the caller keeps the "not indexed" error contract.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--git-common-dir"],
            cwd=str(repo_path),
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return None
    if result.returncode != 0:
        return None
    return result.stdout.strip() or None


def _is_checkout_root(path: Path) -> bool:
    """Return True when *path* is itself a working-tree root.

    ``git rev-parse --show-toplevel`` answers the top-level directory of
    the working tree containing *path* and errors when there is none, so
    comparing it with *path* identifies checkout roots; a subdirectory of
    a checkout is not itself a checkout.
    """
    try:
        result = subprocess.run(
            ["git", "rev-parse", "--path-format=absolute", "--show-toplevel"],
            cwd=str(path),
            capture_output=True,
            text=True,
            timeout=_GIT_TIMEOUT_S,
        )
    except (subprocess.TimeoutExpired, FileNotFoundError, OSError):
        return False
    if result.returncode != 0:
        return False
    return Path(result.stdout.strip()) == path


def _newest_sibling_index(store: IndexStore, common_dir: str, target: str) -> str | None:
    """Return the repo path of *target*'s freshest indexed sibling checkout root.

    Candidates come from the store's sidecars; a candidate must be a live
    local directory whose common dir matches and which is itself a
    checkout root. Index file sets are relative to the indexed path, so a
    subdirectory index shares no file scope with a root checkout and can
    never seed one. *target* is not its own sibling: a stored body that
    failed to load still lists it. Gone directories cannot produce a common
    dir (git needs a cwd), so they drop out here and are pruned by the
    create-time sweep instead.
    """
    newest: tuple[str, float] | None = None
    for candidate in store.list_repos():
        if candidate.startswith("github:") or candidate == target:
            continue
        candidate_path = Path(candidate)
        try:
            if not candidate_path.is_dir():
                continue
        except OSError:
            continue
        if not _is_checkout_root(candidate_path):
            continue
        if git_common_dir(candidate_path) != common_dir:
            continue
        indexed_at = store.last_indexed_at(candidate)
        if indexed_at is None:
            continue
        if newest is None or indexed_at > newest[1]:
            newest = (candidate, indexed_at)
    return newest[0] if newest else None


def ensure_symbol_index(
    repo_path: str,
    storage_dir: Path | str | None = None,
    *,
    deadline: float | None = None,
    cancel_event: threading.Event | None = None,
) -> bool:
    """Build an index for an unindexed local git checkout on first use.

    A query against a checkout root seeds from the newest indexed sibling
    checkout root when one exists, then refreshes incrementally; otherwise
    it runs a full index. A query against a subdirectory of a checkout
    does not bootstrap: no seed can share its scope, so the "not indexed"
    error contract stands. Returns True when an index now exists for the
    checkout. A rejected path returns False and the caller keeps the "not
    indexed" error; an exception during the build propagates and publishes
    nothing. Non-git folders and ``github:`` keys are out of scope.

    At ``deadline`` (``time.monotonic()``) the build publishes the rows it
    verified in this checkout as a truncated index.
    """
    if repo_path.startswith("github:"):
        return False
    try:
        resolved = Path(repo_path).resolve()
    except OSError:
        return False
    if not resolved.is_dir():
        return False

    common_dir = git_common_dir(resolved)
    if common_dir is None:
        return False
    if not _is_checkout_root(resolved):
        # Seeding is only defined between checkout roots: index file sets
        # are relative to the indexed path, so a subdirectory cannot share
        # scope with a root index. A subdirectory keeps the "not indexed"
        # error contract instead of bootstrapping a mismatched scope.
        return False

    store = IndexStore(storage_dir=storage_dir)
    normalized = normalize_repo_key(str(resolved))
    from lgrep.tools.index_folder import (
        _MIN_VERSION_FOR_OCCURRENCES,
        _index_folder_with_snapshot,
    )

    with store.repo_lock(normalized):
        # A writer may have published while this caller waited for the lock.
        if store.load(normalized) is not None:
            return True
        seed_repo = _newest_sibling_index(store, common_dir, normalized)
        seed = store.load(seed_repo) if seed_repo else None
        # Every file of an older-format seed needs a re-parse, so it saves no
        # work, and rows past the parse budget would lack occurrences.
        if seed is not None and _version_tuple(seed.version) < _MIN_VERSION_FOR_OCCURRENCES:
            seed = None
        seeded = seed is not None
        result, _ = _index_folder_with_snapshot(
            str(resolved),
            storage_dir=storage_dir,
            incremental=seeded,
            _lock_held=True,
            _seed_index=seed,
            deadline=deadline,
            cancel_event=cancel_event,
        )
        if "error" in result:
            log.warning(
                "index_bootstrap_failed", repo=normalized, seeded=seeded, error=result["error"]
            )
            return False

    # A new index exists, so sweep indexes whose checkout is gone.
    from lgrep.tools.prune_symbols import prune_symbols

    prune_report = prune_symbols(
        dry_run=False,
        storage_dir=Path(storage_dir) if storage_dir is not None else None,
    )
    log.info(
        "index_bootstrapped",
        repo=normalized,
        seeded_from=seed_repo if seeded else None,
        pruned_gone_paths=len(prune_report["stale_indexes"]),
    )
    return True
