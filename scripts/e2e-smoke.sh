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
# 不启动服务，不读任何环境文件。JSON 解析固定使用 UTF-8。
# 来源目录下每个一级子目录里的文件都会上传（预期其中扫描件 F12 返回 415，记录不算失败）。
#
# 编译没成功（请求失败、报告读不到、status 不是 completed、没发布、新增文章零篇）时脚本
# 以非零退出，报告原样留在结果目录里，提问一步不做（#210）：编译失败以后再提问只会
# 白耗 token，答案也没有依据。
#
# 题目清单（#229）：QUESTIONS 与 expected.md 的编号一一对应，改 expected.md 时要一起改；
# 题目文本写在 question_text() 里，按编号给出。题目内容不参与分隔符拆分。
set -eu

BASE=${1:?用法: e2e-smoke.sh <服务地址> <库编号> <来源目录> <结果目录>}
LIB=${2:?缺库编号}
SRC=${3:?缺来源目录}
OUT=${4:?缺结果目录}

mkdir -p "$OUT"

# 提问的题目清单（题号=expected.md 的编号）
QUESTIONS='Q01 Q06 Q09 Q11 Q13 Q15 Q18 Q20'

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
  python3 -I -X utf8 -c 'import sys,urllib.parse; print(urllib.parse.quote(sys.argv[1]))' "$1"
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
compile="$OUT/compile-1.json"
: > "$compile"
if ! compile_code=$(curl -sS -w '%{http_code}' -X POST "$BASE/v1/libraries/$LIB/wiki/generate" \
  -H 'Content-Type: application/json' -d '{}' -o "$compile"); then
  echo "编译请求失败，已收到的内容保存在 $compile" >&2
  exit 1
fi
if [ "$compile_code" != "200" ]; then
  echo "编译请求返回 HTTP $compile_code，报告在 $compile" >&2
  exit 1
fi
python3 -I -X utf8 -c '
import json, sys
try:
    with open(sys.argv[1], encoding="utf-8") as stream:
        report = json.load(stream)
except (ValueError, OSError):
    sys.exit("编译报告不可读：" + sys.argv[1])
if not isinstance(report, dict) or not isinstance(report.get("articles"), list):
    sys.exit("无法识别编译报告：" + sys.argv[1])
created = sum(isinstance(row, dict) and row.get("action") == "create" for row in report["articles"])
print(report.get("status"), "新增文章", created, "run", report.get("run_id"))
if report.get("status") != "completed" or report.get("published") is not True or not created:
    sys.exit("编译未成功发布新文章：" + str(report.get("failure_reason") or sys.argv[1]))
' "$compile"

echo "== 提问 =="
failed=0
for q in $QUESTIONS; do
  text=$(question_text "$q")
  payload=$(python3 -I -X utf8 -c 'import json,sys; print(json.dumps({"question": sys.argv[1]}))' "$text")
  answer="$OUT/ask-$q.json"
  : > "$answer"
  if ! code=$(curl -sS -w '%{http_code}' -X POST "$BASE/v1/libraries/$LIB/ask" \
      -H 'Content-Type: application/json' -d "$payload" -o "$answer") || [ "$code" != "200" ]; then
    echo "$q 提问请求失败，HTTP $code，报告在 $answer" >&2
    failed=1
    continue
  fi
  if ! python3 -I -X utf8 -c '
import json, sys
with open(sys.argv[1], encoding="utf-8") as stream:
    row = json.load(stream)
if not isinstance(row, dict):
    sys.exit("未知问答报告")
refs = row.get("references")
print(sys.argv[2], row.get("grounding_status"), len(refs) if isinstance(refs, list) else 0)
if not (row.get("grounding_status") == "grounded" and row.get("run_ok") is True
        and isinstance(row.get("answer"), str) and row["answer"].strip()
        and isinstance(refs, list) and refs):
    sys.exit("未得到有依据的回答：" + sys.argv[1])
' "$answer" "$q"; then
    failed=1
  fi
done
exit "$failed"
