"""lgrep_get_symbols tool implementation.

Retrieves full symbol metadata and source code by symbol ID.
"""

from __future__ import annotations

from pathlib import Path

import structlog

from lgrep.parser.extractor import SymbolExtractor
from lgrep.storage.index_store import IndexStore, normalize_repo_key
from lgrep.tools._meta import error_response
from lgrep.tools._paths import resolve_repo

log = structlog.get_logger()


def _github_repo_parts(repo_key: str) -> tuple[str, str] | None:
    """Parse github repo key: github:owner/name@ref."""
    if not repo_key.startswith("github:"):
        return None
    value = repo_key[len("github:") :]
    if "@" not in value:
        return None
    repo, ref = value.rsplit("@", 1)
    if not repo or not ref:
        return None
    return repo, ref


def _get_source_bytes(
    store: IndexStore,
    repo_key: str,
    sym_data: dict,
    source_cache: dict,
) -> bytes | None:
    """Slice only a range that still identifies the symbol in this snapshot.

    Raises ValueError when the stored range no longer matches the symbol.
    """
    file_path = sym_data["file_path"]
    start_byte = sym_data["start_byte"]
    end_byte = sym_data["end_byte"]

    if file_path not in source_cache:
        content = _get_file_bytes(store, repo_key, file_path)
        if content is None:
            return None
        symbols = SymbolExtractor().extract(Path(file_path), source=content)
        source_cache[file_path] = content, symbols
    content, symbols = source_cache[file_path]
    if not (0 <= start_byte < end_byte <= len(content)) or not any(
        symbol.name == sym_data["name"]
        and symbol.kind == sym_data["kind"]
        and symbol.parent == sym_data.get("parent")
        and symbol.start_byte == start_byte
        and symbol.end_byte == end_byte
        for symbol in symbols
    ):
        raise ValueError(
            f"Stored source range no longer matches symbol: {sym_data['id']}. "
            "Run index_symbols_folder (or index_symbols_repo for GitHub) before retrying."
        )
    return content[start_byte:end_byte]


def _get_file_bytes(store: IndexStore, repo_key: str, file_path: str) -> bytes | None:
    """Load one complete local or remote file snapshot for range validation."""
    # Local repositories: read directly from disk.
    if not repo_key.startswith("github:"):
        full_path = Path(repo_key) / file_path
        return store.get_symbol_content(full_path, 0, None)

    # GitHub repositories: fetch the same full snapshot used for validation.
    parts = _github_repo_parts(repo_key)
    if not parts:
        return None
    repo, ref = parts
    url = f"https://raw.githubusercontent.com/{repo}/{ref}/{file_path}"
    try:
        import httpx  # lazy import — only needed for GitHub repos

        resp = httpx.get(url, timeout=15.0)
        resp.raise_for_status()
    except Exception as e:
        log.warning("github_source_fetch_failed", url=url, error=str(e))
        return None
    return resp.content


def get_symbols(
    symbol_ids: list[str],
    repo_path: str,
    storage_dir: Path | str | None = None,
    *,
    bootstrap: bool = True,
) -> dict:
    """Get full metadata and source code for multiple symbols in one call.

    Args:
        symbol_ids: List of stable symbol IDs
        repo_path: Absolute path to the indexed repository, or to a file
            inside its Git checkout
        storage_dir: Optional override for the symbol index storage directory
        bootstrap: Build an unindexed checkout's index first. When False,
            nothing is built and the error dict names the checkout under
            ``index_missing``, for the daemon's index owner.

    Returns:
        Dict with repo_path (the root read) and a symbols list.
        Returns error dict if the repo is not indexed.
        Missing symbols and source-range mismatches produce per-symbol errors.
    """
    repo_path = resolve_repo(repo_path)
    if isinstance(repo_path, dict):
        return repo_path
    store = IndexStore(storage_dir=storage_dir)

    repo_key = normalize_repo_key(repo_path)
    index = store.load(repo_key)
    # First use of an unindexed local git checkout builds that checkout's
    # own index instead of refusing.
    if index is None and bootstrap:
        from lgrep.tools._index_bootstrap import ensure_symbol_index

        ensure_symbol_index(repo_path, storage_dir=storage_dir)
        index = store.load(repo_key)
    if index is None:
        missing = error_response(
            f"Repository not indexed: {repo_path}. Run lgrep_index_symbols_folder first.",
        )
        if not bootstrap:
            missing["index_missing"] = repo_path
        return missing

    symbols = []
    source_cache: dict = {}
    for sym_id in symbol_ids:
        sym_data = index.symbols.get(sym_id)
        if sym_data is None:
            symbols.append({"id": sym_id, "error": "not_found"})
            continue

        sym_data = dict(sym_data)
        try:
            source_bytes = _get_source_bytes(store, repo_key, sym_data, source_cache)
        except ValueError as e:
            symbols.append({"id": sym_id, "error": str(e)})
            continue
        sym_data["source"] = (
            source_bytes.decode("utf-8", errors="replace") if source_bytes else None
        )
        symbols.append(sym_data)

    return {
        "repo_path": repo_path,
        "symbols": symbols,
    }
