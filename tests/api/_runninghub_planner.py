"""RunningHub 测试：离线批量规划、幂等请求、并发槽位、暂停、成本类型与账户配额隔离 — 由 test_runninghub.py 无损拆分而来。"""


from __future__ import annotations

import hashlib
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from unittest.mock import Mock

import pytest
from sqlalchemy import select

from tts_erp_v2.db.models.media import (
    DigitalHuman,
    MediaAsset,
)
from tts_erp_v2.db.models.runninghub import (
    CloudQuota,
    GenerationAttempt,
    GenerationBatch,
    GenerationJob,
    VideoTemplate,
    new_id,
)
from tts_erp_v2.runninghub.planner import (
    PlanError,
    batch_summary,
    build_plan,
    create_batch,
)
from tts_erp_v2.runninghub.repository import recover_and_claim, reserve
from tts_erp_v2.runninghub.worker import Worker
from tts_erp_v2.runninghub.workflow import (
    digest,
)


def test_offline_486_jobs_81_groups_and_variants(setup):
    with setup["sessions"]() as session:
        template = session.get(VideoTemplate, setup["template"])
        ids = []
        for human_index in range(3):
            human = DigitalHuman(
                name=f"TEST_person_{new_id()}_{human_index}", status="active"
            )
            session.add(human)
            session.flush()
            for name in "ABC":
                row = VideoTemplate(human_id=human.id, name=name, clips=template.clips)
                session.add(row)
                session.flush()
                ids.append(row.id)
        images = []
        for index in range(9):
            image = MediaAsset(
                kind="image",
                filename=f"TEST_variant_{index}.png",
                content_type="image/png",
                size_bytes=16,
                bucket="TEST_media",
                object_key="TEST_image",
                status="ready",
            )
            session.add(image)
            session.flush()
            images.append(
                {
                    "assetId": str(image.id),
                    "skuId": f"TEST_{index}",
                    "style": "TEST_style",
                }
            )
        plan = build_plan(session, images, ids)
        assert len(plan) == 486
        groups = {}
        for row in plan:
            parent = row["inputs"]["archivePath"].rsplit("/", 1)[0]
            groups.setdefault(parent, []).append(row["inputs"]["clip"])
        assert len(groups) == 81
        assert {parent.split("/")[2] for parent in groups} == {
            "模板A-v1",
            "模板B-v1",
            "模板C-v1",
        }
        assert all(sorted(clips) == list(range(1, 7)) for clips in groups.values())
        with pytest.raises(PlanError, match="COLLISION"):
            build_plan(session, [images[0], images[0]], ids)


def test_duplicate_request_preserves_seeds_and_immutable_config(setup):
    with setup["sessions"]() as session, session.begin():
        original = list(
            session.scalars(
                select(GenerationJob).where(GenerationJob.batch_id == setup["batch"])
            )
        )
        assert len({job.seed for job in original}) == 6
        batch = create_batch(
            session,
            setup["batch"],
            "dry-run",
            {},
            [],
            digest(setup["batch"]),
            "TEST_duplicate",
        )
        assert batch.config == setup["config"]
        assert (
            len(
                list(
                    session.scalars(
                        select(GenerationJob).where(GenerationJob.batch_id == batch.id)
                    )
                )
            )
            == 6
        )
        with pytest.raises(PlanError):
            create_batch(
                session,
                batch.id,
                "dry-run",
                {},
                [],
                "TEST_other_hash",
                "TEST_duplicate",
            )


def test_parallel_workers_share_five_slots_and_unknown_keeps_slot(setup):
    quota = "TEST_quota_" + new_id()

    def claim(job_id):
        with setup["sessions"]() as session, session.begin():
            return reserve(session, job_id, quota, 5)

    with ThreadPoolExecutor(max_workers=6) as pool:
        claims = list(pool.map(claim, setup["jobs"]))
    assert sum(bool(c) for c in claims) == 5
    with setup["sessions"]() as session, session.begin():
        attempt = session.get(GenerationAttempt, next(c for c in claims if c))
        session.get(GenerationJob, attempt.job_id).status = "SUBMITTING"
        attempt.lease_until = datetime.now(UTC) - timedelta(seconds=1)
    with setup["sessions"]() as session, session.begin():
        recover_and_claim(session)
    with setup["sessions"]() as session:
        attempt = session.get(GenerationAttempt, next(c for c in claims if c))
        assert session.get(GenerationJob, attempt.job_id).status == "SUBMISSION_UNKNOWN"
        assert attempt.reserved
        remaining = next(
            j for j, c in zip(setup["jobs"], claims, strict=True) if c is None
        )
        assert reserve(session, remaining, quota, 5) is None


def test_pause_blocks_new_claim_but_known_tracking_is_recoverable(setup):
    with setup["sessions"]() as session, session.begin():
        attempt_id = reserve(session, setup["jobs"][0], "TEST_quota_" + new_id(), 5)
        attempt = session.get(GenerationAttempt, attempt_id)
        attempt.task_id, attempt.lease_until = "TEST_cloud_" + new_id(), None
        session.get(GenerationJob, attempt.job_id).status = "RUNNING"
        session.get(GenerationBatch, setup["batch"]).status = "PAUSED"
    with setup["sessions"]() as session, session.begin():
        assert reserve(session, setup["jobs"][1], "TEST_quota_" + new_id(), 5) is None
        assert recover_and_claim(session) is not None


def test_costs_are_decimal_unknown_separate_from_currency(setup):
    with setup["sessions"]() as session, session.begin():
        quota_id = "TEST_usage_" + new_id()
        session.add(CloudQuota(id=quota_id, limit_count=5))
        session.flush()
        for index, usage in enumerate(
            [
                {"consumeCoins": ".1", "consumeMoney": "2.03", "currency": "CNY"},
                {"consumeCoins": ".2", "consumeMoney": "3.01", "currency": "USD"},
                None,
            ]
        ):
            session.add(
                GenerationAttempt(
                    job_id=setup["jobs"][index],
                    number=1,
                    quota_id=quota_id,
                    task_id="TEST_cost_" + new_id(),
                    reserved=False,
                    usage=usage,
                )
            )
        session.flush()
        summary = batch_summary(session, session.get(GenerationBatch, setup["batch"]))
        assert summary["costs"] == {
            "consumeCoins": "0.3",
            "consumeMoney:CNY": "2.03",
            "consumeMoney:USD": "3.01",
        }
        assert summary["unknownCostTasks"] == 1


def test_full_account_does_not_starve_an_unrelated_batch(setup, monkeypatch):
    old_key, new_key = "TEST_old_" + new_id(), "TEST_new_" + new_id()
    monkeypatch.setenv("RUNNINGHUB_TEST_API_KEY", old_key)
    monkeypatch.setenv("RUNNINGHUB_OTHER_API_KEY", new_key)
    quota_id = hashlib.sha256(old_key.encode()).hexdigest()
    other_id = "TEST_other_" + new_id()
    setup["extraBatches"].append(other_id)
    with setup["sessions"]() as session, session.begin():
        session.get(GenerationBatch, setup["batch"]).mode = "live"
        for job_id in setup["jobs"][:5]:
            attempt_id = reserve(session, job_id, quota_id, 5)
            session.get(GenerationJob, job_id).status = "SUBMISSION_UNKNOWN"
            session.get(GenerationAttempt, attempt_id).lease_until = None
        reference = session.get(GenerationJob, setup["jobs"][0]).inputs
        for index in range(60):
            session.add(
                GenerationJob(
                    batch_id=setup["batch"],
                    identity="TEST_extra_" + str(index),
                    inputs=reference,
                    seed=index,
                )
            )
        other = create_batch(
            session,
            other_id,
            "live",
            {**setup["config"], "credentialRef": "env:RUNNINGHUB_OTHER_API_KEY"},
            [{"identity": "TEST_other_identity", "inputs": reference}],
            digest(other_id),
            "TEST_operator",
        )
        other.status = "ACTIVE"
    worker = Worker(setup["sessions"], Mock())
    processed = Mock()
    monkeypatch.setattr(worker, "process", processed)
    assert worker.run_once()
    with setup["sessions"]() as session:
        attempt = session.get(GenerationAttempt, processed.call_args.args[0])
        assert session.get(GenerationJob, attempt.job_id).batch_id == other_id
