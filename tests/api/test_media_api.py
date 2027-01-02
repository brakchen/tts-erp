"""Integration tests for the global media assets and shared video packs API.

Tests use an isolated database and a fake object store. They cover auth,
upload confirmation, metadata, cursors, captions, pack ordering and deletion.
"""

# ruff: noqa: PLC0414

from __future__ import annotations

from tests.api._media_asset_usage import (
    test_card_cursors_follow_created_order_not_edit_order as test_card_cursors_follow_created_order_not_edit_order,
)
from tests.api._media_asset_usage import (
    test_media_router_exposes_only_assets_and_packs as test_media_router_exposes_only_assets_and_packs,
)
from tests.api._media_asset_usage import (
    test_metadata_is_available_without_configured_object_storage as test_metadata_is_available_without_configured_object_storage,
)
from tests.api._media_assets import (
    test_asset_cursor_paging_follows_the_requested_sort as test_asset_cursor_paging_follows_the_requested_sort,
)
from tests.api._media_assets import (
    test_asset_cursor_rejects_sort_mismatch_and_legacy_payloads as test_asset_cursor_rejects_sort_mismatch_and_legacy_payloads,
)
from tests.api._media_assets import (
    test_asset_keyword_matches_literal_substrings as test_asset_keyword_matches_literal_substrings,
)
from tests.api._media_assets import (
    test_asset_list_sorts_by_created_and_filename as test_asset_list_sorts_by_created_and_filename,
)
from tests.api._media_assets import (
    test_asset_list_used_by_packs_matches_detail as test_asset_list_used_by_packs_matches_detail,
)
from tests.api._media_assets import (
    test_delete_asset_is_soft_and_removes_object as test_delete_asset_is_soft_and_removes_object,
)
from tests.api._media_assets import (
    test_delete_asset_removes_generated_cover_object as test_delete_asset_removes_generated_cover_object,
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
from tests.api._media_harness import FAKE_COVER_JPEG as FAKE_COVER_JPEG
from tests.api._media_harness import TEST_MARKER as TEST_MARKER
from tests.api._media_harness import UTC as UTC
from tests.api._media_harness import FakeCoverGenerator as FakeCoverGenerator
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
from tests.api._media_harness import fake_cover_generator as fake_cover_generator
from tests.api._media_harness import fake_store as fake_store
from tests.api._media_harness import (
    production_delete_policy as production_delete_policy,
)
from tests.api._media_harness import pytest as pytest
from tests.api._media_harness import pytestmark as pytestmark
from tests.api._media_harness import text as text
from tests.api._media_harness import timedelta as timedelta
from tests.api._media_harness import wait_for_covers as wait_for_covers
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
    test_confirm_generates_cover_metadata_in_background as test_confirm_generates_cover_metadata_in_background,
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
    test_cover_signing_failure_keeps_asset_metadata as test_cover_signing_failure_keeps_asset_metadata,
)
from tests.api._media_uploads import (
    test_cover_url_requires_ready_status as test_cover_url_requires_ready_status,
)
from tests.api._media_uploads import (
    test_failed_cover_generation_keeps_asset_ready as test_failed_cover_generation_keeps_asset_ready,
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
    test_real_cover_extraction_writes_a_jpeg_matching_the_source as test_real_cover_extraction_writes_a_jpeg_matching_the_source,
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
