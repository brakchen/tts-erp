from __future__ import annotations

from tts_erp_v2.plugin.alibaba.procurement_coverage import _platform_of


def test_accepts_miaoshou_alibaba_platform_alias():
    assert _platform_of("5127000000000000000", "1688妙手") == "1688"
