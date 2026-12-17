"""/v2/media/* — global media asset library and digital humans.

Spec: docs/design/media-asset-library.md.

Flow for one asset (mirrors the proven SPU-image flow, but with a global pool
and no shop partition):

1. ``POST /v2/media/assets/upload-url`` returns a presigned PUT URL plus the
   created asset id. The browser PUTs the bytes straight to MinIO — the API
   server never proxies object bytes.
2. ``POST /v2/media/assets/{id}/confirm`` HEADs the object; a size match flips
   the row to ``ready``.
3. ``GET /v2/media/assets`` lists live assets with filters.
4. ``DELETE /v2/media/assets/{id}`` rejects referenced assets; otherwise it
   soft-deletes the row and best-effort removes the object from the bucket.

Digital humans are persona records. An asset may stay unattached (global
pool) and may be attached to several personas at once.

Auth:
- All endpoints need a key (cookie session or bearer API key).
- GET → readonly; writes → readwrite.
- Cookie-authed writes must carry ``X-Requested-With: tts-erp`` (CSRF guard).
"""


from __future__ import annotations

from ._asset_routes import (
    UTC as UTC,
)
from ._asset_routes import (
    APIRouter as APIRouter,
)
from ._asset_routes import (
    AssetKind as AssetKind,
)
from ._asset_routes import (
    Depends as Depends,
)
from ._asset_routes import (
    ObjectNotFound as ObjectNotFound,
)
from ._asset_routes import (
    Query as Query,
)
from ._asset_routes import (
    Response as Response,
)
from ._asset_routes import (
    _caption_asset as _caption_asset,
)
from ._asset_routes import (
    _caption_key as _caption_key,
)
from ._asset_routes import (
    allowed_content_types as allowed_content_types,
)
from ._asset_routes import (
    confirm_caption as confirm_caption,
)
from ._asset_routes import (
    confirm_upload as confirm_upload,
)
from ._asset_routes import (
    create_caption_upload_url as create_caption_upload_url,
)
from ._asset_routes import (
    create_upload_url as create_upload_url,
)
from ._asset_routes import (
    delete_asset as delete_asset,
)
from ._asset_routes import (
    get_asset_detail as get_asset_detail,
)
from ._asset_routes import (
    get_session as get_session,
)
from ._asset_routes import (
    kind_for_content_type as kind_for_content_type,
)
from ._asset_routes import (
    list_asset_tags as list_asset_tags,
)
from ._asset_routes import (
    list_assets as list_assets,
)
from ._asset_routes import (
    max_bytes_for as max_bytes_for,
)
from ._asset_routes import (
    packs as packs,
)
from ._asset_routes import (
    require_role_at_least as require_role_at_least,
)
from ._asset_routes import router
from ._asset_routes import (
    update_asset as update_asset,
)
from ._digital_human_routes import (
    create_digital_human as create_digital_human,
)
from ._digital_human_routes import (
    delete_digital_human as delete_digital_human,
)
from ._digital_human_routes import (
    get_digital_human as get_digital_human,
)
from ._digital_human_routes import (
    link_asset as link_asset,
)
from ._digital_human_routes import (
    list_digital_humans as list_digital_humans,
)
from ._digital_human_routes import (
    unlink_asset as unlink_asset,
)
from ._digital_human_routes import (
    unlink_assets as unlink_assets,
)
from ._digital_human_routes import (
    update_digital_human as update_digital_human,
)
from ._helpers import (
    AssetStatus as AssetStatus,
)
from ._helpers import (
    DigitalHuman as DigitalHuman,
)
from ._helpers import (
    HTTPException as HTTPException,
)
from ._helpers import (
    MediaAsset as MediaAsset,
)
from ._helpers import (
    MediaObjectStore as MediaObjectStore,
)
from ._helpers import (
    MinioConfigError as MinioConfigError,
)
from ._helpers import (
    Request as Request,
)
from ._helpers import (
    Sequence as Sequence,
)
from ._helpers import (
    Session as Session,
)
from ._helpers import (
    _actor as _actor,
)
from ._helpers import (
    _after as _after,
)
from ._helpers import (
    _asset_out as _asset_out,
)
from ._helpers import (
    _asset_preview as _asset_preview,
)
from ._helpers import (
    _asset_with_preview as _asset_with_preview,
)
from ._helpers import (
    _csrf as _csrf,
)
from ._helpers import (
    _human_out as _human_out,
)
from ._helpers import (
    _human_out_with as _human_out_with,
)
from ._helpers import (
    _human_outs as _human_outs,
)
from ._helpers import (
    _next_cursor as _next_cursor,
)
from ._helpers import (
    _presigned_get as _presigned_get,
)
from ._helpers import (
    _required_store as _required_store,
)
from ._helpers import (
    _store as _store,
)
from ._helpers import (
    base64 as base64,
)
from ._helpers import (
    binascii as binascii,
)
from ._helpers import (
    get_store as get_store,
)
from ._helpers import (
    json as json,
)
from ._helpers import (
    logger as logger,
)
from ._helpers import (
    logging as logging,
)
from ._helpers import (
    media_store_from_env as media_store_from_env,
)
from ._helpers import (
    repository as repository,
)
from ._helpers import (
    status as status,
)
from ._pack_routes import media_packs as media_packs
from ._schemas import (
    Annotated as Annotated,
)
from ._schemas import (
    AssetDetailOut as AssetDetailOut,
)
from ._schemas import (
    AssetListOut as AssetListOut,
)
from ._schemas import (
    AssetOut as AssetOut,
)
from ._schemas import (
    AssetUpdateIn as AssetUpdateIn,
)
from ._schemas import (
    BaseModel as BaseModel,
)
from ._schemas import (
    CaptionUploadIn as CaptionUploadIn,
)
from ._schemas import (
    CaptionUploadOut as CaptionUploadOut,
)
from ._schemas import (
    ConfirmOut as ConfirmOut,
)
from ._schemas import (
    DigitalHumanDetailOut as DigitalHumanDetailOut,
)
from ._schemas import (
    DigitalHumanIn as DigitalHumanIn,
)
from ._schemas import (
    DigitalHumanOut as DigitalHumanOut,
)
from ._schemas import (
    DigitalHumanPageOut as DigitalHumanPageOut,
)
from ._schemas import (
    DigitalHumanReferenceOut as DigitalHumanReferenceOut,
)
from ._schemas import (
    DigitalHumanStatus as DigitalHumanStatus,
)
from ._schemas import (
    DigitalHumanUpdateIn as DigitalHumanUpdateIn,
)
from ._schemas import (
    Field as Field,
)
from ._schemas import (
    LinkAssetIn as LinkAssetIn,
)
from ._schemas import (
    PackReferenceOut as PackReferenceOut,
)
from ._schemas import (
    UnlinkAssetsIn as UnlinkAssetsIn,
)
from ._schemas import (
    UploadUrlIn as UploadUrlIn,
)
from ._schemas import (
    UploadUrlOut as UploadUrlOut,
)
from ._schemas import (
    annotations as annotations,
)
from ._schemas import (
    datetime as datetime,
)

__all__ = ["router"]
