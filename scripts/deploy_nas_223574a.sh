#!/usr/bin/env bash
# NAS 部署 + 三层验收（S-20261201-night）
#
# 用法：bash scripts/deploy_nas_223574a.sh
#
# 设计原则：每一层单独验，不用上层绿灯推断下层
#   1 健康     —— 服务起来、数据还在
#   2 容器内代码 —— 文件到了 ≠ 生效（必须查容器里那份）
#   3 真实调用 —— 函数在容器里跑得通
#
# 安全：重建前必须 active_count=0，否则会打断正在录的直播。

set -uo pipefail

NAS_HOST="${NAS_HOST:-nas}"
NAS_DIR="/vol1/1000/docker/wxlive-nas"
BASE="http://192.168.68.49:8910"
COMPOSE="docker/docker-compose.yml"

say() { printf '\n\033[1m== %s ==\033[0m\n' "$*"; }
ok()  { printf '  ✅ %s\n' "$*"; }
bad() { printf '  ❌ %s\n' "$*"; FAILED=1; }
FAILED=0

say "0. 前置检查：不能有正在录制的任务"
ACTIVE=$(curl -s --noproxy '*' -m 10 "$BASE/api/health" \
  | python -c "import json,sys; print(json.load(sys.stdin)['active_count'])" 2>/dev/null || echo "?")
if [ "$ACTIVE" != "0" ]; then
  bad "active_count=$ACTIVE（必须为 0 才能重建，否则会打断录制）"
  exit 2
fi
ok "active_count=0，可以安全重建"

BEFORE_JOBS=$(curl -s --noproxy '*' -m 10 "$BASE/api/health" \
  | python -c "import json,sys; print(json.load(sys.stdin)['job_count'])")

say "1. 重建镜像并重启容器"
ssh "$NAS_HOST" "cd $NAS_DIR && printf '%s\n' 'c@20161213' | sudo -S -p '' docker compose -f $COMPOSE up -d --build" 2>&1 | tail -15
if [ $? -ne 0 ]; then bad "compose 返回非零"; fi

say "2. 等待服务就绪（最多 90s）"
for i in $(seq 1 30); do
  H=$(curl -s --noproxy '*' -m 5 "$BASE/api/health" 2>/dev/null)
  if [ -n "$H" ]; then echo "$H" | grep -q '"ok":true' && break; fi
  sleep 3
done

say "3. 第一层：健康 + 数据完整性"
H=$(curl -s --noproxy '*' -m 10 "$BASE/api/health")
echo "  $H"
echo "$H" | grep -q '"ok":true' && ok "health ok" || bad "health 不 ok"
AFTER_JOBS=$(echo "$H" | python -c "import json,sys; print(json.load(sys.stdin)['job_count'])" 2>/dev/null || echo "?")
if [ "$AFTER_JOBS" = "$BEFORE_JOBS" ]; then
  ok "job_count 未减少（$BEFORE_JOBS → $AFTER_JOBS）"
else
  bad "job_count 变化：$BEFORE_JOBS → $AFTER_JOBS"
fi

say "4. 第二层：容器内代码（文件到了 ≠ 生效）"
ssh "$NAS_HOST" "printf '%s\n' 'c@20161213' | sudo -S -p '' docker exec wxlive-nas sh -c '
  echo \"classify_stream_end: \$(grep -c classify_stream_end /app/wxlive/nas_runner.py)\"
  echo \"last_heartbeat_log: \$(grep -c last_heartbeat_log /app/wxlive/nas_runner.py)\"
  echo \"titling.py: \$(test -f /app/wxlive/titling.py && echo yes || echo no)\"
  echo \"digestcheck.py: \$(test -f /app/wxlive/digestcheck.py && echo yes || echo no)\"
  echo \"bak files: \$(ls /app/wxlive/*.bak* 2>/dev/null | wc -l)\"
'" 2>&1 | grep -v '^\[sudo'

say "5. 第三层：容器内真实调用"
ssh "$NAS_HOST" "printf '%s\n' 'c@20161213' | sudo -S -p '' docker exec wxlive-nas python -c '
from wxlive.nas_runner import classify_stream_end, annotate_stream_loss
from wxlive import titling

# 真实场次的末句（本轮从 NAS 产物取出的原文）
assert classify_stream_end(\"好，各位家长，那我们今天直播就到这里哈，好，再见。\") == \"farewell\"
assert classify_stream_end(\"然后我们明天早上8点不见不散。\") == \"farewell\"
assert classify_stream_end(\"那家长我们今天。\") == \"truncated\"
assert classify_stream_end(\"\") == \"unknown\"

# 主动停止不能被追问
t = \"用户手动停止录制\"
assert annotate_stream_loss(\"user_stop\", t, 0.05, 0.002, \"那家长我们今天。\") == t

# 标题格式
assert titling.build_title(\"2026-12-01\", \"老胡侃升学\", \"热门民办盘点\") == \"2026-12-01 老胡侃升学 - 热门民办盘点\"
print(\"ALL_RUNTIME_CHECKS_PASSED\")
'" 2>&1 | grep -v '^\[sudo'

say "结果"
if [ "$FAILED" = "0" ]; then
  ok "三层验收全部通过"
  exit 0
else
  bad "有检查未通过，见上方"
  exit 1
fi
