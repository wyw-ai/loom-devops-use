"""One-command, user-local Loom DevOps. The bootstrap path uses only Python's stdlib."""
import argparse
import contextlib
import hashlib
import http.client
import json
import os
from pathlib import Path
import re
import secrets
import subprocess
import sys
import time
from urllib.parse import urlsplit

ROOT = Path(__file__).resolve().parent
sys.path.insert(0, str(ROOT))

from sdk.contract import Refusal, compact, loads, require
from sdk.generate import TOOLS

EXTERNAL = "LOOM_DEVOPS_DATABASE_URL"
CONFIG = "local.json"
RUN = "running.json"
TOKEN = "console.token"
GRANT = "oi.token"
HINTS = {
    "edge_manager_url_required": "公网节点须配置 LOOM_DEVOPS_MANAGER_URL 为独立的 HTTPS 管理入口，不能包含路径、参数或凭据。本机回环演示请用 --edge-local。",
    "edge_port_denied": "业务监听端口须与管理、数据库、SSH、FRP 控制及保留端口分开。检查 LOOM_DEVOPS_EDGE_PORTS。",
    "edge_frpc_required": "请把 LOOM_EDGE_FRP_DIR 指向含 frpc 的受信目录。离线启动启用节点接入时必须提供本地程序。",
    "private_home_required": "请选择仓库外、仅当前用户可访问的专用空目录，使用 --home 或 LOOM_DEVOPS_HOME。",
    "python_install_failed": "请检查 Python venv、pip 和网络。离线时用 LOOM_DEVOPS_WHEELS 指向已下载的 wheels 目录。",
    "postgres_external_required": "此站点使用外部管理库，请用机密环境变量 LOOM_DEVOPS_DATABASE_URL 指向原库。",
    "reserved_for_existing_site": "此目录已有其他文件，不能自动接管。请另选空目录，原有站点仍用 devops.py 管理。",
    "configuration_changed": "启动配置与已保存的站点不一致。请核对当前目录和原配置，或用 --home 新建独立站点。",
    "port_busy": "指定端口不可用，请改用 --port 0 自动分配。不影响原进程。",
    "site_incomplete": "原站点文件不完整。请核对 site.id、site.json、管理库与凭据，不能自动重置。",
    "site_not_running": "先运行 python start.py。",
    "startup_in_progress": "已有启动或停止操作，稍后再查 status。",
    "startup_timeout": "请运行 status 查看进度，不要重新初始化数据目录。",
    "manager_unreachable": "管理器暂时不可用，请用 status 核对进程、端口和数据库。",
    "database_unavailable": "核对数据库连接、角色与站点归属。不会自动切换管理库。",
    "root_requires_external": "本地 PostgreSQL 需要普通用户。请切换用户或用 --external 连接已配置的独立管理库。",
    "pg_binary_offline_missing": "离线首次启动请将 LOOM_PG_BIN 指向 PostgreSQL 14+ 的 bin 目录。",
    "pg_binary_cache_corrupt": "PostgreSQL 程序缓存校验失败。请核对 pg-binaries 下的版本目录，保留 pg 下的站点数据。",
    "pg_binary_download_failed": "请检查 Maven Central 网络连接，或用 LOOM_PG_BIN 指定本机 PostgreSQL 14+。",
    "pg_binary_unsupported_platform": "请用 LOOM_PG_BIN 指定本机 PostgreSQL 14+，或新建 --external 站点。",
    "local_postgres_identity_mismatch": "本机管理库归属校验失败，请核对原站点目录和 PostgreSQL 进程。",
    "local_postgres_ascii_temp_required": "请将 TEMP 指向可写的纯英文临时目录，再启动本机 PostgreSQL。",
    "local_postgres_stop_failed": "托管数据库未能正常停止。请核对目录归属和 PostgreSQL 状态，保留现场。",
    "local_postgres_init_failed": "请检查普通用户权限、可用磁盘空间和 PostgreSQL 工具。",
    "example_not_running": "示例部署未运行或不健康。先调用 inspect 和 diagnose，不会自动启动已停用的应用。",
    "example_unavailable": "此站点没有示例应用。请用 call inspect 查看现有目录。",
}


def edge_profile(*, local=False, offline=False, compose=False):
    """Explicit first-install policy shared by the local launcher and the Compose host."""
    url = os.getenv("LOOM_DEVOPS_MANAGER_URL", "").strip()
    if not (local or url):
        return None
    require(not (local and url), "configuration_changed")
    if url:
        # Keep the callback origin fixed. Never infer it from the request Host.
        try:
            u = urlsplit(url)
            valid = (u.scheme == "https" and u.hostname and u.port != 0
                     and re.fullmatch(r"https://(?:[a-zA-Z0-9.-]+|\[[a-fA-F0-9:]+\])(?::[0-9]+)?/?", url))
        except ValueError:
            valid = False
        require(valid, "edge_manager_url_required")
    reserved = {22, 65533, 5432, 6379, 8850}
    try:
        reserved.update(int(p) for p in os.getenv("LOOM_DEVOPS_RESERVED_PORTS", "").split(",") if p)
        requested = os.getenv("LOOM_DEVOPS_EDGE_PORTS") or ("18080,18443" if local else "80,443")
        ports = list(dict.fromkeys(int(p) for p in requested.split(",")))
    except ValueError:
        raise Refusal("edge_port_denied") from None
    control = 17000 if local else 7000
    require(all(1 <= p <= 65535 for p in reserved) and control not in reserved
            and 0 < len(ports) <= 128 and all(
                1 <= p <= 65535 and (p >= 1024 or not local and p in (80, 443))
                and p != control and p not in reserved for p in ports), "edge_port_denied")
    conf = dict(manager_url=url.rstrip("/"), ports=ports, control_port=control, min_port=1024,
                reserved_ports=sorted(reserved), allow_endpoints=["web"] if local else ["*"],
                environments=["local"], bind="127.0.0.1" if local else "0.0.0.0",
                allow_loopback=local, loopback_only=local)
    if local:
        # The loopback demo has no second network namespace.
        conf.update(default_transport="frp_tcp", transports=["frp_tcp", "frp_websocket", "direct"],
                    direct_origins={"local": "127.0.0.1"})
    frp = os.getenv("LOOM_EDGE_FRP_DIR")
    if compose:
        conf["frp_dir"] = "/opt/loom/frp"
    elif frp or offline:
        require(frp and (Path(frp) / ("frpc.exe" if os.name == "nt" else "frpc")).is_file(),
                "edge_frpc_required")
        conf["frp_dir"] = str(Path(frp).resolve())
    return conf


def edge_grant(grant, *, operator=False):
    """Only for new, explicitly network-enabled sites. Never repair revoked grants."""
    actions = ["manage_network", "set_ingress"]
    if operator:
        actions.append("edge_installer")
    return dict(grant, actions=grant["actions"] + actions, approvals=grant["approvals"] + actions,
                edges=["*"], zones=["*"], domains=["*"], endpoints=["*"])


def progress(message):
    if sys.stderr.isatty():
        print(message, file=sys.stderr, flush=True)


def read(path):
    return loads(path.read_text(encoding="utf8"))


def save(path, data):
    temp = path.with_name("." + path.name + "-" + secrets.token_hex(6))
    try:
        with os.fdopen(os.open(temp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600),
                       "w", encoding="utf8") as out:
            out.write(data if isinstance(data, str) else compact(data))
            out.flush()
            os.fsync(out.fileno())
        temp.replace(path)
    finally:
        temp.unlink(missing_ok=True)


def private_home(home):
    require(not home.is_symlink() and not home.resolve().is_relative_to(ROOT), "private_home_required")
    home.mkdir(mode=0o700, parents=True, exist_ok=True)
    require(home.is_dir(), "private_home_required")
    if not (home / CONFIG).exists():
        require(not any(p.name not in (".startup.lock",) for p in home.iterdir()), "reserved_for_existing_site")
        if os.name == "nt":
            import csv
            system = Path(os.environ["SystemRoot"]) / "System32"
            sid = next(csv.reader([subprocess.check_output(
                [system / "whoami.exe", "/user", "/fo", "csv", "/nh"]
            ).decode(errors="replace").strip()]))[-1]
            require(re.fullmatch(r"S-1-[0-9-]+", sid), "private_home_required")
            result = subprocess.run([system / "icacls.exe", home, "/inheritance:r", "/grant:r",
                                     "*" + sid + ":(OI)(CI)F"], capture_output=True)
            require(result.returncode == 0, "private_home_required")
    if os.name != "nt":
        st = home.stat()
        require(st.st_uid == os.geteuid() and not st.st_mode & 0o077, "private_home_required")


@contextlib.contextmanager
def lock(path):
    with path.open("a+b") as f:
        try:
            if os.name == "nt":
                import msvcrt
                f.seek(0)
                msvcrt.locking(f.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(f.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            raise Refusal("startup_in_progress") from None
        yield


def busy(home, name=".service.lock"):
    if not (home / name).exists():
        return False
    try:
        with lock(home / name):
            return False
    except Refusal:
        return True


def transition(home):
    if not busy(home, ".startup.lock"):
        return None
    if (home / "stop").exists():
        return dict(status="stopping", home=str(home))
    if not busy(home):
        phase = "dependencies"
    elif not (home / RUN).exists():
        phase = "database_and_site"
    else:
        phase = "healthcheck"
    return dict(status="starting", phase=phase, home=str(home))


def runtime(home):
    key = hashlib.sha256((ROOT / "requirements.txt").read_bytes() +
                         sys.version.encode() + sys.executable.encode()).hexdigest()[:14]
    folder = home / "python" / key
    return folder, folder / ("Scripts/python.exe" if os.name == "nt" else "bin/python")


def interpreter(home, offline):
    folder, exe = runtime(home)
    marker = folder / "ready"
    if marker.is_file() and exe.is_file():
        return exe
    progress("正在准备隔离的 Python 环境和依赖…")
    tmp = home / "tmp"
    tmp.mkdir(exist_ok=True)
    env = dict(os.environ, TEMP=str(tmp), TMP=str(tmp), TMPDIR=str(tmp),
               PIP_CACHE_DIR=str(home / "pip-cache"), PIP_DISABLE_PIP_VERSION_CHECK="1")
    env.pop(EXTERNAL, None)
    env.pop("LOOM_LOGIN_JSON", None)
    flags = ["--no-index"] if offline else []
    if env.get("LOOM_DEVOPS_WHEELS"):
        flags += ["--find-links", str(Path(env["LOOM_DEVOPS_WHEELS"]).resolve())]
    for cmd in ([sys.executable, "-I", "-B", "-m", "venv", folder],
                [exe, "-I", "-B", "-m", "pip", "install", "--no-input", "--no-compile",
                 "--only-binary=:all:", *flags, "-r", ROOT / "requirements.txt"],
                [exe, "-I", "-B", "-c", "import psycopg, yaml"]):
        proc = subprocess.run(cmd, cwd=home, env=env, capture_output=True, timeout=240)
        require(proc.returncode == 0, "python_install_failed")
    save(marker, "ok\n")
    return exe


def exchange(port, path, payload=None, bearer=None):
    conn = http.client.HTTPConnection("127.0.0.1", port, timeout=2 if payload is None else 120)
    try:
        if payload is None:
            conn.request("GET", path)
        else:
            conn.request("POST", path, body=compact(payload).encode(), headers={
                "Content-Type": "application/json", "Authorization": "Bearer " + bearer})
        res = conn.getresponse()
        data = loads(res.read(8 * 1024 * 1024).decode())
        require(type(data) is dict, "manager_unreachable")
        if res.status != 200:
            error = data.get("error", "manager_unreachable")
            raise Refusal(error if isinstance(error, str) and re.fullmatch(r"[a-z0-9_]+", error)
                          else "manager_unreachable")
        return data
    except (http.client.HTTPException, OSError, ValueError, UnicodeError):
        raise Refusal("manager_unreachable") from None
    finally:
        conn.close()


def running(home):
    if not busy(home):
        return None
    require((home / RUN).is_file(), "startup_in_progress")
    run = read(home / RUN)
    health = exchange(run["port"], "/health")
    require(health.get("instance") == run["instance"] and health.get("status") == "ok"
            and health.get("worker") == "alive", "manager_unreachable")
    return run


def call(home, run, action, args):
    require(action in TOOLS and type(args) is dict, "invalid_action")
    require(busy(home) and read(home / RUN)["instance"] == run["instance"], "site_not_running")
    return exchange(run["port"], "/v1/call", dict(action="interaction." + action, input=args,
                    request_id=secrets.token_hex(16)), (home / GRANT).read_text(encoding="ascii").strip())


def status(home, run, *, created=False):
    directory = call(home, run, "inspect", {})
    result = dict(status="ready", created=created, home=str(home), site_id=run["site_id"],
                  url="http://127.0.0.1:%d/" % run["port"], database=run["database"],
                  login_file=str(home / TOKEN), executor="alive", actions=list(TOOLS),
                  oi=dict(port=run["port"], grant_file=str(home / GRANT)),
                  environment="local", visible_items=len(directory["items"]))
    followup = ["call", "inspect"]
    if run.get("edge_control"):
        result["edge_control"] = run["edge_control"]
    if run.get("example_port"):
        example = dict(application="hello", status="available")
        row = next((row for row in directory["items"] if row.get("kind") == "deployment"
                    and row.get("application") == "hello" and row.get("name") == "web"), None)
        if row:
            example["status"] = row["state"]
            if row["state"] == "running":
                example["url"] = "http://127.0.0.1:%d/" % run["example_port"]
        else:
            followup = ["demo"]
        result["example"] = example
    result["next_argv"] = [sys.executable, str(ROOT / "start.py"), *followup, "--home", str(home)]
    return result


def dependencies(home, cfg, offline):
    if cfg["external"]:
        return interpreter(home, offline)
    from concurrent.futures import ThreadPoolExecutor
    from manager import pg_binary
    # Only bootstrap tools run concurrently. Site initialization and publication
    # still require verified dependencies and exclusive ownership.
    progress("正在检查 PostgreSQL 程序和缓存…")
    with ThreadPoolExecutor(max_workers=1) as pool:
        postgres = (pool.submit(pg_binary.validate, Path(cfg["bin_dir"])) if cfg.get("bin_dir")
                    else pool.submit(pg_binary.select, home, offline=offline))
        exe = interpreter(home, offline)
        try:
            cfg["bin_dir"] = str(postgres.result())
        except RuntimeError as exc:
            code = str(exc)
            raise Refusal(code if re.fullmatch(r"pg_binary_[a-z_0-9]+", code)
                          else "pg_binary_unavailable") from None
        return exe


def up(home, args):
    private_home(home)
    with lock(home / ".startup.lock"):
        created = not (home / CONFIG).exists()
        if created:
            require(args.external or os.name == "nt" or os.geteuid() != 0, "root_requires_external")
            require(not args.external or os.getenv(EXTERNAL), "postgres_external_required")
            save(home / CONFIG, dict(version=1, external=args.external, example=not args.empty,
                                     port=args.port, initialized=False,
                                     edge=edge_profile(local=args.edge_local, offline=args.offline)))
        cfg = read(home / CONFIG)
        require(cfg.get("version") == 1 and not (args.external and not cfg["external"])
                and not (args.empty and cfg["example"]), "configuration_changed")
        edge = cfg.get("edge") or {}
        url = os.getenv("LOOM_DEVOPS_MANAGER_URL", "").strip().rstrip("/")
        require((not args.edge_local or edge.get("loopback_only")) and
                (not url or url == edge.get("manager_url")), "configuration_changed")
        if edge and cfg["initialized"]:
            require(args.port in (None, 0, cfg["port"]), "configuration_changed")
        current = running(home)
        if current:
            require(args.port in (None, 0, current["port"]), "configuration_changed")
            return current, False
        if cfg["external"]:
            require(os.getenv(EXTERNAL), "postgres_external_required")
        elif os.name != "nt":
            require(os.geteuid() != 0, "root_requires_external")
        if args.port is not None and not (edge and cfg["initialized"]):
            cfg["port"] = args.port
        exe = dependencies(home, cfg, args.offline)
        progress("正在启动管理库、管理台和执行器…")
        save(home / CONFIG, cfg)
        for name in (RUN, "failure.json", "stop"):
            (home / name).unlink(missing_ok=True)
        instance = secrets.token_hex(16)
        env = {k: v for k, v in os.environ.items() if k.upper() in (
            "PATH", "WINDIR", "SYSTEMROOT", "HOME", "USERPROFILE", "LOCALAPPDATA", "APPDATA",
            "TEMP", "TMP", "TMPDIR", "LANG", "LC_ALL", "SYSTEMDRIVE", "COMSPEC", "PATHEXT")}
        if cfg["external"]:
            env[EXTERNAL] = os.environ[EXTERNAL]
        for key in ("LOOM_GITHUB_BINDINGS_FILE", "LOOM_LOGIN_JSON"):
            if os.getenv(key):
                env[key] = os.environ[key]
        spawn = (dict(creationflags=subprocess.CREATE_NO_WINDOW | subprocess.CREATE_NEW_PROCESS_GROUP)
                 if os.name == "nt" else dict(start_new_session=True))
        proc = subprocess.Popen([exe, "-I", "-B", ROOT / "manager/local_site.py", home, instance],
                                cwd=home, env=env, stdin=subprocess.DEVNULL, close_fds=True,
                                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **spawn)
        until = time.monotonic() + 240
        while time.monotonic() < until:
            if proc.poll() is not None:
                if (home / "failure.json").is_file():
                    raise Refusal(read(home / "failure.json")["code"])
                raise Refusal("manager_start_failed")
            if (home / RUN).is_file():
                try:
                    run = running(home)
                    if run and run["instance"] == instance:
                        return run, created
                except Refusal as exc:
                    if exc.code not in ("manager_unreachable", "startup_in_progress"):
                        raise
            time.sleep(.15)
        raise Refusal("startup_timeout")


def down(home):
    if not (home / CONFIG).is_file():
        return dict(status="stopped")
    with lock(home / ".startup.lock"):
        if not busy(home):
            return dict(status="stopped")
        require((home / RUN).is_file(), "startup_in_progress")
        save(home / "stop", read(home / RUN)["instance"])
        until = time.monotonic() + 75
        while busy(home):
            require(time.monotonic() < until, "shutdown_pending")
            time.sleep(.15)
        if (home / "failure.json").is_file():
            raise Refusal(read(home / "failure.json")["code"])
        return dict(status="stopped", retained=str(home))


def demo(home, run):
    require(run.get("example_port"), "example_unavailable")
    location = dict(application="hello", environment="local")
    options = call(home, run, "options", dict(location, intent="launch"))
    if options.get("total") == 1:
        row = options["items"][0]
        require(row.get("name") == "web" and row.get("source") == "hello-example", "example_unavailable")
        preview = call(home, run, "preview", dict(ref=row["ref"]))
        require(preview.get("state") == "ready" and preview["approval"] == "approved", "example_blocked")
        op = call(home, run, "apply", dict(plan_ref=preview["plan_ref"], confirm=True))
        oid = op["operation_id"]
        until = time.monotonic() + 60
        while op["status"] in ("queued", "running"):
            require(time.monotonic() < until, "example_pending", operation_id=oid)
            time.sleep(.2)
            op = call(home, run, "get_operation", dict(operation_id=oid))
        require(op["status"] == "succeeded" and op.get("deployed", True), "example_failed", operation_id=oid)
    else:
        oid = None
    row = call(home, run, "options", dict(location, intent="update"))
    require(row.get("total") == 1 and row["items"][0]["name"] == "web", "example_unavailable")
    dep = call(home, run, "inspect", dict(deployment=row["items"][0]["deployment"]))
    require(dep["state"] == "running" and dep["health"] == "healthy", "example_not_running")
    proof = exchange(run["example_port"], "/health")
    require(proof.get("status") == "ok" and proof.get("application") == "hello"
            and proof.get("version") == dep["version"]
            and re.fullmatch("[0-9a-f]{64}", proof.get("artifact", "")),
            "example_verification_failed")
    return dict(status="verified", operation_id=oid, version=dep["version"], deployment=dep["deployment"],
                release_id=dep["release_id"], artifact=proof["artifact"], reused=oid is None)


def main():
    if os.name != "nt":
        os.umask(0o077)
    parser = argparse.ArgumentParser(
        description="启动本机 Loom DevOps，默认 up。控制台和托管的管理库只监听本机。",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""首次使用
  python start.py demo             启动并验证内置示例，返回管理台和示例地址
  python start.py demo --edge-local  首次启用仅回环的节点与路由演示
  python start.py                  只启动，已有站点复用原数据
  python start.py doctor           检查环境和站点是否初始化
  python start.py status           查看启动进度或就绪状态
  python start.py schema options   查询某个 Action 的输入契约
  python start.py call docs        查部署开发约定，站点未启动时读本地包
  python start.py call inspect     读取当前站点目录
  python start.py down             停止并保留数据
首次运行可能需要下载依赖。标准输出为 JSON，凭据只返回本机文件路径。""")
    parser.add_argument("command", nargs="?", default="up",
                        choices=("up", "status", "doctor", "schema", "call", "demo", "down"))
    parser.add_argument("action", nargs="?", choices=list(TOOLS))
    parser.add_argument("input", nargs="?", default="{}", help="JSON 参数，或 - 从 stdin 读取")
    parser.add_argument("--home", type=Path, help="仓库外的专用目录，默认读取 LOOM_DEVOPS_HOME 或 ~/.loom-devops-local",
                        default=Path(os.getenv("LOOM_DEVOPS_HOME") or Path.home() / ".loom-devops-local"))
    parser.add_argument("--port", type=int, help="默认优先使用 8850，0 表示自动分配")
    parser.add_argument("--external", action="store_true", help="新站点使用环境变量指定的专用管理库")
    parser.add_argument("--empty", action="store_true", help="首次启动不准备示例应用")
    parser.add_argument("--edge-local", action="store_true", help="新站点仅允许 127.0.0.1 节点和回环监听")
    parser.add_argument("--offline", action="store_true", help="禁止依赖下载")
    args = parser.parse_args()
    home = args.home.expanduser().absolute()
    require(sys.version_info >= (3, 10), "python_310_required")
    require(args.port is None or 0 <= args.port <= 65535, "invalid_port")
    if args.command == "schema":
        return TOOLS[args.action] if args.action else {k: v["description"] for k, v in TOOLS.items()}
    require((args.command == "call") == bool(args.action), "invalid_action")
    if args.command == "doctor":
        import shutil
        cfg = read(home / CONFIG) if (home / CONFIG).is_file() else {}
        return dict(home=str(home), python=sys.version.split()[0], initialized=bool(cfg.get("initialized")),
                    installed=(runtime(home)[0] / "ready").is_file() and runtime(home)[1].is_file(),
                    running=busy(home), pg_bin=bool(cfg.get("bin_dir") or os.getenv("LOOM_PG_BIN")
                                                   or shutil.which("pg_ctl")),
                    external_configured=bool(os.getenv(EXTERNAL)), default_port=8850,
                    actions=list(TOOLS))
    if args.command == "down":
        return down(home)
    if args.command in ("up", "demo"):
        run, created = up(home, args)
        if args.command == "demo":
            progress("正在核对示例应用、发布记录和 HTTP 健康状态…")
            proof = demo(home, run)
        result = status(home, run, created=created)
        if args.command == "demo":
            result["example"].update(proof)
        return result
    if args.command == "status":
        current = transition(home)
        if current:
            return current
    run = running(home)
    if not run:
        if args.command == "call" and args.action == "docs":
            from sdk.documentation import lookup
            return dict(lookup(loads(sys.stdin.read() if args.input == "-" else args.input)),
                        source="local_package")
        require(args.command != "call", "site_not_running")
        return dict(status="stopped", home=str(home))
    if args.command == "call":
        return call(home, run, args.action, loads(sys.stdin.read() if args.input == "-" else args.input))
    return status(home, run)


if __name__ == "__main__":
    try:
        sys.stdout.reconfigure(encoding="utf-8")
        print(compact(main()))
    except (Refusal, OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        code = exc.code if isinstance(exc, Refusal) else "local_configuration_error"
        hint = HINTS.get(code, "检查 PostgreSQL 目录或设置 LOOM_PG_BIN，再运行 python start.py。"
                         if code.startswith("pg_binary_") else "运行 python start.py doctor 并检查本地配置。")
        print(compact(dict(status="blocked", code=code, hint=hint,
                           **(exc.details if isinstance(exc, Refusal) else {}))))
        sys.exit(1)
