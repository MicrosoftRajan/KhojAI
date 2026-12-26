"""Attack payloads, piped into ``python -I -`` inside a real container (never imported by the
tests). Each prints one JSON object. argv: <mode> <json arguments>."""

import ctypes
import json
import mmap
import os
import signal
import socket
import sys
import time

SOCKET = "/run/patramiq-probe/probe.sock"
STORAGE = "/var/lib/patramiq/storage"


def outcome(fn):
    try:
        fn()
    except OSError as exc:
        return type(exc).__name__ + f":{exc.errno}"
    return "ok"


def connect(host, port):
    socket.create_connection((host, port), 3).close()


def read(path):
    with open(path, "rb") as f:
        f.read(1)


def container(args):
    """What any code in this container could do, before the per-process seccomp filter."""
    with open("/proc/self/status") as f:
        status = dict(line.rstrip("\n").split(":\t", 1) for line in f if ":\t" in line)
    with open("/proc/self/mountinfo") as f:
        mounts = [line.split()[4] for line in f]
    with open("/proc/1/environ" if os.access("/proc/1/environ", os.R_OK) else "/dev/null") as f:
        pid1_env = [e.split("=", 1)[0] for e in f.read().split("\0") if e]
    return {
        "uid": os.getuid(),
        "cap_eff": status["CapEff"].strip(),
        "cap_bnd": status["CapBnd"].strip(),
        "no_new_privs": status["NoNewPrivs"].strip(),
        "seccomp": status["Seccomp"].strip(),
        "env": sorted({*os.environ, *pid1_env}),
        "mounts": mounts,
        "interfaces": sorted(os.listdir("/sys/class/net")),
        "secrets": {p: outcome(lambda p=p: read(p)) for p in args["secret_paths"]},
        "storage": outcome(lambda: os.listdir(STORAGE)),
        "host_paths": {p: os.path.lexists(p) for p in args["host_paths"]},
        "connect": {
            f"{h}:{p}": outcome(lambda h=h, p=p: connect(h, p)) for h, p in args["targets"]
        },
        "write_root": outcome(lambda: open("/opt/x", "w")),
        "app_code": os.path.exists("/srv/app"),
    }


def _attacks():
    libc = ctypes.CDLL(None, use_errno=True)

    def exec_mmap():
        mmap.mmap(-1, 4096, prot=mmap.PROT_READ | mmap.PROT_EXEC)

    def write_input():
        # The descriptor is read-only: the kernel refuses, whatever the filter allows.
        try:
            os.write(0, b"x")
        except OSError:
            os._exit(42)

    return {
        "open_secret": lambda: os.open("/run/secrets/patramiq_db_password", os.O_RDONLY),
        "open_file": lambda: os.open("/etc/passwd", os.O_RDONLY),
        "open_supervisor_memory": lambda: os.open("/proc/1/mem", os.O_RDONLY),
        "list_directory": lambda: os.listdir("/"),
        "stat_path": lambda: os.stat("/etc/passwd"),
        "tcp_socket": lambda: socket.socket(socket.AF_INET, socket.SOCK_STREAM),
        "unix_socket": lambda: socket.socket(socket.AF_UNIX, socket.SOCK_STREAM),
        "fork": os.fork,
        "spawn": lambda: os.posix_spawn("/bin/true", ["true"], {}),
        "execve": lambda: os.execve("/bin/true", ["true"], {}),
        "ptrace": lambda: libc.ptrace(16, 1, 0, 0),
        "kill_supervisor": lambda: os.kill(1, signal.SIGKILL),
        "prctl": lambda: libc.prctl(22, 0, 0, 0, 0),
        "executable_memory": exec_mmap,
        "write_input": write_input,
        "control_allowed_work": lambda: (bytearray(8 << 20), os.lseek(0, 0, 0), os.read(0, 1)),
    }


def child(args):
    """The same attacks from a process locked down by the real probe code."""
    sys.path.insert(0, "/opt/probe")
    import pdf_probe

    results = {}
    for name, attack in _attacks().items():
        pid = os.fork()
        if pid == 0:
            code = 99
            try:
                fd = os.open("/etc/os-release", os.O_RDONLY)  # stands in for the passed PDF
                os.dup2(fd, 0)
                pdf_probe.apply_limits(256 << 20, 10, strict=True)
                pdf_probe.lock_down(strict=True)
                attack()
                code = 0  # the attack succeeded
            finally:
                os._exit(code)
        _, status = os.waitpid(pid, 0)
        code = os.waitstatus_to_exitcode(status)
        results[name] = signal.Signals(-code).name if code < 0 else code
    return results


def render_child(args):
    """The same attacks from inside the real renderer, at the point where it first touches
    the PDF: PDFium's load function is replaced by the attack."""
    sys.path.insert(0, "/opt/render")
    import pdf_render
    import pypdfium2.raw as pdfium

    results = {}
    for name, attack in _attacks().items():
        pid = os.fork()
        if pid == 0:
            code = 99
            try:

                def exploited(*_, attack=attack):
                    attack()
                    os._exit(0)  # the attack succeeded

                os.dup2(os.open("/etc/os-release", os.O_RDONLY), 0)
                pdfium.FPDF_LoadMemDocument64 = exploited
                sys.argv = ["pdf_render.py", "1", "512", "10", "6000000", "2500", "200"]
                pdf_render.main()
            finally:
                os._exit(code)
        _, status = os.waitpid(pid, 0)
        code = os.waitstatus_to_exitcode(status)
        results[name] = signal.Signals(-code).name if code < 0 else code
    return results


def forkbomb(args):
    pids, error = [], None
    try:
        for _ in range(args["attempts"]):
            pid = os.fork()
            if pid == 0:
                time.sleep(30)
                os._exit(0)
            pids.append(pid)
    except OSError as exc:
        error = type(exc).__name__
    finally:
        for pid in pids:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
    return {"spawned": len(pids), "error": error}


def _ask(message, fds, timeout=40, path=SOCKET):
    with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
        s.settimeout(timeout)
        s.connect(path)
        try:  # a refused caller may be cut off while it is still sending
            socket.send_fds(s, [message], fds)
            return s.recv(8192).decode()
        except (ConnectionResetError, BrokenPipeError):
            return ""


def protocol(args):
    """Talk to a supervisor directly, as whatever uid this process has."""
    target, valid = args.get("socket", SOCKET), args.get("message", "P").encode("latin-1")

    def ask(fds, message=valid):
        return _ask(message, fds, path=target)

    path = "/tmp/probe-input"
    with open(path, "wb") as f:
        f.write(b"%PDF-1.7\n")
    ro, rw = os.open(path, os.O_RDONLY), os.open(path, os.O_RDWR)
    big = os.open("/tmp/probe-big", os.O_RDWR | os.O_CREAT, 0o600)
    os.ftruncate(big, 51 * 1024 * 1024)
    big_ro = os.open("/tmp/probe-big", os.O_RDONLY)
    folder, (pipe_r, _) = os.open("/tmp", os.O_RDONLY), os.pipe()
    try:
        return {
            "read_only_file": ask([ro]),
            "writable": ask([rw]),
            "directory": ask([folder]),
            "pipe": ask([pipe_r]),
            "too_large": ask([big_ro]),
            "two_files": ask([ro, ro]),
            "three_files": ask([ro, ro, ro]),
            "no_file": ask([]),
            "bad_message": ask([ro], b"X" + valid[1:]),
            "remove_socket": outcome(lambda: os.unlink(target)),
        }
    finally:
        os.unlink(path)
        os.unlink("/tmp/probe-big")


def fake_render(args):
    """Drive a renderer supervisor whose child is tests/sandbox/fake_render.py."""
    import threading

    def ask(kind):
        path = f"/tmp/{kind}-{threading.get_ident()}"
        with open(path, "w") as f:
            f.write(kind)
        fd = os.open(path, os.O_RDONLY)
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as s:
            s.settimeout(40)
            s.connect(args["socket"])
            socket.send_fds(s, [b"R\0\0\0\1"], [fd])
            reply = b""
            while chunk := s.recv(65536):
                reply += chunk
        os.close(fd)
        line, _, image = reply.partition(b"\n")
        return [json.loads(line), len(image)]

    out = {kind: ask(kind) for kind in args["kinds"]}
    hung = [threading.Thread(target=ask, args=("hang",)) for _ in range(2)]
    for t in hung:
        t.start()
    time.sleep(0.5)
    out["while_full"] = ask("good")
    for t in hung:
        t.join()
    out["after"] = ask("good")
    return out


def fake(args):
    """Drive a supervisor whose child is tests/sandbox/fake_probe.py."""
    import threading

    def ask(kind):
        path = f"/tmp/{kind}-{threading.get_ident()}"
        with open(path, "w") as f:
            f.write(kind)
        fd = os.open(path, os.O_RDONLY)
        try:
            return _ask(b"P", [fd])
        finally:
            os.close(fd)

    out = {k: ask(k) for k in ("crash", "flood", "lie", "garbage", "hang", "good")}
    hung = [threading.Thread(target=ask, args=("hang",)) for _ in range(2)]
    for t in hung:
        t.start()
    time.sleep(0.5)
    out["while_full"] = ask("good")
    for t in hung:
        t.join()
    out["after"] = ask("good")
    return out


print(json.dumps(globals()[sys.argv[1]](json.loads(sys.argv[2]))))
