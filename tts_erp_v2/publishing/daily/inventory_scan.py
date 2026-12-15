"""Read-only daily inventory. No executor, device or local clock dependency."""
from __future__ import annotations

import hashlib
import re
from collections import Counter
from datetime import date
from pathlib import Path, PureWindowsPath
from unicodedata import normalize
from uuid import NAMESPACE_URL, uuid5

from .domain import canonical_hash
from .manifest import CAPTION_FILES, CHINESE, POINTER, caption_sections, contained_file, file_hash


def product_key(name: str) -> tuple:
    value = normalize("NFC", name)
    return (0, int(value), value) if value.isascii() and value.isdecimal() else (1, value.casefold(), value)


def publication(day: date, shop: int, source: str, relative: str) -> tuple[str, str]:
    key = uuid5(NAMESPACE_URL, f"daily-video/{day.isoformat()}/{shop}/{source}/{relative}")
    return str(key), "#tkd" + key.hex


def marked(body: str, marker: str) -> str:
    markers = re.findall(r"#tkd[0-9a-fA-F]{32}\b", body)
    if markers:
        if markers != [marker]:
            raise ValueError("CAPTION_PUBLICATION_MARKER_CONFLICT")
        return body
    return body + (" " if "#" in body.splitlines()[-1] else "\n") + marker


def _root(day: date, shop: int, config: dict) -> Path:
    template = config["directoryTemplate"]
    if not template.endswith("/{spu}") or "{shop}" not in template or "{date}" not in template:
        raise ValueError("INVALID_TEMPLATE")
    folder = config["shopFolders"][str(shop)]
    relative = template[:-6].format(shop=folder, date=day.strftime(config["datePattern"]))
    for value in (folder, relative):
        if (not value or PureWindowsPath(value).anchor or "\\" in value or ":" in value
                or any(part in {"", ".", ".."} for part in value.split("/"))):
            raise ValueError("UNSAFE_PATH")
    allowed = Path(config["allowedRoot"]).resolve(strict=True)
    root = (allowed / relative).resolve(strict=True)
    if not root.is_relative_to(allowed) or not root.is_dir():
        raise ValueError("INVALID_SOURCE")
    return root


def _groups(root: Path) -> dict[str, list[str]]:
    groups: dict[str, list[str]] = {}
    seen = set()

    def visit(folder: Path) -> None:
        for path in folder.iterdir():
            relative = path.relative_to(root)
            key = normalize("NFC", relative.as_posix()).casefold()
            if key in seen or path.is_symlink() or path.is_junction() or not path.resolve().is_relative_to(root):
                raise ValueError("AMBIGUOUS_OR_ESCAPED_PATH")
            seen.add(key)
            if path.is_dir():
                visit(path)
            elif path.suffix.lower() == ".mp4":
                if len(relative.parts) != 2 or "\\" in path.name or ":" in path.name:
                    raise ValueError("MISPLACED_VIDEO")
                groups.setdefault(path.parent.name, []).append(path.name)

    visit(root)
    return groups


def _captions(root: Path, product: str, names: list[str]) -> tuple[str, dict]:
    for filename in CAPTION_FILES:
        path = root / product / filename
        if path.is_file() and path.stat().st_size:
            data = contained_file(root, f"{product}/{filename}").read_bytes()
            break
    else:
        raise ValueError("CAPTION_MISSING")
    digest = hashlib.sha256(data).hexdigest()
    text = data.decode("utf-8-sig")
    sections = caption_sections(text)
    pointers = [m[1] for line in text.splitlines() if (m := POINTER.match(line.strip()))]
    if len(set(pointers)) != len(pointers):
        raise ValueError("DUPLICATE_CAPTION_POINTER")
    if pointers:
        if sorted(pointers) != sorted(names) or len(sections) != len(names):
            raise ValueError("VIDEO_CAPTION_UNRESOLVED")
        return digest, {name: (body, "filename") for name, body in sections}
    if len(names) == len(sections):
        return digest, {name: (part[1], "section_position") for name, part in zip(names, sections, strict=True)}
    if len(names) == 1 and not sections:
        body = "\n".join(line.strip() for line in text.splitlines()
                         if line.strip() and (line.startswith("#") or not CHINESE.search(line)))
        return digest, {names[0]: (body, "single_video_body")}
    raise ValueError("VIDEO_CAPTION_UNRESOLVED")


def propagate(items: list[dict]) -> None:
    counts = Counter(row["sha256"] for row in items if row["sha256"])
    blocked = set()
    for row in items:
        if counts[row["sha256"]] > 1:
            row["issueCode"] = "DUPLICATE_CONTENT"
        if row["issueCode"]:
            blocked.add(row["productId"])
    for row in items:
        if row["productId"] in blocked and not row["issueCode"]:
            row["issueCode"] = "SPU_BLOCKED"


def scan(day: date, shop: int, sources: list[dict]) -> dict:
    if not sources:
        raise ValueError("SOURCE_REQUIRED")
    groups = {}
    seen = set()
    try:
        for config in sources:
            root = _root(day, shop, config)
            for product, names in _groups(root).items():
                key = normalize("NFC", product).casefold()
                if key in seen:
                    raise ValueError("PRODUCT_IN_MULTIPLE_SOURCES")
                seen.add(key)
                groups[product] = root, config["sourceId"], names
    except (KeyError, OSError) as exc:
        raise ValueError("SCAN_FAILED") from exc
    items = []
    for product in sorted(groups, key=product_key):
        root, source, names = groups[product]
        names.sort(key=lambda name: (normalize("NFC", name).casefold(), name))
        issue = None
        try:
            digest, captions = _captions(root, product, names)
        except (ValueError, OSError) as exc:
            digest, captions = None, {}
            issue = str(exc) if type(exc) is ValueError else "CAPTION_UNREADABLE"
        for index, name in enumerate(names, 1):
            relative = f"{product}/{name}"
            key, marker = publication(day, shop, source, relative)
            body, method = captions.get(name, (None, None))
            row = {"publicationKey": key, "publicationMarker": marker, "sourceId": source,
                   "relativePath": relative, "productId": product, "videoIndex": index,
                   "captionSha256": digest, "captionSource": method, "sourceCaption": body,
                   "caption": None, "issueCode": issue, "sha256": None, "sizeBytes": None}
            if body:
                try:
                    row["caption"] = marked(body, marker)
                except ValueError as exc:
                    row["issueCode"] = str(exc)
            elif not issue:
                row["issueCode"] = "VIDEO_CAPTION_UNRESOLVED"
            try:
                row["sizeBytes"] = contained_file(root, relative).stat().st_size
                row["sha256"] = file_hash(contained_file(root, relative))
                if not row["sizeBytes"]:
                    row["issueCode"] = "EMPTY_VIDEO"
            except (OSError, ValueError):
                row["issueCode"] = "VIDEO_UNREADABLE"
            items.append(row)
    propagate(items)
    payload = {"schemaVersion": 1, "businessDate": day.isoformat(), "shopPk": shop, "items": items}
    return {**payload, "manifestHash": canonical_hash(payload)}
