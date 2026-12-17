"""TK 采集箱端点的请求/响应/领域 Pydantic 数据模型。"""


from __future__ import annotations

from typing import Any

from pydantic import BaseModel, ConfigDict, Field

# ============================================================
# Models
# ============================================================

# ---- get_category_tree ----


class CategoryNode(BaseModel):
    """类目树节点（递归 children）."""

    model_config = ConfigDict(extra="allow")
    cid: int
    aid: int | None = None
    fid: int | None = None
    name: str | None = None
    nameChinese: str | None = None
    isLastLevel: str | None = None
    disabled: bool | None = None
    children: dict[str, CategoryNode] = Field(default_factory=dict)


class GetCategoryTreeData(BaseModel):
    model_config = ConfigDict(extra="allow")
    cateTree: dict[str, CategoryNode] = Field(default_factory=dict)


class GetCategoryTreeResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetCategoryTreeData | None = None
    reason: str | None = None


# ---- get_category_metadata ----


class CategoryMetadata(BaseModel):
    model_config = ConfigDict(extra="allow")
    categoryConfig: dict[str, Any] = Field(default_factory=dict)
    categorySaleAttrList: list[dict[str, Any]] = Field(default_factory=list)
    categoryProductAttrList: list[dict[str, Any]] = Field(default_factory=list)


class GetCategoryMetadataData(BaseModel):
    categoryMetadata: CategoryMetadata | None = None


class GetCategoryMetadataResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetCategoryMetadataData | None = None
    reason: str | None = None


# ---- get_shop_warehouse_list ----


class Warehouse(BaseModel):
    model_config = ConfigDict(extra="allow")
    shopId: str | None = None
    warehouseId: str | None = None
    warehouseName: str | None = None
    warehouseSubType: str | None = None
    warehouseEffectStatus: str | None = None
    isDefault: str | None = None
    inventoryRule: dict[str, Any] = Field(default_factory=dict)


class ShopWarehouse(BaseModel):
    model_config = ConfigDict(extra="allow")
    shopId: int
    shopName: str | None = None
    platform: str | None = None
    site: str | None = None
    warehouseList: list[Warehouse] = Field(default_factory=list)


class GetShopWarehouseListData(BaseModel):
    model_config = ConfigDict(extra="allow")
    shopWarehouseList: list[ShopWarehouse] = Field(default_factory=list)


class GetShopWarehouseListResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetShopWarehouseListData | None = None
    reason: str | None = None


# ---- search_collect_box_list ----


class CollectBoxDetailShopInfo(BaseModel):
    model_config = ConfigDict(extra="allow")
    shopId: str | None = None


class SearchCollectBoxDetailData(BaseModel):
    """妙手 search_collect_box_list 的 data 字段.

    API 实际返回：data 是单 object（含当前 item 的扁平字段） + data.detailList 是整页 list。
    这里只保留 detailList（同步需要），其他扁平字段靠 extra="allow" 透传不报错。
    """
    model_config = ConfigDict(extra="allow")
    detailList: list["CollectBoxDetailDetail"] = Field(default_factory=list)  # noqa: UP037


class CollectBoxDetailDetail(BaseModel):
    """公共采集箱详情项（list 元素，18 字段全在顶层）."""
    model_config = ConfigDict(extra="allow")
    collectBoxDetailId: str | None = None
    itemNum: str | None = None
    stock: str | None = None
    price: str | None = None
    thumbnail: str | None = None
    listThumbnail: str | None = None
    gmtCreate: str | None = None
    editModel: str | None = None
    commonCollectBoxDetailId: str | None = None
    appAccountId: str | None = None
    subAppAccountId: str | None = None
    platform: str | None = None
    title: str | None = None
    remark: str | None = None
    copyType: str | None = None
    collectBoxGroupId: str | None = None
    collectBoxGroupName: str | None = None
    collectBoxDetailShopList: list[dict] | None = None
    isSupportReplicateProduct: bool | None = None


class SearchCollectBoxDetailResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: SearchCollectBoxDetailData | None = None
    reason: str | None = None


# ---- get_shop_collect_item_info / get_site_collect_item_info ----


class GetCollectItemInfoData(BaseModel):
    """get_shop_collect_item_info + get_site_collect_item_info 共用."""

    model_config = ConfigDict(extra="allow")
    ossMd5: str | None = None
    editModel: str | None = None
    claimToShopIds: list[int] = Field(default_factory=list)
    isSupportMultiWarehouse: int | None = None
    shopCollectItemInfo: dict[str, Any] = Field(default_factory=dict)
    siteCollectItemInfo: dict[str, Any] = Field(default_factory=dict)


class GetShopCollectItemInfoResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetCollectItemInfoData | None = None
    reason: str | None = None


# ---- save_shop_collect_item_info ----


class SaveShopCollectItemInfoData(BaseModel):
    ossMd5: str = ""


class SaveShopCollectItemInfoResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: SaveShopCollectItemInfoData | None = None
    reason: str | None = None


# ---- get_responsible_person_list ----


class ResponsiblePerson(BaseModel):
    model_config = ConfigDict(extra="allow")
    id: str | None = None
    name: str | None = None


class GetResponsiblePersonListData(BaseModel):
    model_config = ConfigDict(extra="allow")
    responsiblePersonList: list[ResponsiblePerson] = Field(default_factory=list)


class GetResponsiblePersonListResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetResponsiblePersonListData | None = None
    reason: str | None = None


# ---- claim_to_shop ----


class ClaimToShopResult(BaseModel):
    """SimpleSuccessResponse."""

    model_config = ConfigDict(extra="allow")
    result: str
    code: str


# ---- translate_collect_item_info ----


class TranslateCollectItemInfoData(BaseModel):
    model_config = ConfigDict(extra="allow")
    collectItemInfo: dict[str, Any] = Field(default_factory=dict)


class TranslateCollectItemInfoResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: TranslateCollectItemInfoData | None = None
    reason: str | None = None


# ---- ai_match_cid_by_shop_ids ----


class AiMatchCidData(BaseModel):
    model_config = ConfigDict(extra="allow")
    shopIdAndCidMap: dict[str, int] = Field(default_factory=dict)
    failedShopIds: list[int] = Field(default_factory=list)


class AiMatchCidResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: AiMatchCidData | None = None
    reason: str | None = None


# ---- delete_collect_box_detail ----


class DeleteCollectBoxDetailData(BaseModel):
    model_config = ConfigDict(extra="allow")
    successNum: int | None = None
    failNum: int | None = None
    errorMap: dict[str, str] = Field(default_factory=dict)
    errorMsg: str | None = None


class DeleteCollectBoxDetailResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: DeleteCollectBoxDetailData | None = None
    reason: str | None = None


# ---- ai_match_product_attribute ----


class AiMatchProductAttributeData(BaseModel):
    model_config = ConfigDict(extra="allow")
    productAttributes: list[dict[str, Any]] = Field(default_factory=list)


class AiMatchProductAttributeResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: AiMatchProductAttributeData | None = None
    reason: str | None = None


# ---- get_brand_list ----


class BrandInfo(BaseModel):
    model_config = ConfigDict(extra="allow")
    authorizedStatus: str | None = None
    brandId: str | None = None
    brandName: str | None = None


class GetBrandListData(BaseModel):
    model_config = ConfigDict(extra="allow")
    brandList: list[BrandInfo] = Field(default_factory=list)
    nextPageToken: str | None = None
    totalCount: int | None = None


class GetBrandListResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetBrandListData | None = None
    reason: str | None = None


# ---- search_move_collect_list ----


class MoveCollectDetail(BaseModel):
    model_config = ConfigDict(extra="allow")
    moveCollectTaskDetailId: str | None = None
    collectBoxDetailId: str | None = None
    shopId: str | None = None
    itemNum: str | None = None
    cid: str | None = None
    source: str | None = None
    sourceSite: str | None = None
    sourceItemId: str | None = None
    title: str | None = None
    thumbnail: str | None = None
    isTiming: str | None = None
    status: str | None = None
    reason: str | None = None
    gmtCreate: str | None = None
    gmtModified: str | None = None
    platformItemId: str | None = None
    isRenewItem: bool | None = None
    shopName: str | None = None
    siteName: str | None = None
    site: str | None = None
    sourceItemUrl: str | None = None
    itemEditUrl: str | None = None
    breadcrumb: str | None = None
    ownerSubAppAccountId: int | None = None
    ownerSubAccountAliasName: str | None = None


class SearchMoveCollectListData(BaseModel):
    model_config = ConfigDict(extra="allow")
    moveCollectDetailList: list[MoveCollectDetail] = Field(default_factory=list)
    total: int | None = None


class SearchMoveCollectListResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: SearchMoveCollectListData | None = None
    reason: str | None = None


# ---- get_price_template_list ----


class PriceTemplateInfo(BaseModel):
    model_config = ConfigDict(extra="allow")
    priceTemplateId: int | None = None
    appAccountId: int | None = None
    subAppAccountId: int | None = None
    platform: str | None = None
    site: str | None = None
    name: str | None = None
    remark: str | None = None
    currency: str | None = None
    displayWeightUnit: str | None = None
    profitType: str | None = None
    profitPercent: float | None = None
    fixedProfitAmount: float | None = None
    exchangeRate: float | None = None
    discount: float | None = None
    priceTailComputeType: str | None = None
    priceTail: str | None = None
    priceProcessDecimalType: str | None = None
    logisticsComputeType: str | None = None
    weightRefType: str | None = None
    firstWeightCharge: float | None = None
    firstWeightInterval: float | None = None
    continuedWeightCharge: float | None = None
    continuedWeightInterval: float | None = None
    logisticsCharge: float | None = None
    platformChargePercent: float | None = None
    paymentChargePercent: float | None = None
    activityChargePercent: float | None = None
    withdrawChargePercent: float | None = None
    otherCharge: float | None = None
    isCalLightCargo: int | None = None
    lightCargoCoefficient: int | None = None
    weightLogisticsChargeList: str | None = None
    domesticLogisticsComputeType: str | None = None
    domesticLogisticsFirstWeightCharge: float | None = None
    domesticLogisticsFirstWeightInterval: float | None = None
    domesticLogisticsContinuedWeightCharge: float | None = None
    domesticLogisticsContinuedWeightInterval: float | None = None
    domesticLogisticsCharge: float | None = None
    buyerLogisticCharge: float | None = None
    sellerLogisticCharge: float | None = None
    hasSellerLogisticCharge: int | None = None
    officialTplMode: str | None = None
    officialTplLogisticsChannel: str | None = None
    snapshotId: int | None = None
    gmtCreate: str | None = None
    gmtModified: str | None = None


class GetPriceTemplateListData(BaseModel):
    model_config = ConfigDict(extra="allow")
    priceTemplateList: list[PriceTemplateInfo] = Field(default_factory=list)
    total: int | None = None
    pageNo: int | None = None
    pageSize: int | None = None


class GetPriceTemplateListResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetPriceTemplateListData | None = None
    reason: str | None = None


# ---- get_site_default_setting ----


class GetSiteDefaultSettingData(BaseModel):
    model_config = ConfigDict(extra="allow")
    siteAndBuyerLogisticDefaultChargeMap: dict[str, float] = Field(default_factory=dict)
    siteAndBuyerLogisticDefaultChargeCNYMap: dict[str, float] = Field(
        default_factory=dict
    )
    siteAndDefaultPlatformInfrastructureChargeMap: dict[str, float] = Field(
        default_factory=dict
    )
    siteAndDefaultPlatformInfrastructureChargeCNYMap: dict[str, float] = Field(
        default_factory=dict
    )
    tiktokCbSiteAndDefaultChargePercentMap: dict[str, Any] = Field(default_factory=dict)
    tiktokLocalDefaultChargePercentMap: dict[str, float] = Field(default_factory=dict)
    siteAndDefaultPlatformSupportChargeMap: dict[str, float] = Field(
        default_factory=dict
    )
    siteAndDefaultPlatformSupportChargeCNYMap: dict[str, float] = Field(
        default_factory=dict
    )


class GetSiteDefaultSettingResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: GetSiteDefaultSettingData | None = None
    reason: str | None = None


# ---- translate_image ----


class TranslateImageUrlResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    oriImageUrl: str | None = None
    newImageUrl: str | None = None
    result: str | None = None


class TranslateImageErrorResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    failImageCount: int | None = None
    failImageUrls: list[str] = Field(default_factory=list)
    reason: str | None = None


class TranslateImageData(BaseModel):
    model_config = ConfigDict(extra="allow")
    translateImageUrlResultList: list[TranslateImageUrlResult] = Field(
        default_factory=list
    )
    translateImageUrlErrorResultList: list[TranslateImageErrorResult] = Field(
        default_factory=list
    )


class TranslateImageResult(BaseModel):
    model_config = ConfigDict(extra="allow")
    result: str
    code: str
    data: TranslateImageData | None = None
    reason: str | None = None
