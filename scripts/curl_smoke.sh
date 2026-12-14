#!/usr/bin/env bash
set -euo pipefail

BASE_URL="${BASE_URL:-http://127.0.0.1:8000}"

echo "==> 1. Healthz check"
curl -sf "$BASE_URL/healthz"
echo ""

echo "==> 2. Create agent session (AC1)"
SESS_JSON=$(curl -sf -X POST "$BASE_URL/api/v1/agent/sessions" \
  -H "Content-Type: application/json" \
  -d '{"source_channel":"poster_qr_smoke","city":"测试市","consent_version":"v2026.1"}')
SID=$(echo "$SESS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['session_id'])")
TOK=$(echo "$SESS_JSON" | python3 -c "import sys,json; print(json.load(sys.stdin)['session_token'])")
echo "Session created: $SID"

echo "==> 3. Complete all 7 enrollment fields via curl"
for MSG in "我叫王小骑" "91年5月" "住晴岚区云杉街道附近" "全职" "自带电动车" "3天内可到岗" "跑过半年外卖"; do
  RESP=$(curl -sf -X POST "$BASE_URL/api/v1/agent/sessions/$SID/messages" \
    -H "Content-Type: application/json" \
    -H "X-Session-Token: $TOK" \
    -d "{\"text\":\"$MSG\"}")
  DONE=$(echo "$RESP" | python3 -c "import sys,json; d=json.load(sys.stdin); print(f\"{d['progress']['done']}/{d['progress']['total']} actions={d['actions']}\")")
  echo "  Sent '$MSG' -> progress $DONE"
done

echo "==> 4. Verify final progress 7/7 & structured candidate"
echo "$RESP" | python3 -c "import sys,json; d=json.load(sys.stdin); assert d['progress']['done']==7; assert 'show_stations' in d['actions']; assert d['candidate']['birth_ym']=='1991-05'; assert d['candidate']['job_type']=='fulltime'; assert d['candidate']['has_ebike'] is True; print('AC1 CURL SMOKE PASSED:', d['candidate']['name_masked'], d['candidate']['area_text'])"
