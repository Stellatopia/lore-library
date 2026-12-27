# 同段与跨文档同名实体在哪里串接

[#523](https://github.com/Stellatopia/lore-library/issues/523) · [建图前消歧 #521](https://github.com/Stellatopia/lore-library/issues/521) · 隔离取证

**同段的两个“苹果”在初抽解析时已经共用一个端点键。跨文档的两个“青湾”则在第二份文档写图时共用已有节点。** 关闭补抽仍会串接。让受控抽取从一开始就给出不同的节点名，并让补抽和关系两端使用相同约定，可以保住两组邻边。现有整文上传接口没有字段传入提及与端点的对应关系。仅凭混合后的节点或一条共同引文，无法还原两次提及各自的身份。

## 实验边界

- LoreLibrary 对照基线为 `7d5690fa95e833d474a9b39b0ed6a56ab59be273`。实际执行 [Crab Canon 70df485](https://github.com/crabcanon/LightRAG/tree/70df4858c0e5a78756d2036b3a9f3f2455390320) 的 Python 包（自报 1.5.6）。官方 v1.5.8 镜像仅提供 Python 3.12.16、依赖和分词缓存。脚本断言加载路径。
- 每组独立空文件库。用 FastAPI 直接挂载原版文档和查询路由，走容器内随机回环端口。真实执行分块、抽取结果解析、合并、JSON 存储、NetworkX 图、NanoVectorDB、查询、删除及缓存重算。用 Python 的 `sys.setprofile` 观察函数返回值，另从磁盘读 GraphML。未改引擎。
- 仅输入三份假定已获准且有效的合成原文。抽取和补抽为固定返回，词向量按“苹果”“青湾”和其他前缀分三类，显式给查询关键词并关掉重排。没有接入真实模型、产品准入或 Wiki，没有测试多网隔离、完整服务器中间件、问答、真实召回率或官方版引擎。

## 请求和观察结果

逐份 `POST /documents/text`，请求体为表中的 `file_source` 与 `text`。每次拿到 `track_id` 后用 `GET /documents/track_status/{track_id}` 等到 `processed`。每份只有一个 `-chunk-000`，三个实验中各文件的分块 ID 一致，返回内容逐字等于输入。

| file_source | text | 初抽的主语、类型和邻居 |
| --- | --- | --- |
| A.txt | 苹果生长在果园。苹果发布财报。 | 苹果 Fruit → 果园，苹果 Organization → 财报 |
| B.txt | 北岛的青湾毗邻灯塔。 | 青湾 Location → 灯塔 |
| C.txt | 南岛的青湾毗邻码头。 | 青湾 Location → 码头 |

每次写入及删 C 后各查一次。A 查“苹果关联”，B、C 和删后查“青湾关联”，对应低层关键词为“苹果”和“青湾”。单独提交 `{"query":"苹果"}` 得到 HTTP 422（至少三个字符）。有效请求示例如下。

```http
POST /query/data
Content-Type: application/json

{"query":"苹果关联","mode":"local","ll_keywords":["苹果"],"enable_rerank":false,"include_references":true,"include_chunk_content":true,"stream":false}
```

三组共 12 次有效查询均返回 `success`。下表用无向邻接表摘录磁盘图，括号内为查询返回的实体数 / 关系数 / 原文块数。各次返回的关系端点、来源文件与 GraphML 一致，关系的 `source_id` 对应返回的原文块。查询中同名候选同时出现，是否串接由图上的共同端点判定。

| 时点 | initial 同名、无补抽 | plain 同名、一次补抽 | split 区分标识、一次补抽 |
| --- | --- | --- | --- |
| 写 A | 苹果—果园、财报（1/2/1） | 苹果—果园、财报（1/2/1） | 苹果甲—果园，苹果乙—财报（2/2/1） |
| 写 B | 青湾—灯塔（1/1/1） | 青湾—灯塔（1/1/1） | 青湾甲—灯塔（1/1/1） |
| 再写 C | 青湾—灯塔、码头（1/2/2） | 青湾—灯塔、码头（1/2/2） | 青湾甲—灯塔，青湾乙—码头（2/2/2） |
| 删 C | 青湾—灯塔（1/1/1） | 青湾—灯塔（1/1/1） | 青湾甲—灯塔（1/1/1） |

### 同段最小反例

1. 两条实体记录有不同类型和描述。两条关系的源端都已是“苹果”，没有提及位置。[初抽解析](https://github.com/crabcanon/LightRAG/blob/70df4858c0e5a78756d2036b3a9f3f2455390320/lightrag/operate.py#L1495-L1538) 按规范化、截断后的名称构造 `maybe_nodes`，按端点名对构造 `maybe_edges`。观察到一个“苹果”键下仍有两条描述，两条边分别指向果园与财报。此时描述仍在，端点键已无法区分两次出现。
2. `initial` 写出的节点描述为 `苹果生长在果园<SEP>苹果发布财报`。`plain` 补抽只返回“生长在果园的苹果”。[补抽合并](https://github.com/crabcanon/LightRAG/blob/70df4858c0e5a78756d2036b3a9f3f2455390320/lightrag/operate.py#L3918-L3953) 比较同键列表首项的描述长度，较长者替换整个列表。此时分块返回值和落盘节点都只剩水果描述，财报边仍在。
3. `split` 只改变抽取返回的键，保留原文。补抽只覆盖苹果甲，苹果乙的描述仍为“苹果发布财报”。两个节点都指向同一个 A 块。按从零开始、左闭右开的字符区间，原文两处“苹果”在 `[0,2)` 和 `[8,10)`。这是对输入的人工定位，查询只证实块与原文对应，没有给出端点到区间的映射。

### 跨文档与删除

B、C 各自解析时都只有一个地点和一条边。[文档内合并](https://github.com/crabcanon/LightRAG/blob/70df4858c0e5a78756d2036b3a9f3f2455390320/lightrag/operate.py#L3363-L3377) 汇集同名节点并排序无向端点。C 写入时，[读取旧节点](https://github.com/crabcanon/LightRAG/blob/70df4858c0e5a78756d2036b3a9f3f2455390320/lightrag/operate.py#L2284-L2312) 与[写回](https://github.com/crabcanon/LightRAG/blob/70df4858c0e5a78756d2036b3a9f3f2455390320/lightrag/operate.py#L2579-L2584) 都使用实体名。同名组记录了 `` Merged: `青湾` | 1+1 ``，节点描述变为 `北岛的青湾毗邻灯塔<SEP>南岛的青湾毗邻码头`。灯塔与码头各自的边仍能追到 B 与 C，但图上出现了经“青湾”跨接的路径。

向 `DELETE /documents/delete_document` 提交 `{"doc_ids":["<C 的文档 ID>"],"delete_file":false,"delete_llm_cache":false}`，收到 `deletion_started` 后等 C 的跟踪列表为空。两组同名图都删除一个节点、一条边，用 B 的缓存重算一个节点。`split` 删除两个节点、一条边，重算零个节点。三组再查均只剩 B 的地点描述、灯塔边与 B 引文。这里验证了删除后的图与查询，未要求清空抽取缓存。

## 接入边界

[LoreLibrary 的调用](../../lore_library/network/lightrag.py#L200-L206) 只传原文与文件来源。[引擎请求模型](https://github.com/crabcanon/LightRAG/blob/70df4858c0e5a78756d2036b3a9f3f2455390320/lightrag/api/routers/document_routes.py#L717-L738) 另支持分块配置，未声明提及或关系端点标识。根据本次观察，建议**在初抽结果按名归组前**，让节点和关系端点携带一致、可区分的键，补抽与缓存重算也需要保持对应。若抽取已丢失定位依据，应保留歧义。图后改名不能拆回边。

甲乙后缀只用来控制实验，身份由合成样例预先给定。查询会直接返回这些键。真实提及判定、别名映射与原文定位仍待解决，不能靠同名、同类型或共同引文自动确认。[直接写自定义 KG](https://github.com/crabcanon/LightRAG/blob/70df4858c0e5a78756d2036b3a9f3f2455390320/lightrag/lightrag.py#L3354-L3377) 的源码说明它不提供同等的文档级恢复保证，本次未走此路径。

## 从空目录复跑

在包含本报告的仓库根目录运行下列命令。需要 Git、Docker、Python 3 和可写的临时目录。准备源码和镜像需要网络，实验容器禁用外网，只读挂载固定提交的 Python 包。每组自动回收容器及临时数据库，输出和源码留在打印的临时目录，核验后可删除该目录。以下是独立复跑步骤，报告依据此前保存的三组结果编写。

```sh
set -eu
report="$PWD/docs/technical/lightrag-523-entity-collisions.md"
trial=$(mktemp -d)
echo "$trial"
cd "$trial"
sed -n '/^```python$/,/^```$/p' "$report" | sed '1d;$d' > probe.py
python3 -c 'import hashlib; assert hashlib.sha256(open("probe.py","rb").read()).hexdigest()=="b187eb425837d3393c0c4f39c9fb4b5fbd1aa4a262d674ed40e8012baeebe14d"'
rev=70df4858c0e5a78756d2036b3a9f3f2455390320
git init -q crab
git -C crab fetch --depth 1 --no-tags https://github.com/crabcanon/LightRAG.git "$rev"
git -C crab checkout -q --detach FETCH_HEAD
test "$(git -C crab rev-parse HEAD)" = "$rev"
image=ghcr.io/hkuds/lightrag@sha256:a7c3b98cd3f46a63c339d186b52d2048661b5de0c1297637b414119633d6248c
docker image inspect "$image" >/dev/null 2>&1 || docker pull "$image"
for mode in initial plain split; do
  docker run --rm --pull=never -i --network none -w /tmp -e CASE="$mode" \
    -v "$PWD/crab/lightrag:/probe/lightrag:ro" -e PYTHONPATH=/probe \
    -e TIKTOKEN_CACHE_DIR=/app/.venv/lib/python3.12/site-packages/llama_index/core/_static/tiktoken_cache \
    --entrypoint python "$image" -B - < probe.py > "$mode.log" 2>&1
  grep -Fx "PASS $mode" "$mode.log"
  grep -E '^_process|^GRAPH|^QUERY|Merged:|to rebuild|KG rebuild completed' "$mode.log"
done
```

`PASS` 表示脚本内的 HTTP、图、查询和来源断言通过。按上表核对每组四次 `GRAPH` 和 `QUERY`，再检查 `_process_extraction_result` 初抽及补抽、`_process_single_content` 合并结果与删除日志中的重算数量。集合顺序不影响结论。

### 复跑脚本

```python
import asyncio
import os
import socket
import sys
from pathlib import Path

import httpx
import lightrag
import networkx as nx
import numpy as np
import uvicorn
from fastapi import FastAPI
from lightrag import LightRAG
from lightrag.api.routers.document_routes import DocumentManager, create_document_routes
from lightrag.api.routers.query_routes import create_query_routes
from lightrag.utils import EmbeddingFunc

assert lightrag.__file__ == "/probe/lightrag/__init__.py"
mode = os.environ["CASE"]
assert mode in {"plain", "split", "initial"}
split = mode == "split"
a, b, c, d = ("苹果甲", "苹果乙", "青湾甲", "青湾乙") if split else ("苹果", "苹果", "青湾", "青湾")
docs = {
    "A.txt": ("苹果生长在果园。苹果发布财报。", [(a, "Fruit", "果园"), (b, "Organization", "财报")]),
    "B.txt": ("北岛的青湾毗邻灯塔。", [(c, "Location", "灯塔")]),
    "C.txt": ("南岛的青湾毗邻码头。", [(d, "Location", "码头")]),
}


async def extract(prompt, history_messages=None, **kw):
    source = history_messages[0]["content"] if history_messages else prompt
    ((raw, pairs),) = [v for v in docs.values() if v[0] in source]
    rows = []
    for name, kind, other in pairs:
        sentence = next(s for s in raw.split("。") if other in s)
        if history_messages:
            if other == "果园":
                rows.append(("entity", a, "Fruit", "生长在果园的苹果"))
        else:
            rows += [
                ("entity", name, kind, sentence),
                ("entity", other, "Object", other),
                ("relation", name, other, "关联", sentence),
            ]
    return "\n".join(["<|#|>".join(row) for row in rows] + ["<|COMPLETE|>"])


async def embed(texts, **kw):
    return np.array(
        [[s.startswith("苹果"), s.startswith("青湾"), not s.startswith(("苹果", "青湾"))] for s in texts],
        dtype=np.float32,
    )


def observe(frame, event, value):
    fn = frame.f_code.co_name
    if (
        event == "return"
        and fn in ("_process_extraction_result", "_process_single_content")
        and isinstance(value, tuple)
    ):
        nodes, edges = value
        print(fn, {k: [x["description"] for x in v] for k, v in nodes.items()}, list(edges), flush=True)


async def run(client):
    async def request(method, path, body=None):
        r = await client.request(method, path, json=body)
        if not r.is_success:
            print(r.text)
        return r.raise_for_status().json()

    async def wait(track, deleted=False):
        async with asyncio.timeout(40):
            while True:
                rows = (await request("GET", "/documents/track_status/" + track))["documents"]
                if deleted and not rows:
                    return
                if rows:
                    assert rows[0]["status"] != "failed", rows
                    if not deleted and rows[0]["status"] == "processed":
                        return rows[0]["id"]
                await asyncio.sleep(0.1)

    active = {}

    async def check(term):
        paths = {f for f in active if term in docs[f][0]}
        expected = {frozenset([name, other]): f for f in paths for name, _, other in docs[f][1]}
        names = {name for f in paths for name, _, _ in docs[f][1]}

        graph = nx.read_graphml(next(Path("db").rglob("*.graphml")))
        assert set(graph) == {v for f in active for x, _, y in docs[f][1] for v in (x, y)}
        assert {frozenset([x, y]): z["file_path"] for x, y, z in graph.edges(data=True)} == {
            frozenset([x, y]): f for f in active for x, _, y in docs[f][1]
        }
        print("GRAPH", [(n, graph.nodes[n]["description"], sorted(graph[n])) for n in sorted(names)])
        result = await request(
            "POST",
            "/query/data",
            dict(
                query=term + "关联",
                mode="local",
                ll_keywords=[term],
                enable_rerank=False,
                include_references=True,
                include_chunk_content=True,
                stream=False,
            ),
        )
        assert result["status"] == "success"
        data = result["data"]
        chunks = {x["file_path"]: x["chunk_id"] for x in data["chunks"]}
        assert chunks == {f: active[f] + "-chunk-000" for f in paths}
        assert all(x["content"] == docs[x["file_path"]][0] for x in data["chunks"])
        assert {x["file_path"] for x in data["references"]} == paths
        assert {x["entity_name"] for x in data["entities"]} == names
        for x in data["entities"]:
            name = x["entity_name"]
            files = {f for f in paths if any(row[0] == name for row in docs[f][1])}
            assert set(x["source_id"].split("<SEP>")) == {chunks[f] for f in files}
            assert x["description"] == graph.nodes[name]["description"]
            if term == "青湾":
                assert set(x["description"].split("<SEP>")) == {docs[f][0][:-1] for f in files}
        edges = {frozenset([x["src_id"], x["tgt_id"]]): x["file_path"] for x in data["relationships"]}
        assert edges == expected
        for x in data["relationships"]:
            assert x["source_id"] == chunks[x["file_path"]] == graph[x["src_id"]][x["tgt_id"]]["source_id"]
        print("QUERY", term, sorted(names), edges, chunks, flush=True)

    for file, (raw, _) in docs.items():
        track = (await request("POST", "/documents/text", dict(text=raw, file_source=file)))["track_id"]
        active[file] = await wait(track)
        await check("苹果" if file == "A.txt" else "青湾")
    r = await request(
        "DELETE",
        "/documents/delete_document",
        dict(doc_ids=[active.pop("C.txt")], delete_file=False, delete_llm_cache=False),
    )
    assert r["status"] == "deletion_started"
    await wait(track, True)
    await check("青湾")


async def main():
    rag = LightRAG(
        working_dir="db",
        llm_model_func=extract,
        embedding_func=EmbeddingFunc(embedding_dim=3, func=embed, max_token_size=8192),
        entity_extract_max_gleaning=int(mode != "initial"),
        entity_extraction_use_json=False,
        tiktoken_model_name="gpt-3.5-turbo",
    )
    await rag.initialize_storages()
    app = FastAPI()
    app.state.background_tasks = set()
    app.include_router(create_document_routes(rag, DocumentManager("inputs")))
    app.include_router(create_query_routes(rag))
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    server = uvicorn.Server(uvicorn.Config(app, log_level="error"))
    task = asyncio.create_task(server.serve(sockets=[sock]))
    try:
        async with asyncio.timeout(10):
            while not server.started:
                await asyncio.sleep(0.01)
        sys.setprofile(observe)
        async with httpx.AsyncClient(base_url=f"http://127.0.0.1:{sock.getsockname()[1]}") as client:
            short = await client.post("/query/data", json={"query": "苹果"})
            assert short.status_code == 422 and short.json()["detail"][0]["type"] == "string_too_short"
            await run(client)
            print("PASS", mode)
    finally:
        sys.setprofile(None)
        server.should_exit = True
        await task
        await rag.finalize_storages()


asyncio.run(main())
```
