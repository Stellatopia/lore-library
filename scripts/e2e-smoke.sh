#!/bin/sh
# e2e 冒烟：对着一个已经在跑的 LoreLibrary 服务，建不了库（库要事先建好），
# 只做能机械做的三步：逐个上传来源、编译、按固定题目清单提问。
# 核对答案对不对、行号对不对由人来做，脚本不做。
#
# 用法：
#   sh scripts/e2e-smoke.sh <服务地址> <库编号> <来源目录> <结果目录>
# 例：
#   sh scripts/e2e-smoke.sh http://127.0.0.1:8000 <库编号> \
#     ~/.local/share/stellatopia/e2e/sources /tmp/e2e-smoke-out
#
# 不启动服务，不读任何环境文件。JSON 解析用 python3 -I。
# 来源目录下每个一级子目录里的文件都会上传（预期其中扫描件 F12 返回 415，记录不算失败）。
#
# 编译没成功（请求失败、报告读不到、status 不是 completed、没发布、文章零篇）时脚本
# 以非零退出，报告原样留在结果目录里，提问一步不做（#210）：编译失败以后再提问只会
# 白耗 token，答案也没有依据。
#
# 题目清单（#229）：QUESTIONS 与 expected.md 的编号一一对应，改 expected.md 时要一起改；
# 题目文本写在 question_text() 里，按编号给出。清单放在一处，IFS 只在拆分时局部改。
set -eu

BASE=${1:?用法: e2e-smoke.sh <服务地址> <库编号> <来源目录> <结果目录>}
LIB=${2:?缺库编号}
SRC=${3:?缺来源目录}
OUT=${4:?缺结果目录}

mkdir -p "$OUT"

# 提问的题目清单（题号=expected.md 的编号）
QUESTIONS='Q01|Q06|Q09|Q11|Q13|Q15|Q18|Q20'

question_text() {
  case "$1" in
    Q01) echo "按企业会计准则第 30 号，财务报表至少包括哪几部分？" ;;
    Q06) echo "年报里，对占营业收入或营业利润 10% 以上的行业、产品、地区、销售模式，要披露什么？数据变动多少要说明原因？" ;;
    Q09) echo "总资产周转率的分母是“总资产”还是“平均总资产”？" ;;
    Q11) echo "“agent”怎么定义？" ;;
    Q13) echo "一个会话里最多能同时跑多少个子 agent？" ;;
    Q15) echo "MCP 里，工具的错误怎么报告？" ;;
    Q18) echo "要评估一个“读年报、回答财务问题”的 agent，评估集该怎么设计？" ;;
    Q20) echo "让 agent 读一整份几十页的年报时，怎样控制上下文、防止被内容带偏？" ;;
    *) return 1 ;;
  esac
}

urlencode() {
  python3 -I -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$1"
}

echo "== 上传来源 ==" > "$OUT/upload.log"
n201=0; n415=0; nother=0
for dir in "$SRC"/*/; do
  [ -d "$dir" ] || continue
  for f in "$dir"*; do
    [ -f "$f" ] || continue
    name=$(urlencode "$(basename "$f")")
    code=$(curl -s -o "$OUT/upload-last.json" -w '%{http_code}' -X POST \
      "$BASE/v1/libraries/$LIB/sources?filename=$name" \
      -H 'Content-Type: application/octet-stream' --data-binary @"$f")
    echo "$(basename "$f") $code" >> "$OUT/upload.log"
    case "$code" in
      201) n201=$((n201+1)) ;;
      415) n415=$((n415+1)) ;;
      *) nother=$((nother+1)) ;;
    esac
  done
done
echo "上传汇总：201=$n201 415=$n415 其他=$nother（明细见 upload.log）"

echo "== 编译（同步，可能要十几分钟到半小时以上）=="
compile_code=$(curl -s -w '%{http_code}' -X POST "$BASE/v1/libraries/$LIB/wiki/generate" \
  -H 'Content-Type: application/json' -d '{}' -o "$OUT/compile-1.json")
fail_compile() {  # 编译没成：报告保留在结果目录，非零退出，提问不做（#210）
  echo "编译没成：$1（HTTP $compile_code；报告在 $OUT/compile-1.json）" >&2
  exit 1
}
[ "$compile_code" = "200" ] || fail_compile "编译请求返回了 $compile_code"
[ -s "$OUT/compile-1.json" ] || fail_compile "报告是空的"
compile_summary=$(python3 -I -c '
import json, sys
try:
    r = json.load(open(sys.argv[1]))
except (ValueError, OSError):
    print("report-unreadable"); sys.exit()
print(r.get("status"), "published" if r.get("published") else "not-published",
      len(r.get("articles") or []), r.get("duration_s"), r.get("model_calls"), r.get("run_id"))
' "$OUT/compile-1.json")
echo "$compile_summary"
[ "$compile_summary" != "report-unreadable" ] || fail_compile "报告不是合法的 JSON"
# shellcheck disable=SC2086
set -- $compile_summary
status=$1; published=$2; articles=$3
[ "$status" = "completed" ] || fail_compile "status=$status（failure_reason=$(python3 -I -c 'import json,sys; print(json.load(open(sys.argv[1])).get("failure_reason"))' "$OUT/compile-1.json" 2>/dev/null)）"
[ "$published" = "published" ] || fail_compile "编译完成但没有发布"
[ "$articles" -ge 1 ] || fail_compile "编译完成但文章零篇"

echo "== 提问 =="
for q in $(echo "$QUESTIONS" | tr '|' ' '); do
  text=$(question_text "$q") || continue
  curl -s -X POST "$BASE/v1/libraries/$LIB/ask" \
    -H 'Content-Type: application/json' \
    -d "$(python3 -I -c 'import json,sys; print(json.dumps({"question": sys.argv[1]}, ensure_ascii=False))' "$text")" \
    -o "$OUT/ask-$q.json"
  python3 -I -c 'import json,sys; r=json.load(open(sys.argv[1])); print(sys.argv[2], r.get("grounding_status"), len(r.get("references") or []))' "$OUT/ask-$q.json" "$q"
done
