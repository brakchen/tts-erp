# 汇率的读写边界

上游按请求计费。同步任务按数据源的刷新时间决定是否拉取，报表固定快照以便复核，过期数据需要保留时效标记。重复拉取同一版本不会生成新的汇率版本。

[同步与幂等](../../tests/fx/test_sync.py) · [缓存换算与舍入](../../tests/fx/test_rates.py) · [HTTP 合同](../../tests/api/test_fx_api.py) · [上游访问检查](../../scripts/check_repo_rules.py)
