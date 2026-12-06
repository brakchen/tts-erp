from __future__ import annotations

from datetime import UTC, datetime, timedelta

import pytest

from tts_erp_v2.publishing.daily.domain import (
    DailyError,
    canonical_hash,
    linked_evidence,
    match_platform_candidates,
    published_evidence,
    validate_step,
)

pytestmark = [pytest.mark.domain_publishing]


def test_identity_and_evidence_are_required_for_verified_publication():
    snapshot = {"deviceSerial": "TEST_phone"}
    with pytest.raises(DailyError, match="DEVICE_IDENTITY_MISMATCH"):
        published_evidence({"deviceSerial": "TEST_other", "platformVideoId": "TEST_post", "verdict": "published"}, snapshot, {"evidenceRefs": ["TEST_evidence"]})
    with pytest.raises(DailyError, match="EVIDENCE_REQUIRED"):
        published_evidence({"accountId": "TEST_a", "platformVideoId": "TEST_post", "verdict": "published"}, snapshot, {})


def test_link_verification_rejects_extra_or_wrong_products():
    snapshot = {"accountId": "TEST_a", "productId": "TEST_product"}
    facts = {"accountId": "TEST_a", "platformVideoId": "TEST_post", "scanComplete": True, "linkedProductIds": ["TEST_product", "TEST_other"]}
    with pytest.raises(DailyError, match="PRODUCT_LINK_NOT_VERIFIED"):
        linked_evidence(facts, snapshot, "TEST_post", {"evidenceRefs": ["TEST_evidence"]})


def test_observation_action_never_authorizes_publish():
    with pytest.raises(DailyError, match="STEP_NOT_ALLOWED"):
        validate_step("verify_human_resolution", "submit", "TEST_hash", "TEST_hash")
    with pytest.raises(DailyError, match="INPUT_SNAPSHOT_MISMATCH"):
        validate_step("publish_one", "submit", "wrong", "TEST_hash")


def test_input_hash_is_key_order_independent_and_unicode_stable():
    assert canonical_hash({"b": "越南", "a": 1}) == canonical_hash({"a": 1, "b": "越南"})
    assert canonical_hash({"a": 1}) != canonical_hash({"a": "1"})


def test_marker_match_rejects_bad_time_and_prefix_substrings():
    now = datetime.now(UTC)
    marker = "#tkd" + "a" * 32
    snapshot = {"publicationMarker": marker}
    row = {"caption": f"TEST {marker}", "username": "TEST_account", "platformAccountId": "TEST_uid", "createdAt": now.isoformat(), "platformVideoId": "TEST_post"}
    assert match_platform_candidates([row], snapshot, now, now) == [row]
    # The marker is the identity; a different account on the same phone is not rejected.
    other_account = {**row, "username": "TEST_wrong"}
    assert match_platform_candidates([other_account], snapshot, now, now) == [other_account]
    for change in ({"caption": marker + "bad"}, {"createdAt": (now - timedelta(days=1)).isoformat()}):
        assert match_platform_candidates([{**row, **change}], snapshot, now, now) == []
    assert match_platform_candidates([row], {"accountName": "TEST_account"}, now, now) == []
