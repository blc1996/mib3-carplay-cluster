#!/usr/bin/env python
# SPDX-License-Identifier: GPL-3.0-or-later
# ============================================================================
# cluster_manager.py -- Application-layer lifecycle manager for
#                       mib3-carplay-cluster (Python 2.7 / Python 3).
#
# Acts as the unified entry point wrapping up.sh and pathbctl:
#   - waits for carplay, multi-screen-server, and local RSI (:49600) to be up
#     before invoking up.sh (avoids the early-boot "carplay not running" race);
#   - re-runs up.sh automatically if carplay restarts with a new PID;
#   - implements a bootcount -> safemode circuit breaker (auto-disables after
#     MAX_FAILURES consecutive runs that do not reach STABLE_SECONDS healthy);
#   - exposes a file-queue control/status interface (req/ and view/) plus CLI
#     subcommands (run, status, cmd <action>) and log bundling.
#
# RAM-only by default (/dev/shm/mib3-cluster-mgr). Never modifies OEM files,
# system startup scripts, or HMI partitions.
# ============================================================================
from __future__ import print_function

import errno
import json
import os
import select
import shutil
import signal
import socket
import subprocess
import sys
import time

try:
    from urllib.request import urlopen
except ImportError:
    from urllib2 import urlopen

VERSION = "1.0.0"
DEFAULT_STATE_DIR = os.environ.get("MIB3_MGR_STATE", "/dev/shm/mib3-cluster-mgr")
DEFAULT_KIT_DIR = os.environ.get("MIB3_MGR_KIT", "/tmp/kit")
DEFAULT_RSI_URL = os.environ.get(
    "MIB3_MGR_RSI_URL",
    "http://127.0.0.1:49600/displaymanagement/streamParameters",
)
DEFAULT_MAX_FAILURES = 4
DEFAULT_STABLE_SECONDS = 60.0
DEFAULT_POLL_SECONDS = 1.0

ACTIONS = ("status", "enable", "disable", "release", "reinject", "safe_off", "logs")


def mono_time():
    if hasattr(time, "monotonic"):
        return time.monotonic()
    try:
        with open("/proc/uptime", "r") as fh:
            return float(fh.read().split()[0])
    except Exception:
        return time.time()


def read_text(path, limit=65536):
    try:
        with open(path, "rb") as fh:
            return fh.read(limit).decode("utf-8", "replace")
    except Exception:
        return ""


def write_atomic(path, text, mode=0o644):
    parent = os.path.dirname(path)
    if parent and not os.path.isdir(parent):
        os.makedirs(parent)
    tmp = path + ".tmp.%d" % os.getpid()
    data = text if isinstance(text, bytes) else text.encode("utf-8")
    if not data.endswith(b"\n"):
        data += b"\n"
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode)
    try:
        os.write(fd, data)
        os.fsync(fd)
    finally:
        os.close(fd)
    os.chmod(tmp, mode)
    os.rename(tmp, path)


def read_int(path, default=0):
    raw = read_text(path, 64).strip()
    try:
        return int(raw)
    except ValueError:
        return default


def find_pid_by_name(name, proc_root="/proc"):
    """Find the lowest PID whose /proc/<pid>/cmdline basename matches `name`."""
    matches = []
    try:
        entries = os.listdir(proc_root)
    except OSError:
        return None
    for entry in entries:
        if not entry.isdigit():
            continue
        raw = read_text(os.path.join(proc_root, entry, "cmdline"), 4096)
        if not raw:
            continue
        argv = [part for part in raw.split("\x00") if part]
        if not argv:
            continue
        if os.path.basename(argv[0]) == name:
            matches.append(int(entry))
    return min(matches) if matches else None


def run_cmd(argv, timeout=30.0, env=None):
    """Run a subprocess with a bounded timeout (Py2.7 and Py3 compatible)."""
    try:
        proc = subprocess.Popen(
            argv,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            env=env,
        )
    except (IOError, OSError) as exc:
        return -1, "exec failed (%s): %s" % (argv[0], exc)

    chunks = []
    timed_out = False
    deadline = mono_time() + timeout
    fd = proc.stdout.fileno()
    try:
        while True:
            rem = deadline - mono_time()
            if rem <= 0:
                timed_out = True
                break
            wait = 0.1 if rem > 0.1 else rem
            try:
                ready, _, _ = select.select([fd], [], [], wait)
            except (select.error, OSError):
                ready = []
            if ready:
                chunk = os.read(fd, 65536)
                if not chunk:
                    break
                chunks.append(chunk)
            elif proc.poll() is not None:
                break
        if timed_out:
            try:
                proc.terminate()
            except OSError:
                pass
            time.sleep(0.2)
            if proc.poll() is None:
                try:
                    proc.kill()
                except OSError:
                    pass
        try:
            proc.wait()
        except OSError:
            pass
    finally:
        try:
            proc.stdout.close()
        except (IOError, OSError):
            pass

    raw = b"".join(chunks)
    text = raw.decode("utf-8", "replace")
    if timed_out:
        return 124, text + "\n<timeout after %.1fs>" % timeout
    return proc.returncode, text


class ClusterManager(object):
    def __init__(
        self,
        repo_dir,
        state_dir=DEFAULT_STATE_DIR,
        kit_dir=DEFAULT_KIT_DIR,
        rsi_url=DEFAULT_RSI_URL,
        proc_root="/proc",
        max_failures=DEFAULT_MAX_FAILURES,
        stable_seconds=DEFAULT_STABLE_SECONDS,
        poll_seconds=DEFAULT_POLL_SECONDS,
        skip_rsi=False,
        up_cmd=None,
        ctl_cmd=None,
        carplay_pid_fn=None,
        mss_pid_fn=None,
        log_dest=None,
    ):
        self.repo_dir = os.path.abspath(repo_dir)
        self.state_dir = os.path.abspath(state_dir)
        self.kit_dir = os.path.abspath(kit_dir)
        self.req_dir = os.path.join(self.state_dir, "req")
        self.view_dir = os.path.join(self.state_dir, "view")
        self.log_path = os.path.join(self.state_dir, "manager.log")
        self.bootcount_path = os.path.join(self.state_dir, "bootcount")
        self.safemode_path = os.path.join(self.state_dir, "safemode")
        self.enabled_path = os.path.join(self.state_dir, "enabled")
        self.rsi_url = rsi_url
        self.proc_root = proc_root
        self.max_failures = max(1, int(max_failures))
        self.stable_seconds = float(stable_seconds)
        self.poll_seconds = float(poll_seconds)
        self.skip_rsi = bool(skip_rsi)
        self.up_cmd = up_cmd
        self.ctl_cmd = ctl_cmd
        self._carplay_pid_fn = carplay_pid_fn
        self._mss_pid_fn = mss_pid_fn
        self.log_dest = log_dest

        self.running = True
        self.state = "STARTING"
        self.last_error = ""
        self.injected_pid = None
        self.healthy_since = None
        self.boot_cleared = False
        self.last_status_write = 0.0
        self.last_inject_attempt = 0.0
        self.inject_backoff = 5.0

    # ---- filesystem & logging ---------------------------------------------

    def prepare_dirs(self):
        for path, mode in (
            (self.state_dir, 0o755),
            (self.req_dir, 0o777),
            (self.view_dir, 0o755),
        ):
            if not os.path.isdir(path):
                os.makedirs(path)
            try:
                os.chmod(path, mode)
            except OSError:
                pass
        if not os.path.exists(self.enabled_path):
            write_atomic(self.enabled_path, "1", 0o644)

    def log(self, message):
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        if not isinstance(message, bytes):
            msg_bytes = message.encode("utf-8", "replace")
        else:
            msg_bytes = message
        line = ("%s [%s] " % (ts, self.state)).encode("ascii", "replace") + msg_bytes + b"\n"
        try:
            if os.path.isfile(self.log_path) and os.path.getsize(self.log_path) > 256 * 1024:
                os.rename(self.log_path, self.log_path + ".1")
            with open(self.log_path, "ab") as fh:
                fh.write(line)
        except (IOError, OSError):
            pass

    def put_view(self, name, text):
        write_atomic(os.path.join(self.view_dir, name), text, 0o644)

    # ---- safe-mode circuit breaker ----------------------------------------

    def is_safemode(self):
        return os.path.isfile(self.safemode_path)

    def is_enabled(self):
        return read_text(self.enabled_path, 16).strip() != "0"

    def usb_disabled(self):
        for port in range(1, 9):
            marker = "/tmp/USB/PORT%d/PART1/mib3shim.disable" % port
            if os.path.exists(marker):
                return marker
        return None

    def boot_guard_enter(self):
        """Increment bootcount on startup; trip safemode at max_failures."""
        count = read_int(self.bootcount_path, 0) + 1
        write_atomic(self.bootcount_path, str(count), 0o644)
        if count >= self.max_failures and not self.is_safemode():
            write_atomic(
                self.safemode_path,
                "tripped after %d unfinished starts at %s"
                % (count, time.strftime("%Y-%m-%d %H:%M:%S")),
                0o644,
            )
            self.state = "SAFEMODE"
            self.log("SAFEMODE tripped (bootcount=%d >= %d)" % (count, self.max_failures))
            return False
        self.log("boot guard: bootcount=%d/%d" % (count, self.max_failures))
        return not self.is_safemode()

    def clear_safemode(self):
        try:
            os.unlink(self.safemode_path)
        except OSError:
            pass
        write_atomic(self.bootcount_path, "0", 0o644)
        self.boot_cleared = False
        self.healthy_since = None
        self.last_error = ""
        self.log("safemode cleared; bootcount reset to 0")

    def maybe_clear_bootcount(self, now):
        if self.boot_cleared or self.is_safemode():
            return
        if self.healthy_since is None:
            self.healthy_since = now
            return
        if (now - self.healthy_since) >= self.stable_seconds:
            write_atomic(self.bootcount_path, "0", 0o644)
            self.boot_cleared = True
            self.log("system healthy for %.1fs; bootcount reset to 0" % self.stable_seconds)

    # ---- target probes ----------------------------------------------------

    def carplay_pid(self):
        if self._carplay_pid_fn is not None:
            return self._carplay_pid_fn()
        return find_pid_by_name("carplay", self.proc_root)

    def mss_pid(self):
        if self._mss_pid_fn is not None:
            return self._mss_pid_fn()
        return find_pid_by_name("multi-screen-server", self.proc_root)

    def rsi_ready(self):
        if self.skip_rsi:
            return True
        try:
            resp = urlopen(self.rsi_url, timeout=1.5)
            code = getattr(resp, "status", None)
            if code is None and hasattr(resp, "getcode"):
                code = resp.getcode()
            resp.close()
            return code is None or (200 <= int(code) < 500)
        except Exception:
            return False

    # ---- up.sh / pathbctl invocation --------------------------------------

    def _up_argv(self):
        if self.up_cmd:
            return list(self.up_cmd)
        return ["/bin/sh", os.path.join(self.repo_dir, "up.sh")]

    def _ctl_argv(self, subcmd):
        if self.ctl_cmd:
            return list(self.ctl_cmd) + [subcmd]
        kit_ctl = os.path.join(self.kit_dir, "pathbctl")
        if os.path.isfile(kit_ctl):
            return ["/bin/sh", kit_ctl, subcmd]
        return ["/bin/sh", os.path.join(self.repo_dir, "src", "control", "pathbctl"), subcmd]

    def invoke_up(self, pid):
        self.state = "ARMING"
        self.log("invoking up.sh for carplay pid=%s" % pid)
        rc, out = run_cmd(self._up_argv(), timeout=45.0)
        summary = (out or "").strip().splitlines()[-3:]
        if rc == 0:
            self.injected_pid = pid
            self.last_error = ""
            self.state = "ACTIVE"
            self.log("up.sh succeeded for pid=%s (%s)" % (pid, " | ".join(summary)))
            return True, out
        self.last_error = "up.sh rc=%d: %s" % (rc, " | ".join(summary))
        self.state = "ERROR"
        self.log(self.last_error)
        return False, out

    def invoke_ctl(self, subcmd):
        rc, out = run_cmd(self._ctl_argv(subcmd), timeout=15.0)
        return rc, (out or "").strip()

    # ---- status & log bundle ----------------------------------------------

    def status_text(self):
        cp = self.carplay_pid()
        mss = self.mss_pid()
        _, ctl_out = self.invoke_ctl("status")
        lines = [
            "MIB3 CarPlay Cluster Manager v%s" % VERSION,
            "Time:       %s" % time.strftime("%Y-%m-%d %H:%M:%S"),
            "State:      %s" % self.state,
            "Enabled:    %s" % ("YES" if self.is_enabled() else "NO"),
            "Safemode:   %s (bootcount=%d/%d)"
            % ("YES" if self.is_safemode() else "NO", read_int(self.bootcount_path, 0), self.max_failures),
            "CarPlay:    pid=%s (injected=%s)" % (cp or "-", self.injected_pid or "-"),
            "MS-S:       pid=%s" % (mss or "-"),
            "Boot clear: %s" % ("YES" if self.boot_cleared else "pending"),
        ]
        if self.last_error:
            lines.append("Last error: %s" % self.last_error)
        if ctl_out:
            lines.append("--- pathbctl status ---")
            lines.append(ctl_out)
        return "\n".join(lines)

    def collect_logs(self):
        dest_root = self.log_dest
        if not dest_root:
            for candidate in ("/tmp/USB/PORT1/PART1", "/tmp/USB/PORT2/PART1"):
                if os.path.isdir(candidate) and os.access(candidate, os.W_OK):
                    dest_root = candidate
                    break
        if not dest_root:
            dest_root = self.state_dir
        bundle = os.path.join(dest_root, "MIB3-CLUSTER-LOGS-" + time.strftime("%Y%m%d-%H%M%S"))
        os.makedirs(bundle)
        sources = (
            self.log_path,
            self.log_path + ".1",
            self.bootcount_path,
            self.safemode_path,
            os.path.join(self.kit_dir, "up.log"),
            "/tmp/mib3shim.log",
            "/dev/shm/pathb_daemon.log",
            "/dev/shm/pathb_daemon.state",
            "/dev/shm/pathb_sender.log",
            "/dev/shm/pathb_deliver.log",
        )
        copied = 0
        for src in sources:
            if os.path.isfile(src) and not os.path.islink(src):
                try:
                    if os.path.getsize(src) < 4 * 1024 * 1024:
                        dst = os.path.join(bundle, src.lstrip("/").replace("/", "_"))
                        shutil.copyfile(src, dst)
                        copied += 1
                except (IOError, OSError):
                    pass
        write_atomic(os.path.join(bundle, "status.txt"), self.status_text(), 0o644)
        return "Saved %d log file(s) to %s" % (copied + 1, bundle)

    # ---- control commands -------------------------------------------------

    def handle_action(self, action):
        if action == "status":
            txt = self.status_text()
            self.put_view("status.txt", txt)
            return txt
        if action == "safe_off":
            self.clear_safemode()
            return "Safemode cleared; bootcount reset to 0."
        if action == "enable":
            write_atomic(self.enabled_path, "1", 0o644)
            self.injected_pid = None
            self.last_inject_attempt = 0.0
            self.log("enabled by command")
            return "Cluster manager enabled."
        if action == "disable":
            write_atomic(self.enabled_path, "0", 0o644)
            self.invoke_ctl("release")
            self.invoke_ctl("stop")
            self.injected_pid = None
            self.state = "DISABLED"
            self.log("disabled by command")
            return "Cluster manager disabled (cluster released and supervisor stopped)."
        if action == "release":
            rc, out = self.invoke_ctl("release")
            return "release rc=%d\n%s" % (rc, out)
        if action == "reinject":
            if self.is_safemode():
                return "Refused: safemode is active (run safe_off first)."
            cp = self.carplay_pid()
            if not cp:
                return "CarPlay is not running."
            ok, out = self.invoke_up(cp)
            return ("Re-injected into carplay pid=%s.\n" % cp if ok else "Re-inject failed.\n") + out[-800:]
        if action == "logs":
            return self.collect_logs()
        return "Unknown action: %s" % action

    def drain_requests(self):
        try:
            names = sorted(os.listdir(self.req_dir))
        except OSError:
            return
        for name in names:
            req_path = os.path.join(self.req_dir, name)
            if name not in ACTIONS:
                try:
                    os.unlink(req_path)
                except OSError:
                    pass
                continue
            try:
                res = self.handle_action(name)
            except Exception as exc:
                res = "Error: %r" % exc
            self.put_view("result_%s.txt" % name, res)
            self.put_view("last.txt", "%s %s: %s" % (time.strftime("%H:%M:%S"), name, res.splitlines()[0] if res else "ok"))
            try:
                os.unlink(req_path)
            except OSError:
                pass

    # ---- single loop tick -------------------------------------------------

    def tick(self):
        now = mono_time()
        self.drain_requests()

        if self.is_safemode():
            self.state = "SAFEMODE"
        elif not self.is_enabled():
            self.state = "DISABLED"
        elif self.usb_disabled():
            if self.state != "DISABLED_USB":
                marker = self.usb_disabled()
                self.log("USB kill-switch detected (%s); skipping/stopping cluster lane" % marker)
                if self.injected_pid is not None:
                    self.invoke_ctl("release")
                    self.invoke_ctl("stop")
                    self.injected_pid = None
                self.healthy_since = None
                if not self.boot_cleared and not self.is_safemode():
                    write_atomic(self.bootcount_path, "0", 0o644)
                    self.boot_cleared = True
                self.state = "DISABLED_USB"
        else:
            cp = self.carplay_pid()
            if not cp:
                self.state = "WAITING_CARPLAY"
                self.injected_pid = None
                self.healthy_since = None
            elif not self.rsi_ready():
                self.state = "WAITING_RSI"
                self.healthy_since = None
            else:
                if self.injected_pid != cp:
                    if (now - self.last_inject_attempt) >= self.inject_backoff:
                        self.last_inject_attempt = now
                        self.invoke_up(cp)
                else:
                    self.state = "ACTIVE"
                    self.maybe_clear_bootcount(now)

        if (now - self.last_status_write) >= 2.0 or self.last_status_write == 0.0:
            self.last_status_write = now
            self.put_view("status.txt", self.status_text())

    def run_loop(self, max_ticks=0, boot_guard=True):
        self.prepare_dirs()
        self.log("cluster_manager v%s starting (repo=%s state=%s)" % (VERSION, self.repo_dir, self.state_dir))
        if boot_guard:
            self.boot_guard_enter()

        def _stop(signum, _frame):
            self.log("received signal %d; stopping" % signum)
            self.running = False

        signal.signal(signal.SIGTERM, _stop)
        signal.signal(signal.SIGINT, _stop)

        ticks = 0
        while self.running:
            self.tick()
            ticks += 1
            if max_ticks and ticks >= max_ticks:
                break
            time.sleep(self.poll_seconds)
        self.log("cluster_manager stopped cleanly")
        return 0


def send_command(state_dir, action, timeout=15.0):
    if action not in ACTIONS:
        print("Unknown action %r. Valid: %s" % (action, ", ".join(ACTIONS)), file=sys.stderr)
        return 2
    req_path = os.path.join(state_dir, "req", action)
    res_path = os.path.join(state_dir, "view", "result_%s.txt" % action)
    if not os.path.isdir(os.path.dirname(req_path)):
        print("Manager is not running (missing %s)." % os.path.dirname(req_path), file=sys.stderr)
        return 1
    try:
        open(req_path, "w").close()
    except (IOError, OSError) as exc:
        print("Cannot submit command: %s" % exc, file=sys.stderr)
        return 1
    deadline = mono_time() + timeout
    while os.path.exists(req_path) and mono_time() < deadline:
        time.sleep(0.1)
    if os.path.exists(req_path):
        try:
            os.unlink(req_path)
        except OSError:
            pass
        print("Timed out waiting for cluster_manager to process %r." % action, file=sys.stderr)
        return 1
    print(read_text(res_path).rstrip())
    return 0


def parse_args(argv):
    opts = {
        "mode": None,
        "action": None,
        "repo_dir": os.path.abspath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..")),
        "state_dir": DEFAULT_STATE_DIR,
        "kit_dir": DEFAULT_KIT_DIR,
        "rsi_url": DEFAULT_RSI_URL,
        "max_failures": DEFAULT_MAX_FAILURES,
        "stable_seconds": DEFAULT_STABLE_SECONDS,
        "poll_seconds": DEFAULT_POLL_SECONDS,
        "skip_rsi": False,
        "boot_guard": True,
        "max_ticks": 0,
        "timeout": 15.0,
        "log_dest": None,
    }
    i = 1
    while i < len(argv):
        a = argv[i]
        if a in ("run", "status", "cmd") and opts["mode"] is None:
            opts["mode"] = a
            if a == "cmd" and i + 1 < len(argv):
                opts["action"] = argv[i + 1]
                i += 2
                continue
            i += 1
        elif a == "--repo" and i + 1 < len(argv):
            opts["repo_dir"] = argv[i + 1]; i += 2
        elif a == "--state-dir" and i + 1 < len(argv):
            opts["state_dir"] = argv[i + 1]; i += 2
        elif a == "--kit-dir" and i + 1 < len(argv):
            opts["kit_dir"] = argv[i + 1]; i += 2
        elif a == "--rsi-url" and i + 1 < len(argv):
            opts["rsi_url"] = argv[i + 1]; i += 2
        elif a == "--max-failures" and i + 1 < len(argv):
            opts["max_failures"] = int(argv[i + 1]); i += 2
        elif a == "--stable-seconds" and i + 1 < len(argv):
            opts["stable_seconds"] = float(argv[i + 1]); i += 2
        elif a == "--poll-seconds" and i + 1 < len(argv):
            opts["poll_seconds"] = float(argv[i + 1]); i += 2
        elif a == "--max-ticks" and i + 1 < len(argv):
            opts["max_ticks"] = int(argv[i + 1]); i += 2
        elif a == "--timeout" and i + 1 < len(argv):
            opts["timeout"] = float(argv[i + 1]); i += 2
        elif a == "--log-dest" and i + 1 < len(argv):
            opts["log_dest"] = argv[i + 1]; i += 2
        elif a == "--skip-rsi":
            opts["skip_rsi"] = True; i += 1
        elif a == "--no-boot-guard":
            opts["boot_guard"] = False; i += 1
        else:
            print("Usage: cluster_manager.py run|status|cmd <action> [options]", file=sys.stderr)
            return None
    if not opts["mode"]:
        print("Usage: cluster_manager.py run|status|cmd <action> [options]", file=sys.stderr)
        return None
    return opts


def main(argv):
    opts = parse_args(argv)
    if opts is None:
        return 2
    if opts["mode"] == "cmd":
        if not opts["action"]:
            print("Missing action. Valid: %s" % ", ".join(ACTIONS), file=sys.stderr)
            return 2
        return send_command(opts["state_dir"], opts["action"], opts["timeout"])
    if opts["mode"] == "status":
        view_status = os.path.join(opts["state_dir"], "view", "status.txt")
        if os.path.isfile(view_status):
            print(read_text(view_status).rstrip())
            return 0
        print("No status file at %s (cluster_manager not running?)." % view_status)
        return 1
    mgr = ClusterManager(
        repo_dir=opts["repo_dir"],
        state_dir=opts["state_dir"],
        kit_dir=opts["kit_dir"],
        rsi_url=opts["rsi_url"],
        max_failures=opts["max_failures"],
        stable_seconds=opts["stable_seconds"],
        poll_seconds=opts["poll_seconds"],
        skip_rsi=opts["skip_rsi"],
        log_dest=opts["log_dest"],
    )
    return mgr.run_loop(max_ticks=opts["max_ticks"], boot_guard=opts["boot_guard"])


if __name__ == "__main__":
    sys.exit(main(sys.argv))
