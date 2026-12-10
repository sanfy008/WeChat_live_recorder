"""跨场实体档案的便捷入口（等价于 `python -m wxlive.insights`）。

    # 看会抽哪些场次、各多少字（不调 LLM、不写文件）
    python scripts/build_insights.py build --all --dry-run

    # 真跑（默认读 WXLIVE_OUTPUT_DIR 或 ./data）
    python scripts/build_insights.py build --all

    # 只重跑一个实体，忽略缓存
    python scripts/build_insights.py build --entity 华实 --force

    # 用当前产物复核已落盘断言（产物被改过/被重跑过时会报出来）
    python scripts/build_insights.py verify --all

NAS 上跑法（宿主机 python3，不需要重建容器）：

    cd /vol1/1000/docker/wxlive-nas
    python3 -m wxlive.insights build --all --data-dir docker/data

设计说明见 docs/跨场实体档案-设计.md。
"""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from wxlive.insights.cli import main  # noqa: E402

if __name__ == "__main__":
    sys.exit(main())
