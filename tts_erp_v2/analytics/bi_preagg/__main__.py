"""`python -m tts_erp_v2.analytics.bi_preagg` 的命令行入口。

拆分前该入口是模块尾部的 ``if __name__ == "__main__"`` 守卫；包目录下 `-m`
只执行本文件，因此把同一调用放到这里，保持 systemd 与一次性回填命令不变。
"""

from __future__ import annotations

from . import main

if __name__ == "__main__":
    raise SystemExit(main())
