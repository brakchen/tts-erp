"""作业名、上游端点、分页与时间常量。"""


from __future__ import annotations

import logging
from datetime import timedelta
from zoneinfo import ZoneInfo

log = logging.getLogger("tts_erp_v2.jobs.miaoshou.packages")


JOB_NAME = "miaoshou.packages"


DETAIL_JOB_NAME = "miaoshou.package_detail"


SEARCH_ENDPOINT = "miaoshou.package.search_package_list"


DETAIL_ENDPOINT = "miaoshou.package.get_package_info"


SEARCH_PATH = "/open/v1/order/package/fetch/search_package_list"


DETAIL_PATH = "/open/v1/order/package/fetch/get_package_info"


RESOURCE = "packages"


PAGE_SIZE = 100


MAX_PAGES = 1000


_CURSOR_OVERLAP = timedelta(minutes=5)


_MIAOSHOU_TZ = ZoneInfo("Asia/Shanghai")
