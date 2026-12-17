"""妙手 ERP 开放平台 · 开放平台/商品/TK采集箱.

Endpoints:
- get_category_tree()              获取类目列表             apifox api-446814588
- get_category_metadata()           获取类目属性信息         apifox api-446814589
- get_shop_warehouse_list()         获取店铺仓库列表         apifox api-446814590
- search_collect_box_list()         获取采集箱列表           apifox api-446814591
- get_shop_collect_item_info()      获取采集箱店铺模式详情   apifox api-446814592
- save_shop_collect_item_info()      保存采集箱店铺模式详情   apifox api-446814593
- get_responsible_person_list()     获取欧盟责任人列表       apifox api-449869293
- claim_to_shop()                   认领预发布店铺           apifox api-446814594
- get_site_collect_item_info()      获取采集箱站点模式详情   apifox api-449650816
- translate_collect_item_info()     产品翻译                 apifox api-482189160
- ai_match_cid_by_shop_ids()        AI匹配类目               apifox api-482189162
- delete_collect_box_detail()       批量删除采集箱产品接口   apifox api-496804330
- ai_match_product_attribute()      AI属性匹配               apifox api-482189161
- get_brand_list()                  获取品牌列表             apifox api-497001483
- search_move_collect_list()        发布记录列表             apifox api-482189163
- get_price_template_list()         获取定价模板列表         apifox api-482189164
- get_site_default_setting()         获取各个站点的默认配置   apifox api-482189165
- translate_image()                 图片翻译                 apifox api-484286514
"""


from __future__ import annotations

from ._endpoint import MiaoshouErpClient as MiaoshouErpClient
from ._endpoint import TkCollectBoxEndpoint as TkCollectBoxEndpoint
from ._endpoint import _debug_headers as _debug_headers
from ._endpoint import _safe_validate as _safe_validate
from ._endpoint import _timer_query as _timer_query
from ._models import AiMatchCidData as AiMatchCidData
from ._models import AiMatchCidResult as AiMatchCidResult
from ._models import AiMatchProductAttributeData as AiMatchProductAttributeData
from ._models import AiMatchProductAttributeResult as AiMatchProductAttributeResult
from ._models import Any as Any
from ._models import BaseModel as BaseModel
from ._models import BrandInfo as BrandInfo
from ._models import CategoryMetadata as CategoryMetadata
from ._models import CategoryNode as CategoryNode
from ._models import ClaimToShopResult as ClaimToShopResult
from ._models import CollectBoxDetailDetail as CollectBoxDetailDetail
from ._models import CollectBoxDetailShopInfo as CollectBoxDetailShopInfo
from ._models import ConfigDict as ConfigDict
from ._models import DeleteCollectBoxDetailData as DeleteCollectBoxDetailData
from ._models import DeleteCollectBoxDetailResult as DeleteCollectBoxDetailResult
from ._models import Field as Field
from ._models import GetBrandListData as GetBrandListData
from ._models import GetBrandListResult as GetBrandListResult
from ._models import GetCategoryMetadataData as GetCategoryMetadataData
from ._models import GetCategoryMetadataResult as GetCategoryMetadataResult
from ._models import GetCategoryTreeData as GetCategoryTreeData
from ._models import GetCategoryTreeResult as GetCategoryTreeResult
from ._models import GetCollectItemInfoData as GetCollectItemInfoData
from ._models import GetPriceTemplateListData as GetPriceTemplateListData
from ._models import GetPriceTemplateListResult as GetPriceTemplateListResult
from ._models import GetResponsiblePersonListData as GetResponsiblePersonListData
from ._models import GetResponsiblePersonListResult as GetResponsiblePersonListResult
from ._models import GetShopCollectItemInfoResult as GetShopCollectItemInfoResult
from ._models import GetShopWarehouseListData as GetShopWarehouseListData
from ._models import GetShopWarehouseListResult as GetShopWarehouseListResult
from ._models import GetSiteDefaultSettingData as GetSiteDefaultSettingData
from ._models import GetSiteDefaultSettingResult as GetSiteDefaultSettingResult
from ._models import MoveCollectDetail as MoveCollectDetail
from ._models import PriceTemplateInfo as PriceTemplateInfo
from ._models import ResponsiblePerson as ResponsiblePerson
from ._models import SaveShopCollectItemInfoData as SaveShopCollectItemInfoData
from ._models import SaveShopCollectItemInfoResult as SaveShopCollectItemInfoResult
from ._models import SearchCollectBoxDetailData as SearchCollectBoxDetailData
from ._models import SearchCollectBoxDetailResult as SearchCollectBoxDetailResult
from ._models import SearchMoveCollectListData as SearchMoveCollectListData
from ._models import SearchMoveCollectListResult as SearchMoveCollectListResult
from ._models import ShopWarehouse as ShopWarehouse
from ._models import TranslateCollectItemInfoData as TranslateCollectItemInfoData
from ._models import TranslateCollectItemInfoResult as TranslateCollectItemInfoResult
from ._models import TranslateImageData as TranslateImageData
from ._models import TranslateImageErrorResult as TranslateImageErrorResult
from ._models import TranslateImageResult as TranslateImageResult
from ._models import TranslateImageUrlResult as TranslateImageUrlResult
from ._models import Warehouse as Warehouse
from ._models import annotations as annotations
