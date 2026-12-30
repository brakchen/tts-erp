"""Integration tests for ``tts_erp_v2/api/v2/media.py``.

The router exposes the global media asset library and digital humans:

- ``POST   /v2/media/assets/upload-url``              → readwrite → 201 + presigned PUT
- ``POST   /v2/media/assets/{id}/confirm``             → readwrite → 200 + presigned GET
- ``GET    /v2/media/assets``                          → readonly  → 200 + page
- ``GET    /v2/media/assets/tags``                     → readonly  → 200 + labels
- ``GET    /v2/media/assets/{id}``                     → readonly  → 200
- ``PATCH  /v2/media/assets/{id}``                     → readwrite → 200
- ``DELETE /v2/media/assets/{id}``                     → readwrite → 204
- ``GET    /v2/media/digital-humans``                  → readonly  → 200
- ``POST   /v2/media/digital-humans``                  → readwrite → 201
- ``GET    /v2/media/digital-humans/{id}``             → readonly  → 200
- ``PATCH  /v2/media/digital-humans/{id}``             → readwrite → 200
- ``DELETE /v2/media/digital-humans/{id}``             → readwrite → 204
- ``POST   /v2/media/digital-humans/{id}/assets``      → readwrite → 200
- ``DELETE /v2/media/digital-humans/{id}/assets/{aid}`` → readwrite → 204

These tests hit the real DB (rolled-back transaction per test) and a fake
object store — no real network. Role gates, the CSRF guard, upload validation
and the many-to-many persona link are covered.
"""

# 门面仅按原模块名字重导出子模块绑定，自别名是刻意的重导出写法（ruff: PLC0414 不适用）。
# ruff: noqa: PLC0414

from __future__ import annotations

from tests.api._media_asset_usage import (
    test_asset_candidates_exclude_only_the_selected_personas_links as test_asset_candidates_exclude_only_the_selected_personas_links,
)
from tests.api._media_asset_usage import (
    test_batch_unlink_preserves_shared_assets_and_is_idempotent as test_batch_unlink_preserves_shared_assets_and_is_idempotent,
)
from tests.api._media_asset_usage import (
    test_card_cursors_follow_edit_order_and_preserve_legacy_list as test_card_cursors_follow_edit_order_and_preserve_legacy_list,
)
from tests.api._media_asset_usage import (
    test_deleted_asset_is_not_counted_as_a_persona_attachment as test_deleted_asset_is_not_counted_as_a_persona_attachment,
)
from tests.api._media_asset_usage import (
    test_metadata_is_available_without_configured_object_storage as test_metadata_is_available_without_configured_object_storage,
)
from tests.api._media_asset_usage import (
    test_portrait_lifecycle_is_separate_from_library_and_links as test_portrait_lifecycle_is_separate_from_library_and_links,
)
from tests.api._media_asset_usage import (
    test_reference_order_appends_new_links_and_preserves_replayed_positions as test_reference_order_appends_new_links_and_preserves_replayed_positions,
)
from tests.api._media_asset_usage import (
    test_shared_asset_usage_tracks_archive_restore_and_removal as test_shared_asset_usage_tracks_archive_restore_and_removal,
)
from tests.api._media_assets import OperationalError as OperationalError
from tests.api._media_assets import Session as Session
from tests.api._media_assets import patch as patch
from tests.api._media_assets import (
    test_asset_keyword_matches_literal_substrings as test_asset_keyword_matches_literal_substrings,
)
from tests.api._media_assets import (
    test_asset_link_and_delete_lock_each_other_in_both_directions as test_asset_link_and_delete_lock_each_other_in_both_directions,
)
from tests.api._media_assets import (
    test_delete_asset_is_soft_and_removes_object as test_delete_asset_is_soft_and_removes_object,
)
from tests.api._media_assets import (
    test_deleted_persona_legacy_reference_is_not_counted_or_a_delete_blocker as test_deleted_persona_legacy_reference_is_not_counted_or_a_delete_blocker,
)
from tests.api._media_assets import (
    test_legacy_unicode_tag_whitespace_has_matching_candidates_and_filters as test_legacy_unicode_tag_whitespace_has_matching_candidates_and_filters,
)
from tests.api._media_assets import (
    test_list_assets_rejects_unknown_kind as test_list_assets_rejects_unknown_kind,
)
from tests.api._media_assets import (
    test_list_assets_requires_readonly as test_list_assets_requires_readonly,
)
from tests.api._media_assets import (
    test_list_assets_returns_seeded_asset as test_list_assets_returns_seeded_asset,
)
from tests.api._media_assets import (
    test_referenced_asset_cannot_be_deleted_until_the_last_reference_is_removed as test_referenced_asset_cannot_be_deleted_until_the_last_reference_is_removed,
)
from tests.api._media_assets import (
    test_tag_candidates_are_readonly_deduplicated_and_ready_only as test_tag_candidates_are_readonly_deduplicated_and_ready_only,
)
from tests.api._media_assets import (
    test_update_asset_metadata as test_update_asset_metadata,
)
from tests.api._media_assets import (
    test_update_unknown_asset_is_404 as test_update_unknown_asset_is_404,
)
from tests.api._media_digital_humans import (
    test_create_and_read_digital_human as test_create_and_read_digital_human,
)
from tests.api._media_digital_humans import (
    test_digital_human_create_requires_readwrite as test_digital_human_create_requires_readwrite,
)
from tests.api._media_digital_humans import (
    test_link_and_unlink_asset as test_link_and_unlink_asset,
)
from tests.api._media_digital_humans import (
    test_link_unknown_asset_is_404 as test_link_unknown_asset_is_404,
)
from tests.api._media_digital_humans import (
    test_list_digital_humans as test_list_digital_humans,
)
from tests.api._media_digital_humans import (
    test_pending_legacy_link_can_be_replayed_and_removed as test_pending_legacy_link_can_be_replayed_and_removed,
)
from tests.api._media_digital_humans import (
    test_ready_filter_and_association_reject_new_pending_link as test_ready_filter_and_association_reject_new_pending_link,
)
from tests.api._media_digital_humans import (
    test_update_and_delete_digital_human as test_update_and_delete_digital_human,
)
from tests.api._media_harness import TEST_MARKER as TEST_MARKER
from tests.api._media_harness import UTC as UTC
from tests.api._media_harness import FastAPI as FastAPI
from tests.api._media_harness import Iterator as Iterator
from tests.api._media_harness import MagicMock as MagicMock
from tests.api._media_harness import TestClient as TestClient
from tests.api._media_harness import _build_test_app as _build_test_app
from tests.api._media_harness import _ready_video as _ready_video
from tests.api._media_harness import _upload_one as _upload_one
from tests.api._media_harness import _wipe_media_test_rows as _wipe_media_test_rows
from tests.api._media_harness import annotations as annotations
from tests.api._media_harness import api_client_focused as api_client_focused
from tests.api._media_harness import datetime as datetime
from tests.api._media_harness import fake_store as fake_store
from tests.api._media_harness import (
    production_delete_policy as production_delete_policy,
)
from tests.api._media_harness import pytest as pytest
from tests.api._media_harness import pytestmark as pytestmark
from tests.api._media_harness import text as text
from tests.api._media_harness import timedelta as timedelta
from tests.api._media_uploads import Event as Event
from tests.api._media_uploads import ThreadPoolExecutor as ThreadPoolExecutor
from tests.api._media_uploads import (
    test_caption_confirm_rejects_invalid_webvtt as test_caption_confirm_rejects_invalid_webvtt,
)
from tests.api._media_uploads import (
    test_caption_upload_confirm_and_readback as test_caption_upload_confirm_and_readback,
)
from tests.api._media_uploads import (
    test_caption_upload_requires_readwrite as test_caption_upload_requires_readwrite,
)
from tests.api._media_uploads import (
    test_concurrent_missing_result_does_not_downgrade_confirmed_asset as test_concurrent_missing_result_does_not_downgrade_confirmed_asset,
)
from tests.api._media_uploads import (
    test_confirm_marks_ready as test_confirm_marks_ready,
)
from tests.api._media_uploads import (
    test_confirm_rejects_size_mismatch as test_confirm_rejects_size_mismatch,
)
from tests.api._media_uploads import (
    test_confirm_retry_survives_storage_and_preview_failures as test_confirm_retry_survives_storage_and_preview_failures,
)
from tests.api._media_uploads import (
    test_confirm_unknown_asset_is_404 as test_confirm_unknown_asset_is_404,
)
from tests.api._media_uploads import (
    test_failed_ticket_signing_does_not_leave_an_asset as test_failed_ticket_signing_does_not_leave_an_asset,
)
from tests.api._media_uploads import (
    test_pack_catalog_sorts_filters_and_exposes_clip_sources as test_pack_catalog_sorts_filters_and_exposes_clip_sources,
)
from tests.api._media_uploads import (
    test_pack_cursor_handles_long_names_and_template_number_edges as test_pack_cursor_handles_long_names_and_template_number_edges,
)
from tests.api._media_uploads import (
    test_pack_rejects_appending_beyond_two_hundred_videos as test_pack_rejects_appending_beyond_two_hundred_videos,
)
from tests.api._media_uploads import (
    test_pack_videos_preserve_append_remove_and_reorder_positions as test_pack_videos_preserve_append_remove_and_reorder_positions,
)
from tests.api._media_uploads import (
    test_upload_ticket_saves_normalized_tags_before_confirmation as test_upload_ticket_saves_normalized_tags_before_confirmation,
)
from tests.api._media_uploads import (
    test_upload_url_accepts_video as test_upload_url_accepts_video,
)
from tests.api._media_uploads import (
    test_upload_url_happy_path as test_upload_url_happy_path,
)
from tests.api._media_uploads import (
    test_upload_url_rejects_oversize_image as test_upload_url_rejects_oversize_image,
)
from tests.api._media_uploads import (
    test_upload_url_rejects_oversize_video as test_upload_url_rejects_oversize_video,
)
from tests.api._media_uploads import (
    test_upload_url_rejects_unknown_content_type as test_upload_url_rejects_unknown_content_type,
)
from tests.api._media_uploads import (
    test_upload_url_requires_readwrite as test_upload_url_requires_readwrite,
)
from tests.api._media_uploads import (
    test_video_packs_share_assets_and_preserve_originals as test_video_packs_share_assets_and_preserve_originals,
)
from tests.api._media_uploads import uuid4 as uuid4
