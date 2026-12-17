"""Start backend and frontend dev services with verified reuse and clean process-group teardown."""

import argparse
import http.client
import json
import os
from pathlib import Path
import re
import shutil
import signal
import socket
import subprocess
import sys
import time
from typing import NamedTuple


CATALOG = Path("data") / "catalog.duckdb"
STEPS = 3
EPHEMERAL = ("CODEBUDDY_SANDBOX_BROKER_EXECUTION_ATTEMPT_ID", "SANDBOX_CENTER_UID")
FREE, SERVING, IMPOSTOR = "free", "serving", "impostor"
LABELS = {FREE: "空闲", SERVING: "服务中", IMPOSTOR: "假死/非本服务"}
_MAIN_ENTRY_RE = re.compile(r'src=["\']\.?/src/main\.tsx(?:[?"\'])')


class Service(NamedTuple):
    name: str
    host: str
    port: int


BACKEND = Service("后端", "127.0.0.1", 8000)
FRONTEND = Service("前端", "127.0.0.1", 3000)


def say(step: int, message: str) -> None:
    print(f"[{step}/{STEPS}] {message}", flush=True)


def create_app():
    """Backend ASGI factory; used by launchd and by the local launcher."""
    from frontend.web import create_app as web_app
    from backend import build_backend

    return web_app(build_backend(Path.cwd()))


def _wait_until(predicate, timeout: float, step: float = 0.05) -> bool:
    deadline = time.monotonic() + timeout
    while not predicate():
        if time.monotonic() >= deadline:
            return False
        time.sleep(step)
    return True


def _run_text(*cmd: str) -> str:
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


# -- probing ------------------------------------------------------------------

def port_open(host: str, port: int) -> bool:
    try:
        with socket.create_connection((host, port), timeout=0.3):
            return True
    except OSError:
        return False


def http_get(host: str, port: int, path: str, timeout: float = 1.0):
    connection = http.client.HTTPConnection(host, port, timeout=timeout)
    try:
        connection.request("GET", path, headers={"Connection": "close", "Accept": "text/html, */*"})
        response = connection.getresponse()
        return response.status, response.read(65536).decode("utf-8", "replace")
    except (OSError, http.client.HTTPException) as error:
        return 0, f"{type(error).__name__}: {error}"
    finally:
        connection.close()


def backend_serving(host: str, port: int, root: Path):
    status, body = http_get(host, port, "/healthz")
    if status != 200:
        return False, f"/healthz 无有效响应（{status or body}）"
    try:
        value = json.loads(body)
    except ValueError:
        return False, "/healthz 返回的不是 JSON"
    if value.get("service") != "lianghua-backend":
        return False, f"是别的服务（{value.get('service')!r}）"
    reported = value.get("catalog")
    if reported and Path(reported).resolve() != (root / CATALOG).resolve():
        return False, f"是另一个 checkout 的后端（catalog={reported}）"
    return True, f"pid={value.get('pid')} 由{value.get('started_by', '未知')}启动"


def frontend_serving(host: str, port: int, root: Path):
    status, body = http_get(host, port, "/@vite/client")
    if status != 200 or "createHotContext" not in body:
        return False, f"/@vite/client 不是 vite 开发服务器（{status or body}）"
    status, page = http_get(host, port, "/")
    if status != 200 or not _MAIN_ENTRY_RE.search(page):
        return False, f"根页面不是这个项目（status={status or page}，index.html 不匹配）"
    return True, "vite 开发服务器"


SERVICES = ((BACKEND, backend_serving), (FRONTEND, frontend_serving))


def probe(service: Service, ready, root: Path):
    if not port_open(service.host, service.port):
        return FREE, "端口空闲"
    ok, evidence = ready(service.host, service.port, root)
    return (SERVING if ok else IMPOSTOR), evidence


def describe(pid: str) -> str:
    if not pid or pid == "?":
        return ""
    return " ".join(_run_text("ps", "-p", pid, "-o", "command=").split())[:100]


def owner(host: str, port: int):
    out = _run_text("lsof", "-nP", f"-iTCP:{port}", "-sTCP:LISTEN", "-t")
    pids = [line.strip() for line in out.splitlines() if line.strip().isdigit()]
    return (pids[0], describe(pids[0])) if pids else (None, "")


def impostor_message(service: Service, evidence: str, pid, command: str) -> str:
    holder = f"PID {pid}{'：' + command if command else ''}" if pid else "占用者未知"
    return (f"{service.name}端口 {service.port} 被占用，但它不是可用的服务：{evidence}。\n"
            f"  占用进程：{holder}\n"
            f"  先停掉它再启动：uv run lianghua-dev --stop  （或 kill {pid or '<PID>'}）")


# -- process lifecycle --------------------------------------------------------

def frontend_command(web: Path) -> list[str]:
    vite = web / "node_modules" / "vite" / "bin" / "vite.js"
    node = shutil.which("node")
    if node and vite.is_file():
        return [node, str(vite), "--strictPort"]
    return ["npm", "--prefix", str(web), "run", "dev", "--", "--strictPort"]


def _signal_group(pgid: int, sig: int) -> bool:
    try:
        os.killpg(pgid, sig)
        return True
    except ProcessLookupError:
        return False
    except PermissionError:
        return True


def stop_processes(processes: list[subprocess.Popen], timeout: float = 5.0) -> None:
    """Terminate every spawned process group, reaping leaders and escalating stragglers."""
    pgids = [p.pid for p in processes]
    for pgid in pgids:
        _signal_group(pgid, signal.SIGTERM)
    def all_gone() -> bool:
        for p in processes:
            p.poll()
        return not any(_signal_group(pgid, 0) for pgid in pgids)
    if not _wait_until(all_gone, timeout):
        for pgid in pgids:
            _signal_group(pgid, signal.SIGKILL)
        _wait_until(all_gone, 2.0)
    for p in processes:
        try:
            p.wait(timeout=1)
        except subprocess.TimeoutExpired:
            pass


def wait_for_port(process, host: str, port: int, ready=None, timeout: float = 120) -> None:
    deadline, evidence = time.monotonic() + timeout, "尚未监听"
    while True:
        if (code := process.poll()) is not None:
            raise RuntimeError(f"服务启动失败，退出码 {code}。")
        if port_open(host, port):
            if ready is None:
                return
            ok, evidence = ready(host, port, Path.cwd())
            if ok:
                return
        if time.monotonic() >= deadline:
            raise TimeoutError(f"等待 {host}:{port} 启动超时（最后状态：{evidence}）。")
        time.sleep(0.05)


def ensure(service: Service, command: list[str], cwd: Path,
           processes: list[subprocess.Popen], ready) -> bool:
    state, evidence = probe(service, ready, cwd)
    if state == SERVING:
        print(f"    {service.name} {service.port} 已在服务中（{evidence}），复用。", flush=True)
        return False
    if state == IMPOSTOR:
        pid, cmd = owner(service.host, service.port)
        raise RuntimeError(impostor_message(service, evidence, pid, cmd))
    process = subprocess.Popen(command, cwd=cwd, start_new_session=True,
                               env={**os.environ, "LIANGHUA_STARTED_BY": started_by()})
    processes.append(process)
    wait_for_port(process, service.host, service.port, ready)
    return True


def ephemeral_markers(environ=None) -> list[str]:
    env = os.environ if environ is None else environ
    return [key for key in EPHEMERAL if env.get(key)]


def started_by() -> str:
    return "临时会话" if ephemeral_markers() else "终端"


# -- diagnostics, stop & catalog ---------------------------------------------

def _width(text: str) -> int:
    return sum(2 if ord(ch) > 0x2E80 else 1 for ch in text)


def status(root: Path) -> int:
    rows = []
    for service, ready in SERVICES:
        state, evidence = probe(service, ready, root)
        pid, cmd = owner(service.host, service.port) if state != FREE else ("", "")
        rows.append((service.name, str(service.port), pid or "-", LABELS[state], evidence, cmd))
    headers = ("服务", "端口", "PID", "状态", "证据", "命令")
    widths = [max(_width(r[i]) for r in (*rows, headers)) for i in range(6)]
    for row in (headers, *rows):
        print("  ".join(row[i] + " " * (widths[i] - _width(row[i])) for i in range(6)).rstrip())
    impostors = [r[0] for r in rows if r[3] == LABELS[IMPOSTOR]]
    idle = [r[0] for r in rows if r[3] == LABELS[FREE]]
    if not impostors and not idle:
        return 0
    if impostors:
        print(f"\n有端口被占着，但那不是我们的服务：{', '.join(impostors)}。\n"
              "  uv run lianghua-dev --stop    清掉它。", file=sys.stderr)
    if idle:
        print(f"\n未运行：{', '.join(idle)}。", file=sys.stderr)
    print("  uv run lianghua-dev    启动。", file=sys.stderr)
    return 1


def wait_for_exit(pid: str, timeout: float = 20) -> bool:
    def exited() -> bool:
        try:
            os.kill(int(pid), 0)
            return False
        except (OSError, ValueError):
            return True
    return _wait_until(exited, timeout)


def _signal_target(pid: int, sig: int) -> None:
    try:
        pgid = os.getpgid(pid)
    except OSError:
        pgid = -1
    (os.killpg if pgid == pid and pgid != os.getpgid(0) else os.kill)(pid, sig)


def stop(root: Path, out=print) -> int:
    for service, ready in SERVICES:
        state, evidence = probe(service, ready, root)
        if state == FREE:
            out(f"{service.name} {service.port}：已经是空闲的。")
            continue
        pid, _ = owner(service.host, service.port)
        if not pid or int(pid) == os.getpid():
            out(f"{service.name} {service.port}：{'占用者就是本进程，跳过' if pid else f'查不到 PID（{evidence}），请手工处理'}。")
            continue
        out(f"{service.name} {service.port}：向 PID {pid} 发送 SIGTERM（{evidence}）。")
        closed = False
        for sig, timeout in ((signal.SIGTERM, 15), (signal.SIGKILL, 5)):
            if sig == signal.SIGKILL:
                out("  15 秒内没有退出，发送 SIGKILL。")
            try:
                _signal_target(int(pid), sig)
            except OSError as error:
                if sig == signal.SIGTERM:
                    out(f"  无法停止：{error}")
                    closed = None
                    break
            if _wait_until(lambda: not port_open(service.host, service.port), timeout):
                closed = True
                break
        if closed is None:
            continue
        if not closed:
            out(f"  端口仍在监听，需要手工确认（PID {pid}）。")
        elif not wait_for_exit(pid):
            out(f"  端口已释放，但 PID {pid} 仍在退出，稍等再启动。")
        else:
            out(f"  已停止，端口 {service.port} 释放，进程已退出。")
    return 0


def catalog_holder(path: Path) -> str | None:
    if not path.exists():
        return None
    try:
        import duckdb
        duckdb.connect(str(path), read_only=True).close()
        return None
    except ImportError:
        return None
    except Exception as error:
        text = str(error)
        if "lock" not in text.lower():
            return None
        match = re.search(r"PID (\d+)", text)
        return match.group(1) if match else "?"


def require_catalog(path: Path) -> None:
    if (pid := catalog_holder(path)) is None:
        return
    holder = describe(pid)
    raise RuntimeError(
        f"数据库被另一个进程占用（PID {pid}{'：' + holder if holder else ''}）。"
        " 它通常是一次性迁移工具，等它结束后再启动。")


# -- entry point -------------------------------------------------------------

def main(argv=None) -> int:
    parser = argparse.ArgumentParser(prog="lianghua-dev")
    parser.add_argument("--status", action="store_true", help="只报告两个端口的真实状态")
    parser.add_argument("--stop", action="store_true", help="停止两个端口上的服务（SIGTERM，等退出）")
    parser.add_argument("--restart", action="store_true", help="先停掉现有服务再重新启动")
    parser.add_argument("--ephemeral-ok", action="store_true", help="允许在临时会话中启动")
    options = parser.parse_args(argv)

    root, web = Path.cwd(), Path.cwd() / "frontend" / "web"
    if options.status:
        return status(root)
    if not (root / "pyproject.toml").is_file() or not (web / "package.json").is_file():
        print("请在 lianghua 项目根目录运行。", file=sys.stderr)
        return 1
    if options.stop:
        return stop(root)
    if options.restart:
        stop(root)
    if (markers := ephemeral_markers()) and not options.ephemeral_ok:
        print(f"拒绝在临时会话里启动常驻服务（检测到：{', '.join(markers)}）。\n"
              "  请在终端里运行 uv run lianghua-dev；临时验证请加 --ephemeral-ok。", file=sys.stderr)
        return 2

    processes: list[subprocess.Popen] = []
    backend_cmd = [sys.executable, "-m", "uvicorn", "dev:create_app",
                   "--factory", "--host", "127.0.0.1", "--port", "8000"]
    def _stop_signal(*_):
        raise KeyboardInterrupt

    previous = signal.signal(signal.SIGTERM, _stop_signal)
    try:
        state, evidence = probe(BACKEND, backend_serving, root)
        if state == FREE:
            require_catalog(root / CATALOG)
            say(1, "数据库已就绪。")
            say(2, "启动后端…")
            ensure(BACKEND, backend_cmd, root, processes, backend_serving)
            say(2, "后端已启动。")
        elif state == SERVING:
            say(1, f"数据库已就绪（由正在服务的后端持有：{evidence}）。")
            say(2, "后端已在服务中，复用现有进程。")
        else:
            pid, cmd = owner(BACKEND.host, BACKEND.port)
            raise RuntimeError(impostor_message(BACKEND, evidence, pid, cmd))
        say(3, "启动前端…")
        started = ensure(FRONTEND, frontend_command(web), web, processes, frontend_serving)
        say(3, ("前端已启动：" if started else "前端已在服务中，复用：") + "http://127.0.0.1:3000/")
        if not processes:
            print("两个服务都已在服务中，本进程退出（不会停止它们）。", flush=True)
            return 0
        while True:
            for process in processes:
                if (code := process.poll()) is not None:
                    print(f"有一个服务已退出（退出码 {code}），本进程随之结束。", flush=True)
                    return code
            time.sleep(0.2)
    except KeyboardInterrupt:
        return 0
    except (OSError, RuntimeError) as error:
        print(f"启动失败：{error}", file=sys.stderr)
        return 1
    finally:
        interrupt = signal.signal(signal.SIGINT, signal.SIG_IGN)
        signal.signal(signal.SIGTERM, signal.SIG_IGN)
        stop_processes(processes)
        signal.signal(signal.SIGINT, interrupt)
        signal.signal(signal.SIGTERM, previous)


if __name__ == "__main__":
    raise SystemExit(main())
