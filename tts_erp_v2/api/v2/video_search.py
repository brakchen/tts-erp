from __future__ import annotations

from typing import Annotated

import psycopg
from fastapi import APIRouter, HTTPException, Query
from pydantic import BaseModel, Field
from starlette.concurrency import run_in_threadpool

from tts_erp_v2.video_search.repository import (
    ConfirmationError,
    SeedNotFoundError,
    SnapshotConflictError,
    rank_candidates,
)

router = APIRouter(prefix="/v2/video-search", tags=["video-search"])
DRIVE_INDEX_URL = "https://drive.google.com/drive/folders/1JuoPCHU7PRgO_KQ_591s1lSu9vM-uqJs"


class RankRequest(BaseModel):
    datasetId: str = Field(default="sq_v1", pattern="^[A-Za-z0-9_-]{1,64}$")
    awemeId: str = Field(pattern="^[0-9]+$", min_length=1, max_length=32)
    throughPk: int = Field(ge=0)
    near: bool = False
    confirmed: list[str] = Field(default_factory=list, max_length=20)


def _response(dataset_id: str, aweme_id: str, through_pk: int | None, near: bool, confirmed: list[str]):
    result = rank_candidates(
        _database_url(),
        dataset_id=dataset_id,
        aweme_id=aweme_id,
        through_pk=through_pk,
        near=near,
        confirmed=confirmed,
    )
    return {
        "datasetId": result.dataset_id,
        "author": result.author,
        "throughPk": result.through_pk,
        "totalWorks": result.total_works,
        "distinctFiles": result.distinct_files,
        "candidateCount": result.candidate_count,
        "nearThreshold": result.near_threshold,
        "rankerVersion": result.ranker_version,
        "ranking": result.ranking,
        "confirmedCount": result.confirmed_count,
        "driveIndexUrl": DRIVE_INDEX_URL,
        "items": [
            {
                "rank": item.rank,
                "awemeId": item.aweme_id,
                "videoPk": item.video_pk,
                "similarity": item.similarity,
                "confirmedAllowed": item.confirmed_allowed,
                "replacedByFeedback": item.replaced_by_feedback,
            }
            for item in result.items
        ],
    }


def _database_url() -> str:
    import os

    value = os.environ.get("TTS_ERP_DB_URL", "")
    if not value:
        raise RuntimeError("TTS_ERP_DB_URL is not configured")
    return value


def _call(dataset_id: str, aweme_id: str, through_pk: int | None, near: bool, confirmed: list[str]):
    try:
        return _response(dataset_id, aweme_id, through_pk, near, confirmed)
    except SeedNotFoundError as exc:
        raise HTTPException(status_code=404, detail="未找到该作品或所属数据集") from exc
    except SnapshotConflictError as exc:
        raise HTTPException(status_code=409, detail="种子已超出当前快照，请重新检索") from exc
    except ConfirmationError as exc:
        detail = (
            "候选不足 101 个不同文件时不能应用反馈重排"
            if str(exc) == "small-pool"
            else "确认项必须来自同一快照的首屏前 20 条"
        )
        raise HTTPException(status_code=422, detail=detail) from exc
    except psycopg.Error as exc:
        raise HTTPException(status_code=503, detail="视频检索暂时不可用，请稍后重试") from exc


@router.get("/seed")
async def search_seed(
    awemeId: Annotated[str, Query(pattern="^[0-9]+$", min_length=1, max_length=32)],
    near: bool = False,
    datasetId: Annotated[str, Query(pattern="^[A-Za-z0-9_-]{1,64}$")] = "sq_v1",
):
    return await run_in_threadpool(_call, datasetId, awemeId, None, near, [])


@router.post("/rank")
async def rank_seed(body: RankRequest):
    return await run_in_threadpool(
        _call, body.datasetId, body.awemeId, body.throughPk, body.near, body.confirmed
    )
