#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Offline unit tests for src/control/cluster_manager.py."""
import os
import shutil
import sys
import tempfile
import time

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))
sys.path.insert(0, os.path.join(REPO, "src", "control"))

import cluster_manager as cm  # noqa: E402


def make_stub_script(path, body):
    with open(path, "w") as fh:
        fh.write("#!/bin/sh\n" + body + "\n")
    os.chmod(path, 0o755)
    return path


def run_tests():
    tmp = tempfile.mkdtemp(prefix="mib3_mgr_test_", dir="/tmp")
    failures = []

    def check(name, cond, detail=""):
        if cond:
            print("  ok   ", name)
        else:
            print("  FAIL ", name, ("-- " + detail) if detail else "")
            failures.append(name)

    try:
        state_dir = os.path.join(tmp, "state")
        kit_dir = os.path.join(tmp, "kit")
        log_dest = os.path.join(tmp, "usb")
        os.makedirs(kit_dir)
        os.makedirs(log_dest)

        events = os.path.join(tmp, "events.log")
        up_sh = make_stub_script(
            os.path.join(tmp, "fake_up.sh"),
            'echo "up" >> "%s"; echo "up ok"; exit 0' % events,
        )
        ctl_sh = make_stub_script(
            os.path.join(tmp, "fake_ctl.sh"),
            'echo "ctl:$1" >> "%s"; echo "state=IDLE"; exit 0' % events,
        )

        # ---- 1. Readiness wait + initial inject + PID-change reinject -----
        cp_box = [None]
        rsi_ok = [False]
        mgr = cm.ClusterManager(
            repo_dir=REPO,
            state_dir=state_dir,
            kit_dir=kit_dir,
            max_failures=4,
            stable_seconds=0.15,
            poll_seconds=0.02,
            skip_rsi=False,
            up_cmd=["/bin/sh", up_sh],
            ctl_cmd=["/bin/sh", ctl_sh],
            carplay_pid_fn=lambda: cp_box[0],
            mss_pid_fn=lambda: 500,
            log_dest=log_dest,
        )
        mgr.rsi_ready = lambda: rsi_ok[0]
        mgr.inject_backoff = 0.0
        mgr.prepare_dirs()
        mgr.boot_guard_enter()

        up_lines = lambda: [l for l in cm.read_text(events).splitlines() if l == "up"]

        mgr.tick()
        check("waits when carplay is absent", mgr.state == "WAITING_CARPLAY")
        check("does not call up.sh before carplay starts", up_lines() == [])

        cp_box[0] = 1001
        mgr.tick()
        check("waits when RSI is not ready", mgr.state == "WAITING_RSI")
        check("does not call up.sh before RSI is ready", up_lines() == [])

        rsi_ok[0] = True
        mgr.tick()
        check("arms and enters ACTIVE once carplay + RSI are ready", mgr.state == "ACTIVE")
        check("records injected carplay PID", mgr.injected_pid == 1001)
        check("invoked up.sh exactly once", up_lines() == ["up"])

        # Stability resets bootcount to 0
        mgr.tick()
        time.sleep(0.2)
        mgr.tick()
        check("bootcount resets to 0 after stable window", cm.read_int(mgr.bootcount_path, -1) == 0)
        check("boot_cleared flag set", mgr.boot_cleared)

        # CarPlay restarts with a new PID -> auto reinject
        cp_box[0] = 2002
        mgr.tick()
        check("auto-reinjects when carplay PID changes", mgr.injected_pid == 2002)
        check("up.sh called a second time", up_lines() == ["up", "up"])

        # ---- 2. File-queue IPC: disable / enable / release / logs ---------
        open(os.path.join(mgr.req_dir, "disable"), "w").close()
        mgr.tick()
        check("disable transitions to DISABLED", mgr.state == "DISABLED")
        check("disable sets enabled=0", not mgr.is_enabled())
        ev_lines = cm.read_text(events).splitlines()
        check("disable calls pathbctl release and stop", "ctl:release" in ev_lines and "ctl:stop" in ev_lines)
        check("disable writes view result", "disabled" in cm.read_text(os.path.join(mgr.view_dir, "result_disable.txt")).lower())

        open(os.path.join(mgr.req_dir, "enable"), "w").close()
        mgr.tick()
        check("enable restores ACTIVE via up.sh", mgr.state == "ACTIVE" and mgr.injected_pid == 2002)

        open(os.path.join(mgr.req_dir, "logs"), "w").close()
        mgr.tick()
        bundles = [d for d in os.listdir(log_dest) if d.startswith("MIB3-CLUSTER-LOGS-")]
        check("logs creates timestamped bundle", len(bundles) == 1)
        if bundles:
            bpath = os.path.join(log_dest, bundles[0])
            check("log bundle contains status.txt and manager.log",
                  os.path.isfile(os.path.join(bpath, "status.txt")) and
                  any(f.endswith("manager.log") for f in os.listdir(bpath)))

        # Unknown request file is safely ignored and deleted
        bogus = os.path.join(mgr.req_dir, "bogus_cmd")
        open(bogus, "w").close()
        mgr.tick()
        check("unknown request file cleaned up", not os.path.exists(bogus))

        # ---- 3. Safemode circuit breaker after 4 unfinished boots ---------
        sm_state = os.path.join(tmp, "sm_state")
        sm_events = os.path.join(tmp, "sm_events.log")
        sm_up = make_stub_script(
            os.path.join(tmp, "sm_up.sh"),
            'echo "up" >> "%s"; exit 0' % sm_events,
        )
        for boot_idx in range(1, 5):
            m = cm.ClusterManager(
                repo_dir=REPO,
                state_dir=sm_state,
                kit_dir=kit_dir,
                max_failures=4,
                stable_seconds=60.0,
                skip_rsi=True,
                up_cmd=["/bin/sh", sm_up],
                ctl_cmd=["/bin/sh", ctl_sh],
                carplay_pid_fn=lambda: 3003,
                mss_pid_fn=lambda: 500,
            )
            m.prepare_dirs()
            allowed = m.boot_guard_enter()
            if boot_idx < 4:
                check("boot %d allowed before threshold" % boot_idx, allowed and not m.is_safemode())
            else:
                check("boot 4 trips safemode", (not allowed) and m.is_safemode())
                m.tick()
                check("safemode blocks up.sh execution", m.state == "SAFEMODE" and not os.path.exists(sm_events))
                open(os.path.join(m.req_dir, "safe_off"), "w").close()
                m.tick()
                check("safe_off clears safemode and resets bootcount", (not m.is_safemode()) and cm.read_int(m.bootcount_path, -1) == 0)
                check("arms after safe_off", m.state == "ACTIVE" and os.path.exists(sm_events))

        # ---- 4. up.sh failure enters ERROR without crashing ---------------
        fail_up = make_stub_script(os.path.join(tmp, "fail_up.sh"), "echo boom; exit 1")
        fm = cm.ClusterManager(
            repo_dir=REPO,
            state_dir=os.path.join(tmp, "fail_state"),
            kit_dir=kit_dir,
            skip_rsi=True,
            up_cmd=["/bin/sh", fail_up],
            ctl_cmd=["/bin/sh", ctl_sh],
            carplay_pid_fn=lambda: 4004,
            mss_pid_fn=lambda: 500,
        )
        fm.prepare_dirs()
        fm.tick()
        check("failed up.sh enters ERROR state", fm.state == "ERROR" and "rc=1" in fm.last_error)

        # ---- 5. USB kill-switch (mib3shim.disable) -------------------------
        usb_state = os.path.join(tmp, "usb_state")
        usb_events = os.path.join(tmp, "usb_events.log")
        usb_up = make_stub_script(
            os.path.join(tmp, "usb_up.sh"),
            'echo "up" >> "%s"; exit 0' % usb_events,
        )
        usb_ctl = make_stub_script(
            os.path.join(tmp, "usb_ctl.sh"),
            'echo "ctl:$1" >> "%s"; exit 0' % usb_events,
        )
        um = cm.ClusterManager(
            repo_dir=REPO,
            state_dir=usb_state,
            kit_dir=kit_dir,
            skip_rsi=True,
            up_cmd=["/bin/sh", usb_up],
            ctl_cmd=["/bin/sh", usb_ctl],
            carplay_pid_fn=lambda: 5005,
            mss_pid_fn=lambda: 500,
        )
        um.inject_backoff = 0.0
        um.prepare_dirs()
        um.boot_guard_enter()
        um.tick()
        check("usb kill-switch test starts ACTIVE", um.state == "ACTIVE" and um.injected_pid == 5005)

        fake_marker = "/tmp/USB/PORT2/PART1/mib3shim.disable"
        orig_exists = os.path.exists
        os.path.exists = lambda p: True if p == fake_marker else orig_exists(p)
        try:
            check("usb_disabled detects marker", um.usb_disabled() == fake_marker)
            um.tick()
            uev = cm.read_text(usb_events).splitlines()
            check("usb kill-switch enters DISABLED_USB", um.state == "DISABLED_USB")
            check("usb kill-switch calls release and stop", "ctl:release" in uev and "ctl:stop" in uev)
            check("usb kill-switch clears injected_pid and bootcount", um.injected_pid is None and um.boot_cleared and cm.read_int(um.bootcount_path, -1) == 0)
        finally:
            os.path.exists = orig_exists

        um.tick()
        check("removing usb kill-switch restores ACTIVE", um.state == "ACTIVE" and um.injected_pid == 5005)

    finally:
        shutil.rmtree(tmp, ignore_errors=True)

    print("\n%d failure(s)" % len(failures))
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(run_tests())
