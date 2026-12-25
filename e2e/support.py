"""Gates, the no-cookie verification client and step bookkeeping of the browser scenario.

The scenario follows the pages of the service. This module only holds the checks outside the
browser: the environment gate, the isolation check run before any write, read-only HTTP reads of
the same service without a cookie, and the record of which step failed first.
"""

from __future__ import annotations

import os
import re
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import httpx

LIVE_ENV = "LORE_E2E_LIVE"
BASE_URL_ENV = "LORE_E2E_BASE_URL"
COMPILE_TIMEOUT_ENV = "LORE_E2E_COMPILE_TIMEOUT_S"
ASK_TIMEOUT_ENV = "LORE_E2E_ASK_TIMEOUT_S"
STEP_TIMEOUT_S = 30
DEFAULT_COMPILE_TIMEOUT_S = 600
DEFAULT_ASK_TIMEOUT_S = 300

FILES_STORAGE_TITLE = "LoreLibrary on-disk library API"
STEPS = (
    "1. 建库",
    "2. 上传并打开来源",
    "3. 编译",
    "4. 打开文章",
    "5. 检索",
    "6. 提问",
    "7. 点出处",
)

SOURCE_FILE = Path(__file__).resolve().parent / "fixtures" / "zheron252q-stock.md"
SEARCH_WORD = "zheron252q"
QUESTION = "zheron252q 的库存是多少罐，盘点日期是哪天，库房代号是什么？"
EXPECTED_STOCK = "37"
EXPECTED_UNIT = "罐"
EXPECTED_DATE = "2032-04-18"
EXPECTED_WAREHOUSE = "b7"
REQUIRED_FACTS = ("stock", "date", "warehouse")
WIKI_SKELETON_FILES = 5  # wiki/_index.md and one _index.md in each of the four category directories


class IsolationError(RuntimeError):
    """The target or isolation condition could not be confirmed before any write."""


def skip_reason(environ=None):
    """Why the scenario does not run, or None when ``LORE_E2E_LIVE`` is on."""
    environ = os.environ if environ is None else environ
    if environ.get(LIVE_ENV) != "1":
        return (
            f"未设置 {LIVE_ENV}=1：这条场景只在本机真实服务、真实模型和浏览器上真跑，"
            "普通测试和 CI 默认跳过；见 e2e/README.md"
        )
    return None


def validate_base_url(raw):
    """The normalized ``http://127.0.0.1:<port>`` address, or ``IsolationError``."""
    if not raw:
        raise IsolationError(f"{LIVE_ENV}=1，但 {BASE_URL_ENV} 没有设置")
    try:
        parts = urlsplit(raw.strip())
        port = parts.port
    except ValueError as error:
        raise IsolationError(f"{BASE_URL_ENV} 不是合法的地址：{raw!r}（{error}）") from None
    if parts.scheme not in ("http", "https"):
        raise IsolationError(f"{BASE_URL_ENV} 必须是 http(s) 地址：{raw!r}")
    if parts.username is not None or parts.password is not None:
        raise IsolationError(f"{BASE_URL_ENV} 不能带用户名或密钥：{raw!r}")
    if parts.hostname != "127.0.0.1":
        raise IsolationError(f"{BASE_URL_ENV} 必须指向 127.0.0.1，实际是 {parts.hostname!r}")
    if port is None:
        raise IsolationError(f"{BASE_URL_ENV} 必须写清端口：{raw!r}")
    if parts.path not in ("", "/") or parts.query or parts.fragment:
        raise IsolationError(f"{BASE_URL_ENV} 只能指向服务根地址：{raw!r}")
    return f"{parts.scheme}://127.0.0.1:{port}"


def resolve_link(base_url, href):
    """Resolve a page link against the configured service address.

    The host comes only from ``base_url``; without it the link is refused with the reason
    instead of falling back to a placeholder host.
    """
    if not base_url:
        raise IsolationError(f"解析相对链接需要 {BASE_URL_ENV} 配置的目标地址，不能使用占位 host")
    return urljoin(base_url, href)


def timeout_seconds(environ, name, default):
    """One positive whole number of seconds from the environment, or the default."""
    raw = environ.get(name)
    if raw is None or raw == "":
        return default
    if not re.fullmatch(r"[0-9]+", raw) or int(raw) <= 0:
        raise IsolationError(f"{name} 必须是正整数秒，实际是 {raw!r}")
    return int(raw)


@dataclass(frozen=True)
class LiveTarget:
    """One confirmed loopback service and its separate no-cookie reader."""

    base_url: str
    compile_timeout_s: int
    ask_timeout_s: int
    verifier: Verifier


class Verifier:
    """Reads the backend of the same service without the browser's cookies or storage."""

    def __init__(self, base_url):
        self.base_url = base_url
        self.client = httpx.Client(
            base_url=base_url,
            cookies=httpx.Cookies(),
            trust_env=False,
            timeout=httpx.Timeout(30.0),
        )

    def close(self):
        self.client.close()

    def get(self, path, *, params=None, expected=200):
        """GET ``path`` without a cookie; assert the expected status."""
        assert not self.client.cookies, "验证客户端不应持有 Cookie"
        response = self.client.get(path, params=params, headers={"Accept": "application/json"})
        self.client.cookies.clear()
        assert response.status_code == expected, (
            f"后端读取 {path} 期望 {expected}，实际 {response.status_code}：{response.text[:500]}"
        )
        return response

    def get_json(self, path, *, params=None, expected=200):
        return self.get(path, params=params, expected=expected).json()

    def get_text(self, path, *, params=None, expected=200):
        return self.get(path, params=params, expected=expected).text

    def run(self, run_id):
        """The processing record written by this service for ``run_id``."""
        return self.get_json(f"/v1/runs/{run_id}")

    def source_lines(self, library_id, source_id, start_line, end_line):
        """The body lines of a source as the read-back API reports them."""
        return self.get_json(
            f"/v1/libraries/{library_id}/sources/{source_id}/content",
            params={"start_line": start_line, "end_line": end_line},
        )


def make_verifier(base_url):
    return Verifier(base_url)


def confirm_target(base_url, verifier, environ):
    """Confirm the service and isolation before any page writes.

    The target is the ``files`` storage contract, the page answers, the root holds no library at
    all, and both timeout settings are usable. Anything else stops before the first write.
    """
    try:
        document = verifier.get_json("/openapi.json")
        title = document.get("info", {}).get("title")
        if title != FILES_STORAGE_TITLE:
            raise IsolationError(
                f"目标服务不是 files 存储的契约（info.title 是 {title!r}，期望 {FILES_STORAGE_TITLE!r}）"
            )
        page = verifier.get_text("/page/libraries")
        if "知识库" not in page or "还没有库。" not in page:
            raise IsolationError("目标服务的库列表不是空库页面")
        listing = verifier.get_json("/v1/libraries", params={"status": "all", "limit": 100})
        if listing.get("items") or listing.get("next_offset") is not None:
            raise IsolationError(
                "隔离条件不满足：目标服务已有库 "
                f"{[item.get('name') for item in listing.get('items') or []]}；请起一个空根目录的新服务"
            )
        compile_timeout_s = timeout_seconds(environ, COMPILE_TIMEOUT_ENV, DEFAULT_COMPILE_TIMEOUT_S)
        ask_timeout_s = timeout_seconds(environ, ASK_TIMEOUT_ENV, DEFAULT_ASK_TIMEOUT_S)
    except IsolationError:
        raise
    except (httpx.HTTPError, AssertionError, ValueError) as error:
        raise IsolationError(f"目标服务不可用或响应不符：{error}") from error
    return LiveTarget(base_url, compile_timeout_s, ask_timeout_s, verifier)


class StepLedger:
    """The seven steps: which passed, which failed first, and which were not reached."""

    def __init__(self, steps):
        self.steps = tuple(steps)
        self.state = {step: "未到达" for step in self.steps}
        self.failed = None

    @contextmanager
    def step(self, name):
        self.state[name] = "进行中"
        try:
            yield
        except BaseException:
            self.state[name] = "失败"
            if self.failed is None:
                self.failed = name
            raise
        else:
            self.state[name] = "通过"

    def report(self):
        lines = [f"第一个失败点：{self.failed or '无'}"]
        lines.extend(f"  {name}：{self.state[name]}" for name in self.steps)
        return "\n".join(lines)


def count_body_lines(text):
    """Lines of an upload body as the service counts them: LF ends a line, a trailing LF none."""
    lines = text.split("\n")
    if text.endswith("\n"):
        lines = lines[:-1]
    return len(lines)


def body_lines(text):
    lines = text.split("\n")
    return lines[:-1] if text.endswith("\n") else lines


# -- what the scenario accepts as the answer and its evidence ----------------------------------

STOCK_CLAIM = re.compile(
    r"(?<![\d.])(\d+(?:\.\d+)?)\s*(罐|瓶|箱|斤|件|袋|盒|桶|吨|克|千克|公斤|升|个)(?![\dA-Za-z])"
)
DATE_CLAIM = re.compile(r"(?<![\d-])(\d{4}-\d{2}-\d{2})(?![\d-])")
DATE_PREFIX = re.compile(r"\A\s*(\d{4}-\d{2}-\d{2})[:：。]")
WAREHOUSE_CLAIM = re.compile(r"(?<![A-Za-z0-9])b(\d+)(?![A-Za-z0-9])", re.IGNORECASE)
MARKER = re.compile(r"\[E([0-9]{1,3})\]")
SENTENCE_BREAK = re.compile(r"[。！？!?；;\n]")


def _stock_claims(text):
    return [(match.group(1), match.group(2)) for match in STOCK_CLAIM.finditer(text)]


def _date_matches(text):
    """DATE_CLAIM matches outside an answer-date prefix ``YYYY-MM-DD:``/``YYYY-MM-DD。`` at the start."""
    prefix = DATE_PREFIX.match(text)
    prefix_span = prefix.span(1) if prefix else None
    for match in DATE_CLAIM.finditer(text):
        if match.span(1) != prefix_span:
            yield match


def _date_claims(text):
    return [match.group(1) for match in _date_matches(text)]


def _warehouse_claims(text):
    return [f"b{match.group(1)}".lower() for match in WAREHOUSE_CLAIM.finditer(text)]


def check_answer_facts(answer, *, label="答案"):
    """The answer states exactly the stock, the date and the warehouse of the synthetic source.

    An answer-date prefix ``YYYY-MM-DD:``/``YYYY-MM-DD：``/``YYYY-MM-DD。`` at the start is an
    answer timestamp, not the stocktake date; the body must still state the stocktake date.
    """
    if not isinstance(answer, str) or not answer.strip():
        raise AssertionError(f"{label}为空")
    stock = _stock_claims(answer)
    expected_stock = (EXPECTED_STOCK, EXPECTED_UNIT)
    if not stock:
        raise AssertionError(f"{label}没有写明库存数量和单位")
    if any(claim != expected_stock for claim in stock):
        raise AssertionError(f"{label}的库存数量和单位不对：{stock!r}，期望 {expected_stock!r}")
    dates = _date_claims(answer)
    if not dates:
        raise AssertionError(f"{label}没有写明盘点日期")
    if any(date != EXPECTED_DATE for date in dates):
        raise AssertionError(f"{label}的盘点日期不对：{dates!r}，期望 {EXPECTED_DATE!r}")
    warehouses = _warehouse_claims(answer)
    if not warehouses:
        raise AssertionError(f"{label}没有写明库房代号")
    if any(code != EXPECTED_WAREHOUSE for code in warehouses):
        raise AssertionError(f"{label}的库房代号不对：{warehouses!r}，期望 {EXPECTED_WAREHOUSE!r}")


def supported_facts(text):
    """The expected facts a text states as whole values; a substring of another number is not one."""
    text = text or ""
    facts = set()
    if (EXPECTED_STOCK, EXPECTED_UNIT) in _stock_claims(text):
        facts.add("stock")
    if EXPECTED_DATE in _date_claims(text):
        facts.add("date")
    if EXPECTED_WAREHOUSE in _warehouse_claims(text):
        facts.add("warehouse")
    return facts


def answer_markers(text):
    """The ``E<n>`` citation ids an answer shows, in order."""
    return [f"E{number}" for number in MARKER.findall(text or "")]


def _fact_occurrences(text):
    occurrences = []
    for match in STOCK_CLAIM.finditer(text):
        if (match.group(1), match.group(2)) == (EXPECTED_STOCK, EXPECTED_UNIT):
            occurrences.append((match.start(), match.end(), "stock"))
    for match in _date_matches(text):
        if match.group(1) == EXPECTED_DATE:
            occurrences.append((match.start(), match.end(), "date"))
    for match in WAREHOUSE_CLAIM.finditer(text):
        if f"b{match.group(1)}".lower() == EXPECTED_WAREHOUSE:
            occurrences.append((match.start(), match.end(), "warehouse"))
    return sorted(occurrences)


def _sentence_spans(text):
    spans = []
    start = 0
    for match in SENTENCE_BREAK.finditer(text):
        spans.append((start, match.start()))
        start = match.end()
    spans.append((start, len(text)))
    return spans


def _fact_marker_pairs(answer):
    """Each expected fact occurrence with the first citation marker after it in its sentence."""
    occurrences = _fact_occurrences(answer)
    pairs = []
    for start, end in _sentence_spans(answer):
        sentence = answer[start:end]
        local = [(s - start, e - start, fact) for s, e, fact in occurrences if start <= s < end]
        if not local:
            continue
        markers = [(match.start(), f"E{match.group(1)}") for match in MARKER.finditer(sentence)]
        for _s, e, fact in local:
            after = [marker_id for position, marker_id in markers if position >= e]
            marker = after[0] if after else (markers[0][1] if markers else None)
            pairs.append((fact, marker))
    return pairs


def fact_marker(answer, fact):
    """The citation marker of the first occurrence of ``fact`` in an answer, or None."""
    for found, marker in _fact_marker_pairs(answer):
        if found == fact:
            return marker
    return None


def _check_fact_markers(answer, by_id, support):
    pairs = _fact_marker_pairs(answer)
    seen = {fact for fact, _marker in pairs}
    missing = [fact for fact in REQUIRED_FACTS if fact not in seen]
    if missing:
        raise AssertionError(f"答案没有写出这些结论：{missing}")
    if any(marker is None for _fact, marker in pairs):
        raise AssertionError("答案里有结论没有标出处编号")
    for fact, marker in pairs:
        if marker not in by_id:
            raise AssertionError(f"答案里的出处编号 {marker} 没有对应的出处")
        if fact not in support.get(marker, set()):
            raise AssertionError(
                f"结论 {fact!r} 标的出处 {marker} 不支持它；该出处支持 {sorted(support.get(marker, set()))}"
            )


def check_answer_evidence(answer, references):
    """Every fact the answer states is backed by the reference marker beside it; a title is no proof."""
    if not references:
        raise AssertionError("答案没有出处")
    ids = [reference.get("evidence_id") for reference in references]
    if any(not isinstance(item, str) or not item for item in ids):
        raise AssertionError(f"出处缺少编号：{ids!r}")
    if len(ids) != len(set(ids)):
        raise AssertionError(f"出处编号重复：{ids!r}")
    cited = answer_markers(answer)
    if not cited:
        raise AssertionError("答案没有标 [E<n>] 出处编号")
    if set(cited) != set(ids):
        raise AssertionError(f"答案里的引用编号 {sorted(set(cited))} 与出处 {sorted(ids)} 不一致")
    by_id = {reference["evidence_id"]: reference for reference in references}
    support = {
        evidence_id: supported_facts(reference.get("text") or "") for evidence_id, reference in by_id.items()
    }
    unsupported = sorted(evidence_id for evidence_id, facts in support.items() if not facts)
    if unsupported:
        raise AssertionError(f"出处没有支持任何一条结论（只有标题或位置不算）：{unsupported}")
    covered = set().union(*support.values())
    missing = [fact for fact in REQUIRED_FACTS if fact not in covered]
    if missing:
        raise AssertionError(f"出处没有覆盖这些结论：{missing}")
    _check_fact_markers(answer, by_id, support)


def check_page_answer(backend_answer, page_answer, references):
    """The page answer shows the backend answer's facts and citations, and both are supported."""
    check_answer_facts(backend_answer, label="后端答案")
    check_answer_facts(page_answer, label="页面答案")
    check_answer_evidence(backend_answer, references)
    check_answer_evidence(page_answer, references)
    if answer_markers(page_answer) != answer_markers(backend_answer):
        raise AssertionError(
            f"页面答案的引用编号 {answer_markers(page_answer)} 与后端 {answer_markers(backend_answer)} 不一致"
        )


def check_reference_identity(reference, *, library_id, source_id, source_path, label="出处"):
    """One reference points into this library's uploaded source and no other library's."""
    if reference.get("library_id") != library_id:
        raise AssertionError(
            f"{label}串库：library_id 是 {reference.get('library_id')!r}，期望 {library_id!r}"
        )
    if reference.get("source_id") != source_id:
        raise AssertionError(
            f"{label}的来源不对：source_id 是 {reference.get('source_id')!r}，期望 {source_id!r}"
        )
    if reference.get("path") != source_path:
        raise AssertionError(f"{label}的路径不对：{reference.get('path')!r}，期望 {source_path!r}")
    if reference.get("status") != "current":
        raise AssertionError(f"{label}不是现行来源：status 是 {reference.get('status')!r}")


def check_reference_lines(reference, read, *, label="出处"):
    """The lines read back from the source match the reference line by line."""
    lines = read.get("lines") or []
    if not lines:
        raise AssertionError(f"{label}读回的原文行是空的")
    if read.get("path") != reference.get("path"):
        raise AssertionError(
            f"{label}读回的路径 {read.get('path')!r} 与出处 {reference.get('path')!r} 不一致"
        )
    if read.get("source_id") != reference.get("source_id"):
        raise AssertionError(f"{label}读回的 source_id 与出处不一致")
    first_line = lines[0].get("line")
    last_line = lines[-1].get("line")
    if reference.get("start_line") != first_line or reference.get("end_line") != last_line:
        raise AssertionError(
            f"{label}的行范围 {reference.get('start_line')}–{reference.get('end_line')} "
            f"与读回的第 {first_line}–{last_line} 行不一致"
        )
    if reference.get("text") != "\n".join(line.get("text") or "" for line in lines):
        raise AssertionError(f"{label}的文字与读回的原文逐行不一致")
    if reference.get("file_line_start") != lines[0].get("file_line"):
        raise AssertionError(
            f"{label}的文件起始行 {reference.get('file_line_start')!r} "
            f"与读回 {lines[0].get('file_line')!r} 不一致"
        )
    if reference.get("content_sha256") != read.get("content_sha256"):
        raise AssertionError(f"{label}的 content_sha256 与读回不一致")


def check_cited_by(reference, *, new_article_paths, label="出处"):
    """Every article naming the reference was compiled this round; no old or foreign article counts."""
    cited_by = reference.get("cited_by") or []
    if not cited_by:
        raise AssertionError(f"{label}没有引用它的文章")
    for item in cited_by:
        if item.get("path") not in new_article_paths:
            raise AssertionError(f"{label}的证据不是来自这次编译的新文章：{item!r}")
        if not isinstance(item.get("key"), str) or not item.get("key"):
            raise AssertionError(f"{label}的引用缺少 key：{item!r}")
    return cited_by


def check_search_run(run, *, library_id, query):
    """A real QMD search of this library, with no fallback to raw sources and no foreign hits."""
    if run.get("kind") != "search":
        raise AssertionError(f"处理记录不是检索：{run.get('kind')!r}")
    if run.get("library_id") != library_id:
        raise AssertionError(f"检索记录串库：{run.get('library_id')!r}，期望 {library_id!r}")
    if run.get("query") != query:
        raise AssertionError(f"检索词不对：{run.get('query')!r}，期望 {query!r}")
    if run.get("engine") != "qmd" or run.get("mode") != "bm25":
        raise AssertionError(f"检索不是真实 QMD（engine/mode）：{run.get('engine')!r}/{run.get('mode')!r}")
    if run.get("qmd_unavailable") is not False:
        raise AssertionError(f"检索时 QMD 不可用：{run.get('qmd_unavailable')!r}")
    if run.get("fallback") is not False:
        raise AssertionError(f"检索回退到了原文，没有命中 Wiki：{run.get('fallback')!r}")
    retrieval = run.get("retrieval") or {}
    for entry in retrieval.get("libraries") or []:
        if entry.get("library_id") != library_id:
            raise AssertionError(f"检索材料串库：{entry.get('library_id')!r}")
    for hit in run.get("hits") or []:
        if hit.get("library_id") != library_id:
            raise AssertionError(f"检索命中串库：{hit.get('library_id')!r}，期望 {library_id!r}")


def new_wiki_hits(run, *, library_id, query, new_article_paths):
    """The QMD hits on wiki articles compiled this round; only hitting raw sources does not pass."""
    check_search_run(run, library_id=library_id, query=query)
    hits = run.get("hits") or []
    if not hits:
        raise AssertionError("检索没有结果")
    wiki_hits = []
    for hit in hits:
        filename = (hit.get("document") or {}).get("filename")
        if hit.get("layer") != "wiki" or filename not in new_article_paths:
            continue
        if hit.get("library_id") != library_id:
            raise AssertionError(f"检索命中串库：{hit.get('library_id')!r}，期望 {library_id!r}")
        if hit.get("mapping_status") != "mapped":
            raise AssertionError(f"检索命中的出处核对状态不是 mapped：{hit.get('mapping_status')!r}")
        wiki_hits.append(hit)
    if not wiki_hits:
        described = [(hit.get("layer"), (hit.get("document") or {}).get("filename")) for hit in hits]
        raise AssertionError(f"检索没有命中这次编译的新文章（只命中原始资料不算通过）：{described}")
    return wiki_hits


def check_index_status(status, *, library_id, article_count):
    """The new client reads back a built, current QMD index of this library's wiki and raw layers."""
    if status.get("engine") != "qmd" or status.get("mode") != "bm25":
        found = f"{status.get('engine')!r}/{status.get('mode')!r}"
        raise AssertionError(f"索引不是真实 QMD（engine/mode）：{found}")
    if status.get("qmd_available") is not True:
        raise AssertionError(f"索引状态说 QMD 不可用：{status.get('qmd_available')!r}")
    if status.get("built") is not True:
        raise AssertionError(f"索引还没有建过：built={status.get('built')!r}")
    if status.get("current") is not True:
        raise AssertionError(f"索引不是最新的：current={status.get('current')!r}")
    if status.get("health") != "available":
        raise AssertionError(f"索引健康状态不是 available：{status.get('health')!r}")
    if status.get("dirty") is not False:
        raise AssertionError(f"索引所对应的 Wiki 有未提交改动：dirty={status.get('dirty')!r}")
    collections = status.get("collections") or {}
    if collections.get("wiki") != f"lib-{library_id}":
        raise AssertionError(f"索引的 Wiki 集合不是这个库：{collections.get('wiki')!r}")
    if collections.get("raw") != f"raw-{library_id}":
        raise AssertionError(f"索引的原文集合不是这个库：{collections.get('raw')!r}")
    expected_wiki = WIKI_SKELETON_FILES + article_count
    if status.get("wiki_files") != expected_wiki:
        raise AssertionError(
            f"索引的 Wiki 文件数 {status.get('wiki_files')!r} 与已发布文章 {article_count} + 骨架 "
            f"{WIKI_SKELETON_FILES} 不一致"
        )
    if not status.get("last_updated_at"):
        raise AssertionError("索引状态没有记录上次更新时间")


def check_ask_run(run, *, library_id, question):
    """The ask record is grounded on wiki evidence of this library; returns its references."""
    if run.get("kind") != "ask":
        raise AssertionError(f"处理记录不是提问：{run.get('kind')!r}")
    if run.get("library_id") != library_id:
        raise AssertionError(f"提问记录串库：{run.get('library_id')!r}，期望 {library_id!r}")
    if run.get("question") != question:
        raise AssertionError(f"问题不对：{run.get('question')!r}，期望 {question!r}")
    if run.get("run_ok") is not True:
        reason = f"{run.get('failure_reason')!r}：{run.get('failure_detail')!r}"
        raise AssertionError(f"提问没有跑成功：run_ok={run.get('run_ok')!r}，{reason}")
    if run.get("grounding_status") != "grounded":
        raise AssertionError(f"回答没有原文依据：grounding_status={run.get('grounding_status')!r}")
    if run.get("evidence_layer") != "wiki":
        raise AssertionError(f"证据层不是新 Wiki：evidence_layer={run.get('evidence_layer')!r}")
    for article in run.get("articles") or []:
        if article.get("library_id") != library_id:
            raise AssertionError(f"用到的文章串库：{article.get('library_id')!r}，期望 {library_id!r}")
    retrieval = run.get("retrieval") or {}
    for entry in retrieval.get("libraries") or []:
        if entry.get("library_id") != library_id:
            raise AssertionError(f"提问材料串库：{entry.get('library_id')!r}，期望 {library_id!r}")
    references = run.get("references") or []
    if not references:
        raise AssertionError("答案没有出处")
    return references


def library_id_from_url(url):
    """The library UUID in the path of a library page."""
    path = urlsplit(url).path
    match = re.fullmatch(r"/page/libraries/([0-9a-fA-F-]{36})", path)
    if match is None:
        raise AssertionError(f"当前页面不是库页：{url}")
    return match.group(1)


def query_of(url):
    """The query parameters of a URL as ``{name: [values]}``."""
    return parse_qs(urlsplit(url).query)


def run_id_in_page(page):
    """The processing-record id shown on a result page."""
    text = page.locator(".run-id").inner_text()
    match = re.search(r"处理记录：([0-9a-fA-F-]{36})", text)
    if match is None:
        raise AssertionError(f"结果页没有显示处理记录编号：{text!r}")
    return match.group(1)
