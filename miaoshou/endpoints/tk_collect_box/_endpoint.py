"""TkCollectBoxEndpoint：TK 采集箱开放平台端点方法集合。"""


from __future__ import annotations

from typing import Any

from ...miaoshou_erp_client import (
    MiaoshouErpClient,
    _safe_validate,  # type: ignore[reportMissingImports]
)
from ..collection_box import _debug_headers, _timer_query
from ._models import (
    AiMatchCidResult,
    AiMatchProductAttributeResult,
    ClaimToShopResult,
    DeleteCollectBoxDetailResult,
    GetBrandListResult,
    GetCategoryMetadataResult,
    GetCategoryTreeResult,
    GetPriceTemplateListResult,
    GetResponsiblePersonListResult,
    GetShopCollectItemInfoResult,
    GetShopWarehouseListResult,
    GetSiteDefaultSettingResult,
    SaveShopCollectItemInfoResult,
    SearchCollectBoxDetailResult,
    SearchMoveCollectListResult,
    TranslateCollectItemInfoResult,
    TranslateImageResult,
)

# ============================================================
# Endpoint class
# ============================================================


class TkCollectBoxEndpoint:
    """妙手 ERP 开放平台 · TK 采集箱 + 产品发布 + AI 公共 endpoint."""

    PATH_PREFIX = "/open/v1/product/collect_box/tiktok/collect_box"

    def __init__(self, client: MiaoshouErpClient) -> None:
        self._c = client

    # ---- api-446814588 ----

    def get_category_tree(
        self,
        *,
        site: str,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetCategoryTreeResult:
        if not site:
            raise ValueError("site must not be empty")
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/get_category_tree_by_site",
            body={"site": site},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetCategoryTreeResult)

    # ---- api-446814589 ----

    def get_category_metadata(
        self,
        *,
        cid: int,
        site: str | None = None,
        shop_ids: list[int] | None = None,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetCategoryMetadataResult:
        body: dict[str, Any] = {"cid": cid}
        if site is not None:
            body["site"] = site
        if shop_ids is not None:
            body["shopIds"] = shop_ids
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/get_category_metadata",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetCategoryMetadataResult)

    # ---- api-446814590 ----

    def get_shop_warehouse_list(
        self,
        *,
        shop_ids: list[int],
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetShopWarehouseListResult:
        if not shop_ids:
            raise ValueError("shop_ids must not be empty")
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/get_shop_warehouse_list",
            body={"shopIds": shop_ids},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetShopWarehouseListResult)

    # ---- api-446814591 ----

    def search_collect_box_list(
        self,
        *,
        page_no: int = 1,
        page_size: int = 20,
        status: str | None = None,
        source_item_id_keyword: str | None = None,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> SearchCollectBoxDetailResult:
        if page_no < 1:
            raise ValueError(f"page_no must be >= 1, got {page_no}")
        if page_size < 1 or page_size > 500:
            raise ValueError(f"page_size must be 1..500, got {page_size}")
        body: dict[str, Any] = {"pageNo": page_no, "pageSize": page_size}
        if status is not None or source_item_id_keyword is not None:
            filter_obj: dict[str, Any] = {}
            if status is not None:
                filter_obj["status"] = status
            if source_item_id_keyword is not None:
                filter_obj["sourceItemIdKeyword"] = source_item_id_keyword
            body["filter"] = filter_obj
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/search_collect_box_detail_list",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, SearchCollectBoxDetailResult)

    # ---- api-446814592 ----

    def get_shop_collect_item_info(
        self,
        *,
        detail_id: int,
        shop_id: int,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetShopCollectItemInfoResult:
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/get_shop_collect_item_info",
            body={"detailId": detail_id, "shopId": shop_id},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetShopCollectItemInfoResult)

    # ---- api-446814593 ----

    def save_shop_collect_item_info(
        self,
        *,
        oss_md5: str,
        detail_id: int,
        shop_id: int,
        shop_collect_item_info: dict[str, Any],
        timer_token: str | None = None,
        debug: bool = False,
    ) -> SaveShopCollectItemInfoResult:
        """保存采集箱店铺模式详情.

        Args:
            shop_collect_item_info: 完整的 shopCollectItemInfo 字典
                （含 title/notes/imgUrls/weight/packageLength/.../skuMap/skuPropertyList/...）
        """
        body: dict[str, Any] = {
            "ossMd5": oss_md5,
            "shopCollectItemInfo": shop_collect_item_info,
            "detailId": detail_id,
            "shopId": shop_id,
        }
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/save_shop_collect_item_info",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, SaveShopCollectItemInfoResult)

    # ---- api-449869293 ----

    def get_responsible_person_list(
        self,
        *,
        shop_id: int,
        refresh: int = 0,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetResponsiblePersonListResult:
        if refresh not in (0, 1):
            raise ValueError(f"refresh must be 0 or 1, got {refresh}")
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/get_responsible_person_list",
            body={"shopId": shop_id, "refresh": refresh},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetResponsiblePersonListResult)

    # ---- api-446814594 ----

    def claim_to_shop(
        self,
        *,
        shop_ids: list[int],
        detail_ids: list[int],
        timer_token: str | None = None,
        debug: bool = False,
    ) -> ClaimToShopResult:
        if not shop_ids:
            raise ValueError("shop_ids must not be empty")
        if len(shop_ids) > 200:
            raise ValueError(f"shop_ids max 200, got {len(shop_ids)}")
        if not detail_ids:
            raise ValueError("detail_ids must not be empty")
        if len(detail_ids) > 200:
            raise ValueError(f"detail_ids max 200, got {len(detail_ids)}")
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/claim_to_shop",
            body={"shopIds": shop_ids, "detailIds": detail_ids},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, ClaimToShopResult)

    # ---- api-449650816 ----

    def get_site_collect_item_info(
        self,
        *,
        detail_id: int,
        site: str,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetShopCollectItemInfoResult:
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/get_site_collect_item_info",
            body={"detailId": detail_id, "site": site},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetShopCollectItemInfoResult)

    # ---- api-482189160 ----

    def translate_collect_item_info(
        self,
        *,
        source_language: str,
        target_language: str,
        collect_item_info: dict[str, Any],
        is_translate_sku_item_num: int,
        is_translate_sku_property: int,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> TranslateCollectItemInfoResult:
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/translate_collect_item_info",
            body={
                "sourceLanguage": source_language,
                "targetLanguage": target_language,
                "collectItemInfo": collect_item_info,
                "isTranslateSkuItemNum": is_translate_sku_item_num,
                "isTranslateSkuProperty": is_translate_sku_property,
            },
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, TranslateCollectItemInfoResult)

    # ---- api-482189162 ----

    def ai_match_cid_by_shop_ids(
        self,
        *,
        collect_box_detail_id: int,
        shop_ids: list[int],
        timer_token: str | None = None,
        debug: bool = False,
    ) -> AiMatchCidResult:
        if not shop_ids:
            raise ValueError("shop_ids must not be empty")
        if len(shop_ids) > 3:
            raise ValueError(f"shop_ids max 3, got {len(shop_ids)}")
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/ai_match_cid_by_shop_ids",
            body={"collectBoxDetailId": collect_box_detail_id, "shopIds": shop_ids},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, AiMatchCidResult)

    # ---- api-496804330 ----

    def delete_collect_box_detail(
        self,
        *,
        detail_ids: list[int],
        timer_token: str | None = None,
        debug: bool = False,
    ) -> DeleteCollectBoxDetailResult:
        if not detail_ids:
            raise ValueError("detail_ids must not be empty")
        if len(detail_ids) > 200:
            raise ValueError(f"detail_ids max 200, got {len(detail_ids)}")
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/delete_collect_box_detail",
            body={"detailIds": detail_ids},
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, DeleteCollectBoxDetailResult)

    # ---- api-482189161 ----

    def ai_match_product_attribute(
        self,
        *,
        collect_box_detail_id: int,
        cid: str,
        site: str,
        product_attributes: list[dict[str, Any]],
        shop_ids: list[int] | None = None,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> AiMatchProductAttributeResult:
        body: dict[str, Any] = {
            "collectBoxDetailId": collect_box_detail_id,
            "cid": cid,
            "site": site,
            "productAttributes": product_attributes,
        }
        if shop_ids is not None:
            body["shopIds"] = shop_ids
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/ai_match_product_attribute",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, AiMatchProductAttributeResult)

    # ---- api-497001483 ----

    def get_brand_list(
        self,
        *,
        shop_id: int,
        brand_name: str | None = None,
        next_page_token: str | None = None,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetBrandListResult:
        body: dict[str, Any] = {"shopId": shop_id}
        if brand_name is not None:
            body["brandName"] = brand_name
        if next_page_token is not None:
            body["nextPageToken"] = next_page_token
        payload = self._c._call_erp(
            path=f"{self.PATH_PREFIX}/get_brand_list",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetBrandListResult)

    # ---- api-482189163 ----

    def search_move_collect_list(
        self,
        *,
        page_no: int = 1,
        page_size: int = 20,
        status: str | None = None,
        item_id: str | None = None,
        source_item_id: str | None = None,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> SearchMoveCollectListResult:
        if page_no < 1:
            raise ValueError(f"page_no must be >= 1, got {page_no}")
        if page_size < 1 or page_size > 20:
            raise ValueError(f"page_size must be 1..20, got {page_size}")
        body: dict[str, Any] = {"pageNo": page_no, "pageSize": page_size}
        if status is not None or item_id is not None or source_item_id is not None:
            filter_obj: dict[str, Any] = {}
            if status is not None:
                filter_obj["status"] = status
            if item_id is not None:
                filter_obj["itemId"] = item_id
            if source_item_id is not None:
                filter_obj["sourceItemId"] = source_item_id
            body["filter"] = filter_obj
        payload = self._c._call_erp(
            path="/open/v1/product/collect_box/tiktok/move_collect/search_move_collect_list",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, SearchMoveCollectListResult)

    # ---- api-482189164 ----

    def get_price_template_list(
        self,
        *,
        page_no: int = 1,
        page_size: int = 20,
        name: str | None = None,
        site: str | None = None,
        site_type: str | None = None,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetPriceTemplateListResult:
        if page_no < 1:
            raise ValueError(f"page_no must be >= 1, got {page_no}")
        if page_size < 1 or page_size > 20:
            raise ValueError(f"page_size must be 1..20, got {page_size}")
        body: dict[str, Any] = {"pageNo": page_no, "pageSize": page_size}
        if name is not None:
            body["name"] = name
        if site is not None:
            body["site"] = site
        if site_type is not None:
            body["siteType"] = site_type
        payload = self._c._call_erp(
            path="/open/v1/product/collect_box/tiktok/price_template/get_price_template_list",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetPriceTemplateListResult)

    # ---- api-482189165 ----

    def get_site_default_setting(
        self,
        *,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> GetSiteDefaultSettingResult:
        payload = self._c._call_erp(
            path="/open/v1/product/collect_box/tiktok/price_template/get_site_default_setting",
            body=None,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, GetSiteDefaultSettingResult)

    # ---- api-484286514 ----

    def translate_image(
        self,
        *,
        image_urls: list[str],
        source_lang: str,
        target_lang: str,
        translate_platform: str,
        no_translate_image_text_options: list[str] | None = None,
        timer_token: str | None = None,
        debug: bool = False,
    ) -> TranslateImageResult:
        body: dict[str, Any] = {
            "imageUrls": image_urls,
            "sourceLang": source_lang,
            "targetLang": target_lang,
            "translatePlatform": translate_platform,
        }
        if no_translate_image_text_options is not None:
            body["noTranslateImageTextOptions"] = no_translate_image_text_options
        payload = self._c._call_erp(
            path="/open/v1/product/common/translate/translate_image",
            body=body,
            query=_timer_query(timer_token),
            extra_headers=_debug_headers(debug),
        )
        return _safe_validate(payload, TranslateImageResult)
