"""Start the local LoreLibrary service in the ``files`` storage with checked defaults.

Defaults (each overridable by its environment variable):

    LORE_LIBRARY_HOST         127.0.0.1
    LORE_LIBRARY_PORT         8000
    LORE_LIBRARY_ROOT         ~/.local/share/stellatopia/libraries
    LORE_LIBRARY_RUNTIME_DIR  ~/.local/share/stellatopia/runtime

Before the service starts the script checks the storage, the loopback address, the port, the library
root (an empty directory or a library root, outside every Git repository, reached through no link,
and writable; active library directories and their Git directories writable) and the runtime
directory (writable). A refusal is one line and the service is not started. ``--check`` runs the
same checks and prints the configuration without starting anything.
"""

from __future__ import annotations

import argparse
import os
import socket
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from tools import operator_common as common  # noqa: E402


def port_in_use(host, port):
    family = socket.AF_INET6 if ":" in host else socket.AF_INET
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.settimeout(0.5)
            if probe.connect_ex((host, port)) == 0:
                return True
    except OSError:
        pass
    try:
        with socket.socket(family, socket.SOCK_STREAM) as probe:
            probe.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            probe.bind((host, port))
    except OSError:
        return True
    return False


def resolve(env):
    storage = env.get("LORE_LIBRARY_STORAGE", common.DEFAULT_STORAGE)
    if storage != common.DEFAULT_STORAGE:
        raise common.OperatorError(f"这个启动脚本只用于 files 模式，LORE_LIBRARY_STORAGE 现在是 {storage!r}")
    host = common.configured_host(env)
    port = common.configured_port(env)
    root = common.configured_path(env, "LORE_LIBRARY_ROOT", common.default_root(env))
    runtime_dir = common.configured_path(env, "LORE_LIBRARY_RUNTIME_DIR", common.default_runtime_dir(env))
    return {
        "storage": storage,
        "host": host,
        "port": port,
        "root": root,
        "runtime_dir": runtime_dir,
    }


def check(settings):
    root_path = Path(os.path.abspath(str(settings["root"])))
    runtime_path = Path(os.path.abspath(str(settings["runtime_dir"])))
    if runtime_path.is_relative_to(root_path) or root_path.is_relative_to(runtime_path):
        raise common.OperatorError(
            f"运行目录和库根目录不能互相包含：{settings['runtime_dir']} 与 {settings['root']}"
        )
    root = common.prepare_library_root(settings["root"])
    runtime_dir = common.prepare_runtime_dir(settings["runtime_dir"])
    common.check_disjoint(root, runtime_dir)
    if port_in_use(settings["host"], settings["port"]):
        host = settings["host"]
        port = settings["port"]
        raise common.OperatorError(f"端口 {host}:{port} 已被占用；换一个端口：LORE_LIBRARY_PORT=<端口>")
    return root, runtime_dir


def api_url(host, port):
    return f"http://[{host}]:{port}" if ":" in host else f"http://{host}:{port}"


def service_environment(env, settings, root, runtime_dir):
    configured = dict(env)
    configured["LORE_LIBRARY_STORAGE"] = settings["storage"]
    configured["LORE_LIBRARY_HOST"] = settings["host"]
    configured["LORE_LIBRARY_PORT"] = str(settings["port"])
    configured["LORE_LIBRARY_ROOT"] = str(root)
    configured["LORE_LIBRARY_RUNTIME_DIR"] = str(runtime_dir)
    if not configured.get("LORE_LIBRARY_API_URL"):
        configured["LORE_LIBRARY_API_URL"] = api_url(settings["host"], settings["port"])
    return configured


def report(settings, root, runtime_dir, configured):
    url = api_url(settings["host"], settings["port"])
    model = configured.get("LORE_LIBRARY_MODEL") or "未配置（服务能起；编译和提问会报模型未配置）"
    print("本地服务配置（files 模式）：")
    print(f"  地址：{url}")
    print(f"  库根目录：{root}")
    print(f"  运行目录：{runtime_dir}")
    print(f"  模型：{model}")
    print(f"  页面：{url}/page/libraries")
    print(f"  接口文档：{url}/docs")


def main(argv=None):
    parser = argparse.ArgumentParser(description="用检查过的默认值启动本机 LoreLibrary（files 模式）")
    parser.add_argument("--check", action="store_true", help="只做检查并打印配置，不启动服务")
    args = parser.parse_args(argv)
    env = os.environ
    try:
        settings = resolve(env)
        root, runtime_dir = check(settings)
        configured = service_environment(env, settings, root, runtime_dir)
    except common.OperatorError as error:
        print(f"启动检查未通过：{error}", file=sys.stderr)
        return 1
    report(settings, root, runtime_dir, configured)
    if args.check:
        print("检查通过（未启动服务）。")
        return 0
    os.chdir(ROOT)
    os.execve(sys.executable, [sys.executable, "-m", "lore_library"], configured)


if __name__ == "__main__":
    raise SystemExit(main())
