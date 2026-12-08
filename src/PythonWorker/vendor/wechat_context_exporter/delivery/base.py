# Vendored from wechat-ai-memory (MIT), commit 14d94db8b1affa12a2d7d88f0f830c1e0b8d752a.
# Copyright (c) 2026 WeChat AI Memory contributors. See LICENSES/wechat-ai-memory-LICENSE.txt.
"""Delivery is a separate layer from export.

Export answers "what was in the chat"; delivery answers "where does it need to
be for anyone to use it".  Keeping them apart means a new target -- an Obsidian
vault, a shared folder, another agent -- is a small class, not a change to the
rendering pipeline.

The rule every target follows comes from WeChatBridge: a failed delivery must
still leave the user one Ctrl+V away from the content.  Targets therefore return
``status="copied"`` rather than raising when the destination is missing but the
clipboard still holds the payload; only a total failure raises.
"""

from __future__ import annotations

import hashlib
import os
import re
import shutil
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, Sequence

from ..jobs import JobRecord
from ..file_io import path_lock, publish_file
from ..scenes import Scene

_KIND_ORDER = {"pdf": 0, "markdown": 1, "json": 2}
_UNSAFE = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


class DeliveryError(RuntimeError):
    """Raised when a target cannot deliver and cannot fall back either."""


def safe_filename(text: str, fallback: str = "chat", limit: int = 80) -> str:
    """Turn a conversation name into something Windows will accept.

    Windows rejects ``<>:"/\\|?*`` and control characters in names, strips
    trailing dots and spaces, and still has path-length limits worth respecting.
    """
    cleaned = _UNSAFE.sub("_", (text or "").strip())
    cleaned = " ".join(cleaned.split())
    cleaned = cleaned.rstrip(" .")
    if not cleaned:
        cleaned = fallback
    return cleaned[:limit].rstrip(" .") or fallback


def ordered_artifacts(job: JobRecord) -> tuple[Path, ...]:
    """Artifacts on disk, PDF first, in the order a human would open them.

    A missing artifact means the job can no longer be delivered as recorded.
    Silently copying the remaining formats would report a partial archive as
    delivered, so raise instead and let the caller mark the delivery failed.
    """
    ordered = sorted(
        job.manifest.artifacts,
        key=lambda artifact: (_KIND_ORDER.get(artifact.kind, 9), artifact.name),
    )
    paths: list[Path] = []
    missing: list[str] = []
    for artifact in ordered:
        path = job.artifact_path(artifact)
        if path.is_file():
            with path.open("rb") as stream:
                if path.stat().st_size != artifact.size or _digest_stream(stream) != artifact.sha256:
                    raise DeliveryError("job artifact no longer matches its manifest")
            paths.append(path)
        else:
            missing.append(artifact.name)
    if missing:
        raise DeliveryError(f"job {job.job_id} is missing {len(missing)} artifact(s)")
    return tuple(paths)


def _digest_stream(stream, destination=None) -> str:
    digest = hashlib.sha256()
    for block in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(block)
        if destination is not None:
            destination.write(block)
    return digest.hexdigest()


def _stage_artifact(source: Path, staged: Path, artifact) -> None:
    # Hash the bytes copied from the same handle, never a prior path check.
    with source.open("rb") as origin, staged.open("xb") as target:
        before = os.fstat(origin.fileno())
        digest = _digest_stream(origin, target)
        after = os.fstat(origin.fileno())
        if (before.st_size != artifact.size or digest != artifact.sha256 or
                (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns)):
            raise DeliveryError("job artifact changed while copying")


def _is_link(path: Path) -> bool:
    return path.is_symlink() or bool(getattr(path.lstat(), "st_file_attributes", 0) & 0x400)


def _asset_directories(path: Path) -> tuple[Path, ...]:
    # New output-owned names and historical shared-stem names both travel with
    # old jobs. An export never cleans the historical directory on overwrite.
    return (path.with_name(f"{path.name}_assets"), path.with_name(f"{path.stem}_assets"))


def copy_artifacts(job: JobRecord, destination: Path) -> list[Path]:
    """Verify and stage every file before publishing; never erase a user tree."""
    paths = ordered_artifacts(job)
    if not paths:
        raise DeliveryError(f"job {job.job_id} has no artifacts to deliver")
    destination.parent.mkdir(parents=True, exist_ok=True)
    with path_lock(destination), tempfile.TemporaryDirectory(prefix=".wechat-delivery-", dir=destination.parent) as name:
        staging = Path(name)
        artifacts = {artifact.name: artifact for artifact in job.manifest.artifacts}
        seen_assets = set()
        for source in paths:
            _stage_artifact(source, staging / source.name, artifacts[source.name])
            for assets in _asset_directories(source):
                if not assets.is_dir() or assets in seen_assets:
                    continue
                seen_assets.add(assets)
                if _is_link(assets):
                    raise DeliveryError("linked asset directories cannot be delivered")
                for child in assets.rglob("*"):
                    if _is_link(child):
                        raise DeliveryError("linked assets cannot be delivered")
                shutil.copytree(assets, staging / assets.name)
        # Preflight the entire merge. Existing equal files permit retry after a
        # partial delivery; changed files or foreign names are never replaced.
        staged_files = sorted(path for path in staging.rglob("*") if path.is_file())
        for staged in staged_files:
            target = destination / staged.relative_to(staging)
            if not target.resolve().is_relative_to(destination.resolve()):
                raise DeliveryError("delivery destination contains an external link")
            if target.exists():
                if _is_link(target) or not target.is_file():
                    raise DeliveryError("delivery destination conflicts with an existing entry")
                with staged.open("rb") as expected, target.open("rb") as existing:
                    if _digest_stream(expected) != _digest_stream(existing):
                        raise DeliveryError("delivery would replace an existing file")
        installed = []
        try:
            for staged in staged_files:
                target = destination / staged.relative_to(staging)
                target.parent.mkdir(parents=True, exist_ok=True)
                try:
                    publish_file(staged, target, overwrite=False)
                    installed.append(target)
                except FileExistsError:
                    if _is_link(target) or not target.is_file():
                        raise DeliveryError("delivery destination changed") from None
                    with staged.open("rb") as expected, target.open("rb") as existing:
                        if _digest_stream(expected) != _digest_stream(existing):
                            raise DeliveryError("delivery destination changed") from None
        except Exception:
            # Only files installed by this transaction may be removed.
            for target in reversed(installed):
                target.unlink(missing_ok=True)
            raise
    return [destination / path.name for path in paths]


@dataclass(frozen=True, slots=True)
class DeliveryRequest:
    """Everything a target needs: the job on disk plus the words to send."""

    job: JobRecord
    scene: Scene | None = None
    prompt: str | None = None

    @property
    def artifacts(self) -> tuple[Path, ...]:
        return ordered_artifacts(self.job)

    @property
    def conversation(self) -> str:
        return self.job.manifest.conversation_name


@dataclass(frozen=True, slots=True)
class DeliveryResult:
    target: str
    status: str
    destination: str | None = None
    detail: str = ""

    @property
    def ok(self) -> bool:
        return self.status in {"delivered", "copied"}

    def describe(self) -> str:
        label = {
            "delivered": "已投递",
            "copied": "已复制，等待手动粘贴",
            "failed": "投递失败",
        }.get(self.status, self.status)
        where = f" -> {self.destination}" if self.destination else ""
        note = f"（{self.detail}）" if self.detail else ""
        return f"{label}{where}{note}"


class DeliveryTarget(Protocol):
    name: str

    def deliver(self, request: DeliveryRequest) -> DeliveryResult: ...


def paths_as_text(paths: Sequence[Path]) -> str:
    """Newline list of absolute paths, used by prompt-only targets."""
    return "\n".join(str(Path(path).expanduser().resolve()) for path in paths)
