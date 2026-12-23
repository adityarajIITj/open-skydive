"""Interactive local model scanner & Hugging Face Hub search/download helper.

Discovers models across:
- %LOCALAPPDATA%\\open-skydive\\models\\
- ~/.cache/huggingface/hub/
- Any user-selected folder

Supports searching Hugging Face Hub and downloading models directly into
%LOCALAPPDATA%\\open-skydive\\models\\<slug>\\ (outside the git repo). Optional HF token
is read solely from Windows Credential Manager (service="open-skydive", account="hf-api-key").
"""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from open_skydive.keys import get_api_key
from open_skydive.local_model import default_models_root

SUPPORTED_KINDS = ("onnx_genai_vlm", "onnx_detector", "whisper_ct2", "gguf")


@dataclass(frozen=True, slots=True)
class DiscoveredModel:
    name: str
    kind: str  # "onnx_genai_vlm" | "onnx_detector" | "whisper_ct2" | "gguf"
    path: str
    size_mb: float


@dataclass(frozen=True, slots=True)
class HfModelHit:
    repo_id: str
    downloads: int
    likes: int
    pipeline_tag: str = ""


def _dir_size_mb(path: Path) -> float:
    total = 0
    if path.is_file():
        return round(path.stat().st_size / (1024 * 1024), 2)
    try:
        for p in path.rglob("*"):
            if p.is_file():
                try:
                    total += p.stat().st_size
                except OSError:
                    pass
    except OSError:
        pass
    return round(total / (1024 * 1024), 2)


def classify_model_path(path: Path) -> str | None:
    """Return model kind if `path` is a usable local model directory or file."""
    if path.is_file():
        suf = path.suffix.lower()
        if suf == ".onnx":
            return "onnx_detector"
        if suf == ".gguf":
            return "gguf"
        return None
    if not path.is_dir():
        return None
    if (path / "genai_config.json").is_file() and (path / "text.onnx").is_file():
        return "onnx_genai_vlm"
    if (path / "model.bin").is_file() and (path / "config.json").is_file():
        return "whisper_ct2"
    if any(path.glob("*.onnx")):
        return "onnx_detector"
    if any(path.glob("*.gguf")):
        return "gguf"
    return None


def _scan_dir_shallow(root: Path, results: list[DiscoveredModel], seen: set[str], max_depth: int = 4) -> None:
    if not root.exists():
        return
    root_depth = len(root.parts)
    try:
        stack: list[Path] = [root]
        while stack:
            cur = stack.pop()
            kind = classify_model_path(cur)
            if kind is not None:
                emit = False
                stop_recurse = False
                if cur.is_file():
                    emit = True
                elif kind in ("onnx_genai_vlm", "whisper_ct2"):
                    emit = True
                    stop_recurse = True
                elif cur != root:
                    # Only collapse a folder holding a single .onnx/.gguf into one row
                    # when it has no subdirectories; otherwise recurse so mixed folders
                    # like Downloads/ or test tmp_path yield each model individually.
                    try:
                        entries = list(cur.iterdir())
                        has_subdirs = any(e.is_dir() for e in entries)
                        model_files = [e for e in entries if e.is_file() and e.suffix.lower() in (".onnx", ".gguf")]
                    except OSError:
                        has_subdirs = True
                        model_files = []
                    if not has_subdirs and len(model_files) == 1:
                        emit = True
                        stop_recurse = True

                if emit:
                    key = str(cur.resolve()).lower()
                    if key not in seen:
                        seen.add(key)
                        results.append(
                            DiscoveredModel(
                                name=cur.name if cur != root else root.name,
                                kind=kind,
                                path=str(cur),
                                size_mb=_dir_size_mb(cur),
                            )
                        )
                if stop_recurse:
                    continue
            if cur.is_dir() and (len(cur.parts) - root_depth) < max_depth:
                try:
                    for child in cur.iterdir():
                        if child.is_dir() or child.suffix.lower() in (".onnx", ".gguf"):
                            stack.append(child)
                except OSError:
                    pass
    except OSError:
        pass


def scan_local_models(extra_dirs: Iterable[str | Path] = ()) -> list[DiscoveredModel]:
    """Scan default open-skydive model cache plus any user-provided folders."""
    roots: list[Path] = [default_models_root()]
    for d in extra_dirs:
        if d:
            roots.append(Path(d))

    results: list[DiscoveredModel] = []
    seen: set[str] = set()
    for root in roots:
        _scan_dir_shallow(root, results, seen, max_depth=5)
    results.sort(key=lambda m: (m.kind, m.name.lower()))
    return results


def _slugify_repo(repo_id: str) -> str:
    return re.sub(r"[^a-zA-Z0-9._-]+", "-", repo_id.strip()).strip("-").lower() or "model"


def search_hf_models(
    query: str,
    *,
    limit: int = 12,
    token: str | None = None,
    api: Any = None,
) -> list[HfModelHit]:
    """Search Hugging Face Hub for models matching `query`."""
    cleaned = query.strip()
    if not cleaned:
        return []
    hf_token = token if token is not None else get_api_key("hf", allow_ci_env=False)
    client = api
    if client is None:
        from huggingface_hub import HfApi

        client = HfApi(token=hf_token or None)
    models = list(client.list_models(search=cleaned, sort="downloads", limit=limit))
    hits: list[HfModelHit] = []
    for m in models:
        hits.append(
            HfModelHit(
                repo_id=str(getattr(m, "id", "")),
                downloads=int(getattr(m, "downloads", 0) or 0),
                likes=int(getattr(m, "likes", 0) or 0),
                pipeline_tag=str(getattr(m, "pipeline_tag", "") or ""),
            )
        )
    return hits


def download_hf_model(
    repo_id: str,
    *,
    subdir_pattern: str = "",
    dest_root: str | Path | None = None,
    token: str | None = None,
) -> Path:
    """Download a Hugging Face repository (or optional subdir pattern) outside the git repo."""
    cleaned_repo = repo_id.strip()
    if not cleaned_repo or "/" not in cleaned_repo:
        raise ValueError(f"Expected Hugging Face repo id 'org/name', got {repo_id!r}")

    from huggingface_hub import snapshot_download

    hf_token = token if token is not None else get_api_key("hf", allow_ci_env=False)
    base = Path(dest_root) if dest_root is not None else default_models_root()
    target_dir = base / _slugify_repo(cleaned_repo)
    target_dir.mkdir(parents=True, exist_ok=True)

    kwargs: dict[str, Any] = {
        "repo_id": cleaned_repo,
        "local_dir": str(target_dir),
        "token": hf_token or None,
    }
    pat = subdir_pattern.strip()
    if pat:
        kwargs["allow_patterns"] = [pat if "*" in pat else f"{pat.rstrip('/')}/*"]

    snapshot_download(**kwargs)
    return target_dir
