from __future__ import annotations

import pytest

from tts_erp_v2.db.models.runninghub import (
    GenerationAttempt,
    ProviderProfile,
    ProviderResource,
)

pytestmark = [pytest.mark.domain_models, pytest.mark.layer_unit]


def test_provider_profile_and_batch_resource_are_registered() -> None:
    profile = ProviderProfile(
        id="TEST_aigate",
        provider="aigate",
        credential_ref="env:AIGATE_TEST_API_KEY",
        config={"areaName": "华东一区"},
        workflow_bindings={"motion-sol16@1": "TEST_workflow_version"},
        default_workflows=["motion-sol16@1"],
    )
    resource = ProviderResource(
        id="TEST_resource",
        batch_id="TEST_batch",
        provider_profile_id=profile.id,
        sku_name="5090-32GB",
    )
    attempt = GenerationAttempt(provider_key="aigate", provider_profile_id=profile.id)
    assert profile.provider == "aigate"
    assert resource.batch_id == "TEST_batch"
    assert ProviderResource.__table__.c.status.default.arg == "PLANNED"
    assert attempt.provider_key == "aigate"
    assert GenerationAttempt.__table__.c.provider_state.default.arg(None) == {}
