"""Read-only material import, adapted from batch_plan/store_routes pure rules.

No legacy module is imported: store_routes imports device discovery. Sources and
account bindings are explicit snapshots; this module never probes a phone.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Any
from uuid import NAMESPACE_URL, uuid4, uuid5

from .execution_client import input_hash

CAPTION_FILES = ("越南语TikTok带货文案.txt", "视频越南语简介与流量标签.txt")
SECTION = re.compile(r"^\d+[｜|、.．]\s*")
POINTER = re.compile(r"^(?:对应)?视频[：:]\s*(.+?\.mp4)\s*$", re.IGNORECASE)
CHINESE = re.compile(r"[\u3400-\u9fff]")


@dataclass(frozen=True)
class Source:
    source_id: str
    directory: Path
    allowed_root: Path


@dataclass(frozen=True)
class Account:
    account_id: str
    username: str
    device_serial: str
    enabled: bool = True
    platform_account_id: str | None = None


def contained_file(root: Path, relative: str) -> Path:
    path = (root.resolve() / relative).resolve(strict=True)
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError("MATERIAL_PATH_OUTSIDE_SOURCE")
    return path


def file_hash(path: Path) -> str:
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def caption_sections(text: str) -> list[tuple[str | None, str]]:
    """Keep old/new material-generator section ordering and Vietnamese/tag text."""
    sections: list[dict[str, Any]] = []
    current: dict[str, Any] | None = None
    pending: str | None = None
    for line in text.lstrip("\ufeff").splitlines():
        line = line.strip()
        if not line:
            continue
        if SECTION.match(line):
            current = {"video": pending, "lines": []}
            sections.append(current)
            pending = None
        elif pointer := POINTER.match(line):
            if current is not None and not current["lines"]:
                current["video"] = pointer[1]
            else:
                pending = pointer[1]
        elif current is not None:
            current["lines"].append(line)
    def body(lines: list[str]) -> str:
        return "\n".join(line for line in lines if line.startswith("#") or not CHINESE.search(line))
    return [(section["video"], body(section["lines"]).strip()) for section in sections]


def build_store_plan(shop_pk: int, business_date: str, sources: list[Source],
                     accounts: list[Account]) -> dict[str, Any]:
    day = date.fromisoformat(business_date)
    enabled = [a for a in accounts if a.enabled]
    if not enabled or any(not a.account_id or not a.username or not a.device_serial for a in enabled):
        raise ValueError("ACCOUNT_SNAPSHOT_INCOMPLETE")
    if len({a.account_id for a in enabled}) != len(enabled):
        raise ValueError("DUPLICATE_ACCOUNT_IDENTITY")
    if len({a.username.lstrip('@').casefold() for a in enabled}) != len(enabled):
        raise ValueError("DUPLICATE_ACCOUNT_USERNAME")
    if not sources or len({s.source_id for s in sources}) != len(sources):
        raise ValueError("SOURCE_SNAPSHOT_INVALID")
    products: list[tuple[Source, Path, list[Path]]] = []
    seen: set[str] = set()
    for source in sources:
        root = source.directory.resolve(strict=True)
        allowed = source.allowed_root.resolve(strict=True)
        if not root.is_dir() or not root.is_relative_to(allowed):
            raise ValueError("SOURCE_OUTSIDE_ALLOWED_ROOT")
        compact = re.sub(r"[-_.]", "", root.name)
        if compact != day.strftime("%Y%m%d"):
            raise ValueError("SOURCE_DATE_MISMATCH")
        videos = sorted(path for path in root.rglob("*") if path.is_file() and path.suffix.lower() == ".mp4")
        if not videos:
            raise ValueError("EMPTY_VIDEO_SOURCE")
        groups: dict[str, list[Path]] = {}
        for path in videos:
            if len(path.relative_to(root).parts) != 2 or not path.resolve().is_relative_to(root):
                raise ValueError("MISPLACED_OR_ESCAPED_VIDEO")
            if path.stat().st_size == 0:
                raise ValueError("EMPTY_VIDEO")
            groups.setdefault(path.parent.name, []).append(path)
        for product, files in groups.items():
            if product in seen:
                raise ValueError("PRODUCT_IN_MULTIPLE_SOURCES")
            seen.add(product)
            products.append((source, files[0].parent, files))
    # Same contiguous whole-SPU allocation as batch_plan.assign_products. Offline
    # devices remain in this snapshot; transient readiness never redistributes.
    assignments: list[Account] = []
    quotient, remainder = divmod(len(products), len(enabled))
    for index, account in enumerate(enabled):
        assignments.extend([account] * (quotient + (index < remainder)))
    rows: list[dict[str, Any]] = []
    for (source, folder, videos), account in zip(products, assignments, strict=True):
        captions = next((folder / name for name in CAPTION_FILES
                         if (folder / name).is_file() and (folder / name).stat().st_size), None)
        if captions is None or not captions.resolve().is_relative_to(source.directory.resolve()):
            raise ValueError("CAPTION_MISSING_OR_ESCAPED")
        text = captions.read_text(encoding="utf-8-sig")
        sections = caption_sections(text)
        named = {name: body for name, body in sections if name}
        if len(named) != sum(name is not None for name, _ in sections):
            raise ValueError("DUPLICATE_CAPTION_POINTER")
        for index, video in enumerate(videos):
            caption = named.get(video.name)
            caption_source = "filename"
            if caption is None and len(sections) == len(videos) and all(name is None for name, _ in sections):
                caption, caption_source = sections[index][1], "section_position"
            if caption is None and len(videos) == 1 and not sections:
                caption = "\n".join(line.strip() for line in text.splitlines()
                                    if line.strip() and (line.startswith("#") or not CHINESE.search(line)))
                caption_source = "single_video_body"
            if not caption:
                raise ValueError("VIDEO_CAPTION_UNRESOLVED")
            relative = video.relative_to(source.directory.resolve()).as_posix()
            identity = f"daily-video/{day.isoformat()}/{shop_pk}/{source.source_id}/{relative}"
            publication_key = uuid5(NAMESPACE_URL, identity)
            marker = "#tkd" + publication_key.hex
            source_caption = caption
            existing_markers = re.findall(r"#tkd[0-9a-fA-F]{32}\b", caption)
            if any(existing != marker for existing in existing_markers):
                raise ValueError("CAPTION_PUBLICATION_MARKER_CONFLICT")
            if not existing_markers:
                body = caption.rstrip()
                # TikTok renders hashtags as chips and inserts a space before a
                # newline following a chip, which breaks the legacy executor's
                # exact caption check. Keep the marker off a newline that
                # directly follows a hashtag.
                if "#" in body.splitlines()[-1]:
                    caption = body + " " + marker
                else:
                    caption = body + "\n" + marker
            rows.append({"publicationKey": str(publication_key), "publicationMarker": marker,
                "sourceId": source.source_id, "relativePath": relative,
                "sha256": file_hash(video), "sizeBytes": video.stat().st_size,
                "productId": folder.name, "videoIndex": index + 1, "caption": caption,
                "sourceCaption": source_caption,
                "captionSource": caption_source, "captionSha256": file_hash(captions),
                "accountId": account.account_id, "accountName": account.username.lstrip("@"),
                "deviceSerial": account.device_serial})
    return {"shopPk": shop_pk, "videos": rows, "accountsSnapshot": [
        {"accountId": a.account_id, "accountName": a.username.lstrip("@"),
         "deviceSerial": a.device_serial, "enabled": a.enabled,
         **({"platformAccountId": a.platform_account_id} if a.platform_account_id else {})} for a in enabled]}


def build_manifest(business_date: str, store_plans: list[dict[str, Any]], *,
                   request_id: str | None = None, policy_version: str = "v1",
                   link_enabled: bool = True) -> dict[str, Any]:
    date.fromisoformat(business_date)
    if not store_plans or len({p["shopPk"] for p in store_plans}) != len(store_plans):
        raise ValueError("STORE_SCOPE_INVALID")
    return {"schemaVersion": 1, "workflowKey": "daily-video", "businessDate": business_date,
            "timezone": "Asia/Shanghai", "policyVersion": policy_version,
            "linkEnabled": bool(link_enabled),
            "requestId": request_id or str(uuid4()), "storePlans": store_plans,
            "sourceManifestHash": input_hash(store_plans)}
