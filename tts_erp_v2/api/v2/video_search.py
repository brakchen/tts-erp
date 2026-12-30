from __future__ import annotations

from collections.abc import Callable
from functools import wraps
from typing import Annotated, Literal

import psycopg
from fastapi import APIRouter, File, HTTPException, Query, Response, UploadFile
from pydantic import BaseModel, ConfigDict, Field
from starlette.concurrency import run_in_threadpool

from tts_erp_v2.video_search.drive_client import (
    DriveAuthorizationError,
    DriveClient,
    DriveConflictError,
    DriveNotFoundError,
    DriveUnavailableError,
)
from tts_erp_v2.video_search.encoder_client import (
    EncoderBusyError,
    EncoderUnavailableError,
    MediaEncodingError,
    UploadTooLargeError,
    encode_media,
)
from tts_erp_v2.video_search.repository import (
    ConfirmationError,
    SeedNotFoundError,
    SnapshotConflictError,
    rank_candidates,
    vector_candidates,
    video_drive_file_id,
)

router = APIRouter(prefix="/v2/video-search", tags=["video-search"])
DRIVE_INDEX_URL = "https://drive.google.com/drive/folders/1JuoPCHU7PRgO_KQ_591s1lSu9vM-uqJs"
MAX_UPLOAD_BYTES = 64 * 1024 * 1024
_MEDIA_KINDS = {
    "image/jpeg": "image",
    "image/png": "image",
    "image/webp": "image",
    "video/mp4": "video",
    "video/webm": "video",
    "video/quicktime": "video",
}


def _map_database_errors[**P, R](func: Callable[P, R]) -> Callable[P, R]:
    @wraps(func)
    def wrapped(*args: P.args, **kwargs: P.kwargs) -> R:
        try:
            return func(*args, **kwargs)
        except psycopg.Error as exc:
            raise HTTPException(status_code=503, detail="视频检索暂时不可用，请稍后重试") from exc

    return wrapped


class _ResponseModel(BaseModel):
    model_config = ConfigDict(from_attributes=True, populate_by_name=True)


class SearchItemResponse(_ResponseModel):
    rank: int
    aweme_id: str = Field(alias="awemeId")
    video_pk: int = Field(alias="videoPk")
    similarity: float
    confirmed_allowed: bool = Field(alias="confirmedAllowed")
    replaced_by_feedback: bool = Field(alias="replacedByFeedback")


class UploadSearchItemResponse(SearchItemResponse):
    author: str


class SearchResponse(_ResponseModel):
    dataset_id: str = Field(alias="datasetId")
    author: str
    through_pk: int = Field(alias="throughPk")
    total_works: int = Field(alias="totalWorks")
    distinct_files: int = Field(alias="distinctFiles")
    candidate_count: int = Field(alias="candidateCount")
    near_threshold: float | None = Field(alias="nearThreshold")
    ranker_version: str = Field(alias="rankerVersion")
    ranking: Literal["frozen", "base-small-pool"]
    confirmed_count: int = Field(alias="confirmedCount")
    drive_index_url: str = Field(alias="driveIndexUrl")
    items: list[SearchItemResponse]


class UploadSearchResponse(_ResponseModel):
    dataset_id: str = Field(alias="datasetId")
    media_kind: Literal["video", "image"] = Field(alias="mediaKind")
    through_pk: int = Field(alias="throughPk")
    total_works: int = Field(alias="totalWorks")
    distinct_files: int = Field(alias="distinctFiles")
    candidate_count: int = Field(alias="candidateCount")
    drive_index_url: str = Field(alias="driveIndexUrl")
    items: list[UploadSearchItemResponse]


class DriveLinkResponse(_ResponseModel):
    aweme_id: str = Field(alias="awemeId")
    drive_url: str = Field(alias="driveUrl")
    permission_created: bool = Field(alias="permissionCreated")


class RankRequest(BaseModel):
    datasetId: str = Field(default="sq_v1", pattern="^[A-Za-z0-9_-]{1,64}$")
    awemeId: str = Field(pattern="^[0-9]+$", min_length=1, max_length=32)
    throughPk: int = Field(ge=0)
    near: bool = False
    confirmed: list[str] = Field(default_factory=list, max_length=20)


class DriveLinkRequest(BaseModel):
    datasetId: str = Field(default="sq_v1", pattern="^[A-Za-z0-9_-]{1,64}$")
    awemeId: str = Field(pattern="^[0-9]+$", min_length=1, max_length=32)


def _response(
    dataset_id: str, aweme_id: str, through_pk: int | None, near: bool, confirmed: list[str]
) -> SearchResponse:
    result = rank_candidates(
        _database_url(),
        dataset_id=dataset_id,
        aweme_id=aweme_id,
        through_pk=through_pk,
        near=near,
        confirmed=confirmed,
    )
    return SearchResponse.model_validate({**vars(result), "drive_index_url": DRIVE_INDEX_URL})


def _database_url() -> str:
    import os

    value = os.environ.get("TTS_ERP_DB_URL", "")
    if not value:
        raise RuntimeError("TTS_ERP_DB_URL is not configured")
    return value


@_map_database_errors
def _call(
    dataset_id: str, aweme_id: str, through_pk: int | None, near: bool, confirmed: list[str]
) -> SearchResponse:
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


@router.get("/seed", response_model=SearchResponse)
async def search_seed(
    awemeId: Annotated[str, Query(pattern="^[0-9]+$", min_length=1, max_length=32)],
    near: bool = False,
    datasetId: Annotated[str, Query(pattern="^[A-Za-z0-9_-]{1,64}$")] = "sq_v1",
):
    return await run_in_threadpool(_call, datasetId, awemeId, None, near, [])


@router.post("/rank", response_model=SearchResponse)
async def rank_seed(body: RankRequest):
    return await run_in_threadpool(
        _call, body.datasetId, body.awemeId, body.throughPk, body.near, body.confirmed
    )


@_map_database_errors
def _upload_call(dataset_id: str, data: bytes, media_kind: str) -> UploadSearchResponse:
    try:
        result = vector_candidates(
            _database_url(),
            dataset_id=dataset_id,
            embedding=encode_media(data, media_kind),
        )
    except MediaEncodingError as exc:
        raise HTTPException(status_code=422, detail="无法解码该图片或视频") from exc
    except UploadTooLargeError as exc:
        raise HTTPException(status_code=413, detail="图片或视频不能超过 64 MiB") from exc
    except EncoderBusyError as exc:
        raise HTTPException(status_code=429, detail="同时处理的文件较多，请稍后重试") from exc
    except EncoderUnavailableError as exc:
        raise HTTPException(status_code=503, detail="向量化服务暂时不可用，请稍后重试") from exc
    except SeedNotFoundError as exc:
        raise HTTPException(status_code=404, detail="未找到所属数据集") from exc
    return UploadSearchResponse.model_validate({
        **vars(result),
        "dataset_id": dataset_id,
        "media_kind": media_kind,
        "candidate_count": result.distinct_files,
        "drive_index_url": DRIVE_INDEX_URL,
        "items": [
            UploadSearchItemResponse(
                rank=position,
                aweme_id=item.aweme_id,
                video_pk=item.video_pk,
                author=item.author_name,
                similarity=item.similarity,
                confirmed_allowed=False,
                replaced_by_feedback=False,
            )
            for position, item in enumerate(result.items, 1)
        ],
    })


@router.post("/upload", response_model=UploadSearchResponse)
async def search_upload(
    file: Annotated[UploadFile, File()],
    datasetId: Annotated[str, Query(pattern="^[A-Za-z0-9_-]{1,64}$")] = "sq_v1",
):
    media_kind = _MEDIA_KINDS.get(file.content_type or "")
    if media_kind is None:
        await file.close()
        raise HTTPException(status_code=415, detail="请选择 JPEG、PNG、WebP、MP4、WebM 或 MOV 文件")
    try:
        data = await file.read(MAX_UPLOAD_BYTES + 1)
    finally:
        await file.close()
    if not data:
        raise HTTPException(status_code=422, detail="请选择非空的图片或视频")
    if len(data) > MAX_UPLOAD_BYTES:
        raise HTTPException(status_code=413, detail="图片或视频不能超过 64 MiB")
    return await run_in_threadpool(_upload_call, datasetId, data, media_kind)


@_map_database_errors
def _thumbnail_call(dataset_id: str, aweme_id: str):
    try:
        file_id = video_drive_file_id(_database_url(), dataset_id=dataset_id, aweme_id=aweme_id)
        content, content_type = DriveClient().thumbnail(file_id)
        return Response(
            content=content,
            media_type=content_type,
            headers={"Cache-Control": "private, max-age=300"},
        )
    except (SeedNotFoundError, DriveNotFoundError) as exc:
        raise HTTPException(status_code=404, detail="原片预览尚未生成") from exc
    except DriveConflictError as exc:
        raise HTTPException(status_code=409, detail="Drive 原片索引不唯一，请先核对") from exc
    except DriveAuthorizationError as exc:
        raise HTTPException(status_code=403, detail="当前 Drive 授权不允许读取原片预览") from exc
    except DriveUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Drive 预览服务暂时不可用，请稍后重试") from exc


@router.get("/thumbnail", responses={
    200: {
        "description": "Drive 原片缩略图",
        "content": {"image/jpeg": {}, "image/png": {}, "image/webp": {}},
    },
    403: {"description": "Drive 授权失败"},
    404: {"description": "原片预览尚未生成"},
    409: {"description": "Drive 原片索引冲突"},
    503: {"description": "Drive 预览服务不可用"},
})
async def get_thumbnail(
    awemeId: Annotated[str, Query(pattern="^[0-9]+$", min_length=1, max_length=32)],
    datasetId: Annotated[str, Query(pattern="^[A-Za-z0-9_-]{1,64}$")] = "sq_v1",
):
    return await run_in_threadpool(_thumbnail_call, datasetId, awemeId)


@_map_database_errors
def _drive_call(dataset_id: str, aweme_id: str) -> DriveLinkResponse:
    try:
        file_id = video_drive_file_id(_database_url(), dataset_id=dataset_id, aweme_id=aweme_id)
        return DriveLinkResponse.model_validate(DriveClient().create_share_link(aweme_id, file_id))
    except SeedNotFoundError as exc:
        raise HTTPException(status_code=404, detail="未找到该作品或所属数据集") from exc
    except DriveNotFoundError as exc:
        raise HTTPException(status_code=404, detail="该作品尚未建立 Drive 原片索引") from exc
    except DriveConflictError as exc:
        raise HTTPException(status_code=409, detail="Drive 原片索引不唯一，请先核对") from exc
    except DriveAuthorizationError as exc:
        raise HTTPException(status_code=403, detail="当前 Drive 授权不允许分享该文件") from exc
    except DriveUnavailableError as exc:
        raise HTTPException(status_code=503, detail="Drive 分享服务暂时不可用，请稍后重试") from exc


@router.post("/drive-link", response_model=DriveLinkResponse)
async def create_drive_link(body: DriveLinkRequest):
    return await run_in_threadpool(_drive_call, body.datasetId, body.awemeId)
