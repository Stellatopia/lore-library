"""Report the model, the compile reasoning effort and the output limit of a running local service.

The service reads its model settings from its environment; this read-only check finds the process
listening on the loopback port (or takes ``--pid``), reads that process's environment and validates
it with the service's own ``ModelSettings.from_env``. It never calls the model and never changes
anything.

    uv run python tools/check_config.py [--pid PID] [--port PORT]
        [--expect-output-limit 16384]

Exit status 0 means the running service's configuration is the expected one: a model, the ``low``
reasoning effort used for writing compiled articles, and the expected output limit (16384 by
default; 32768 can be checked explicitly when that was configured on purpose).
"""

from __future__ import annotations

import argparse
import http.client
import os
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from lore_library.knowledge.llm import DEFAULT_OUTPUT_LIMIT, LOW, ModelError, ModelSettings  # noqa: E402
from tools import operator_common as common  # noqa: E402

ASSIGNMENT = re.compile(r"(?:^|\s)([A-Za-z_][A-Za-z0-9_]*)=")


def parse_proc_environ(data):
    """The variables of a Linux ``/proc/<pid>/environ`` file, which are separated by NUL bytes."""
    env = {}
    for item in data.split(b"\0"):
        if not item:
            continue
        key, separator, value = item.partition(b"=")
        if separator:
            env[key.decode("utf-8", "replace")] = value.decode("utf-8", "replace")
    return env


def parse_ps_environ(text):
    """The variables ``ps eww`` prints after the command line.

    Values may hold spaces, so each assignment runs until the next ``NAME=`` token.
    """
    matches = list(ASSIGNMENT.finditer(text))
    env = {}
    for index, match in enumerate(matches):
        start = match.end()
        end = matches[index + 1].start() if index + 1 < len(matches) else len(text)
        env[match.group(1)] = text[start:end].rstrip()
    return env


def process_alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def read_process_env(pid):
    """The environment of ``pid``: ``/proc`` where there is one, else the output of ``ps eww``."""
    proc_file = Path(f"/proc/{pid}/environ")
    if proc_file.exists():
        try:
            return parse_proc_environ(proc_file.read_bytes())
        except OSError as error:
            raise common.OperatorError(f"读不到进程 {pid} 的环境：{error}") from None
    try:
        result = subprocess.run(
            ["ps", "eww", "-ww", "-p", str(pid)],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        raise common.OperatorError("读不到进程环境：系统既没有 /proc 也没有 ps") from None
    if result.returncode != 0:
        detail = result.stderr.strip() or f"ps 退出码 {result.returncode}"
        raise common.OperatorError(f"读不到进程 {pid} 的环境：{detail}")
    env = parse_ps_environ(result.stdout)
    if not any(name.startswith("LORE_LIBRARY_") for name in env):
        raise common.OperatorError(f"读不到进程 {pid} 的 LORE_LIBRARY_* 环境变量（ps 没有给出来）")
    return env


def listening_pids(port):
    """The processes listening on the loopback TCP ``port``, by ``lsof``."""
    try:
        result = subprocess.run(
            ["lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        raise common.OperatorError(
            "找不到 lsof，没法按端口找服务进程；请用 --pid <服务进程号> 指定"
        ) from None
    if result.returncode not in (0, 1):
        detail = result.stderr.strip() or f"退出码 {result.returncode}"
        raise common.OperatorError(f"用 lsof 检查端口 {port} 失败：{detail}")
    pids = sorted({int(line) for line in result.stdout.split() if line.isdigit()})
    if not pids:
        raise common.OperatorError(
            f"没有找到在端口 {port} 上监听的服务进程；服务可能没在运行，或用 --pid 指定"
        )
    if len(pids) > 1:
        listed = "、".join(str(pid) for pid in pids)
        raise common.OperatorError(f"端口 {port} 上有多个进程（{listed}）；请用 --pid 指定服务进程")
    return pids


def confirm_service(host, port):
    """A running service answers ``/openapi.json`` on the configured loopback address."""
    address = f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"
    connection = http.client.HTTPConnection(host, port, timeout=5)
    try:
        connection.request("GET", "/openapi.json", headers={"Accept": "application/json"})
        response = connection.getresponse()
        response.read()
        if response.status != 200:
            raise common.OperatorError(
                f"服务地址 {address}/openapi.json 返回 {response.status}，不是运行中的服务"
            )
    except (OSError, http.client.HTTPException) as error:
        raise common.OperatorError(f"服务地址 {address} 没有回应，服务可能没在运行：{error}") from None
    finally:
        connection.close()
    return address


def describe(env, expected_output_limit):
    """Print what the captured environment configures and return the exit status."""
    model_raw = env.get("LORE_LIBRARY_MODEL", "").strip()
    variant_raw = env.get("LORE_LIBRARY_MODEL_VARIANT")
    limit_raw = env.get("LORE_LIBRARY_MODEL_OUTPUT_LIMIT")
    print(f"模型：{model_raw or '未配置'}")
    if variant_raw is None:
        print("编译正文思考强度：low（编译正文请求固定为 low；LORE_LIBRARY_MODEL_VARIANT 未设置）")
    else:
        print(f"编译正文思考强度：low（LORE_LIBRARY_MODEL_VARIANT={variant_raw!r}）")
    if limit_raw is None:
        print(f"输出上限：{DEFAULT_OUTPUT_LIMIT} tokens（默认值）")
    else:
        print(f"输出上限：{limit_raw} tokens（LORE_LIBRARY_MODEL_OUTPUT_LIMIT）")
    try:
        settings = ModelSettings.from_env(env)
    except ModelError as error:
        print(f"检查失败：{error.detail}", file=sys.stderr)
        return 1
    if settings.output_limit != expected_output_limit:
        print(
            f"检查失败：输出上限是 {settings.output_limit}，期望 {expected_output_limit}",
            file=sys.stderr,
        )
        return 1
    print(f"检查通过：模型 {model_raw}，编译正文思考强度 {LOW}，输出上限 {settings.output_limit}")
    return 0


def main(argv=None):
    parser = argparse.ArgumentParser(description="报告正在运行的本机服务的模型和编译输出上限（只读）")
    parser.add_argument("--pid", type=int, help="服务进程号；不给时按端口用 lsof 查找")
    parser.add_argument("--port", type=int, help="服务监听端口；默认读 LORE_LIBRARY_PORT 或 8000")
    parser.add_argument(
        "--expect-output-limit",
        type=int,
        default=DEFAULT_OUTPUT_LIMIT,
        help=f"期望的输出上限，默认 {DEFAULT_OUTPUT_LIMIT}",
    )
    args = parser.parse_args(argv)
    env = os.environ
    try:
        host = common.configured_host(env)
        port = args.port if args.port is not None else common.configured_port(env)
        if not 1 <= port <= 65535:
            raise common.OperatorError(f"--port 必须是 1 到 65535 的整数：{port}")
        if args.expect_output_limit <= 0:
            raise common.OperatorError("--expect-output-limit 必须是正整数")
        if args.pid is not None:
            if not process_alive(args.pid):
                raise common.OperatorError(f"进程 {args.pid} 不在运行")
            pids = [args.pid]
        else:
            pids = listening_pids(port)
        address = confirm_service(host, port)
        process_env = read_process_env(pids[0])
    except common.OperatorError as error:
        print(f"检查失败：{error}", file=sys.stderr)
        return 1
    print(f"服务进程：{pids[0]}（{address}）")
    return describe(process_env, args.expect_output_limit)


if __name__ == "__main__":
    raise SystemExit(main())
