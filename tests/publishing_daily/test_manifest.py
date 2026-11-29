from pathlib import Path

import pytest

from tts_erp_v2.publishing.daily.manifest import (
    CAPTION_FILES, Account, Source, build_manifest, build_store_plan, contained_file,
)

pytestmark = [pytest.mark.domain_publishing, pytest.mark.layer_unit]
DAY = "2026-11-29"


def material(root: Path, product: str, count: int = 1) -> Path:
    folder = root / product
    folder.mkdir(parents=True)
    for index in range(1, count + 1):
        (folder / f"v{index}.mp4").write_bytes(f"video {product} {index}".encode())
    (folder / CAPTION_FILES[0]).write_text("\n".join(
        f"{index}｜文案\n对应视频：v{index}.mp4\nÁo đẹp {index}\n#thoitrang"
        for index in range(1, count + 1)), encoding="utf-8")
    return folder


def test_whole_product_assignment_keeps_offline_share_and_stable_identity(tmp_path):
    root = tmp_path / DAY
    material(root, "100", 2)
    material(root, "200")
    material(root, "300")
    accounts = [Account("a", "user_a", "online"), Account("b", "user_b", "offline")]
    sources = [Source("old", root, tmp_path)]
    first = build_store_plan(4, DAY, sources, accounts)
    assert [(v["productId"], v["accountId"]) for v in first["videos"]] == [
        ("100", "a"), ("100", "a"), ("200", "a"), ("300", "b")]
    before = first["videos"][0]
    (root / "100" / "v1.mp4").write_bytes(b"changed material")
    after = build_store_plan(4, DAY, sources, accounts)["videos"][0]
    assert before["publicationKey"] == after["publicationKey"]
    assert before["sha256"] != after["sha256"]
    assert before["sourceCaption"] == "Áo đẹp 1\n#thoitrang"
    assert before["caption"] == before["sourceCaption"] + "\n" + before["publicationMarker"]
    assert before["publicationMarker"] == "#tkd" + before["publicationKey"].replace("-", "")
    assert before["publicationMarker"] == after["publicationMarker"]
    manifest = build_manifest(DAY, [first])
    assert manifest["businessDate"] == DAY and manifest["storePlans"][0] == first


def test_multi_video_unresolved_caption_fails_instead_of_using_general_text(tmp_path):
    root = tmp_path / DAY
    folder = material(root, "100", 2)
    (folder / CAPTION_FILES[0]).write_text("Áo đẹp #thoitrang", encoding="utf-8")
    with pytest.raises(ValueError, match="VIDEO_CAPTION_UNRESOLVED"):
        build_store_plan(4, DAY, [Source("old", root, tmp_path)], [Account("a", "name", "d")])


def test_cross_day_source_and_duplicate_product_sources_fail(tmp_path):
    root = tmp_path / "2026-11-28"
    material(root, "100")
    accounts = [Account("a", "name", "d")]
    with pytest.raises(ValueError, match="SOURCE_DATE_MISMATCH"):
        build_store_plan(4, DAY, [Source("old", root, tmp_path)], accounts)
    old, new = tmp_path / "old" / DAY, tmp_path / "new" / DAY
    material(old, "100")
    material(new, "100")
    with pytest.raises(ValueError, match="PRODUCT_IN_MULTIPLE_SOURCES"):
        build_store_plan(4, DAY, [Source("old", old, tmp_path), Source("new", new, tmp_path)], accounts)


def test_path_traversal_and_symlink_escape_rejected(tmp_path):
    root = tmp_path / DAY
    material(root, "100")
    outside = tmp_path / "outside.mp4"
    outside.write_bytes(b"private")
    with pytest.raises(ValueError, match="MATERIAL_PATH_OUTSIDE_SOURCE"):
        contained_file(root, "../outside.mp4")
    escaped = root / "100" / "escaped.mp4"
    try:
        escaped.symlink_to(outside)
    except OSError:
        pytest.skip("symlinks require OS privilege")
    with pytest.raises(ValueError, match="MISPLACED_OR_ESCAPED_VIDEO"):
        build_store_plan(4, DAY, [Source("old", root, tmp_path)], [Account("a", "name", "d")])


def test_account_alias_duplicates_not_counted_as_extra_capacity(tmp_path):
    root = tmp_path / DAY
    material(root, "100")
    with pytest.raises(ValueError, match="DUPLICATE_ACCOUNT_USERNAME"):
        build_store_plan(4, DAY, [Source("old", root, tmp_path)],
                         [Account("a", "@Same", "d"), Account("b", "same", "e")])


def test_foreign_publication_marker_in_source_is_rejected(tmp_path):
    root = tmp_path / DAY
    folder = material(root, "100")
    with (folder / CAPTION_FILES[0]).open("a", encoding="utf-8") as stream:
        stream.write("\n#tkd" + "a" * 32)
    with pytest.raises(ValueError, match="CAPTION_PUBLICATION_MARKER_CONFLICT"):
        build_store_plan(4, DAY, [Source("old", root, tmp_path)], [Account("a", "name", "d")])


def test_generated_manifest_is_accepted_by_real_server_normalizer(tmp_path):
    from tts_erp_v2.publishing.daily.planner import normalize_manifest
    root = tmp_path / DAY
    material(root, "100")
    plan = build_store_plan(4, DAY, [Source("old", root, tmp_path)],
                            [Account("a", "name", "d"), Account("disabled", "other", "offline", False)])
    normalized = normalize_manifest(build_manifest(DAY, [plan]))
    assert normalized["storePlans"][0]["videos"][0]["publicationMarker"] == plan["videos"][0]["publicationMarker"]
    assert len(normalized["storePlans"][0]["accountsSnapshot"]) == 1
    assert normalize_manifest(normalized) == normalized
