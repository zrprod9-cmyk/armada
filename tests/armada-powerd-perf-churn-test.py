import importlib.machinery
import importlib.util
import json
import os
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch


ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "system_files/usr/lib/armada"))
import armada_perf

loader = importlib.machinery.SourceFileLoader(
    "armada_powerd", str(ROOT / "system_files/usr/libexec/armada/armada-powerd")
)
spec = importlib.util.spec_from_loader(loader.name, loader)
powerd = importlib.util.module_from_spec(spec)
loader.exec_module(powerd)


class FakeVariant:
    def __init__(self, signature, value):
        self.signature = signature
        self.value = value

    def unpack(self):
        return self.value


powerd.GLib = type("FakeGLib", (), {"Variant": FakeVariant})


class FakeProc:
    def __init__(self, command, **_kwargs):
        self.command = command
        self.returncode = None

    def poll(self):
        return self.returncode

    def terminate(self):
        self.returncode = 0

    def wait(self, timeout=None):
        return 0


class PowerdPerfChurnTest(unittest.TestCase):
    def setUp(self):
        self.work = tempfile.TemporaryDirectory()
        self.addCleanup(self.work.cleanup)
        self.root = Path(self.work.name)

    def _make_daemon(self):
        factory = self.root / "factory.conf"
        factory.write_text((ROOT / "system_files/usr/share/armada/power-profiles.conf").read_text())
        user = self.root / "user.conf"
        self.enterContext(patch.object(powerd, "FACTORY_CONFIG_FILE", factory))
        self.enterContext(patch.object(powerd, "CONFIG_FILE", user))
        d = powerd.ArmadaPower.__new__(powerd.ArmadaPower)
        (d.default_profile, d.underclock_config, d.fan_curves,
         d.profile_config, d.fan_config, d.suspend_config,
         d.system_config) = d.parse_config()
        d.env = {"ARMADA_SOC_CLASS": "SM8550"}
        d.apply_underclock_refs()
        d.profile = "balanced"
        d.gpu_level = "auto"
        d.manual_gpu_clock = 0
        d.gpu_manual_shown = {}
        d.smoothed_temp = 0.0
        d.fan_control_signature = None
        d.last_pwm = 51
        d.suspended = False
        d.suspend_save = {}
        d.connection = None
        d.scx_child = None
        d.scx_spec = None
        d.scx_failed = None
        d.scx_warned = set()
        d.invalidate_fan_cache()
        d.perf_state_sig = None
        d.perf_state_cache = {}
        d.gamescope_pids_cache = []
        d.gamescope_scan_at = 0.0
        d.gpu = None
        d.cpu_policies = []
        d.fan_hwmon = None
        d.fan_pwm = None
        d.fan_enable = None
        d.fan_rpm = None
        return d

    def test_apply_gamescope_skips_matching_state_and_custom_child(self):
        set_sched, set_prio, set_aff = [], [], []
        all_cpus = [0, 1, 2, 3, 4, 5, 6, 7]
        mask = {3, 4, 5, 6, 7}
        tid_affinities = {101: mask, 102: mask, 201: mask, 202: {0, 1}}

        with (
            patch.object(armada_perf, "online_cpus", return_value=all_cpus),
            patch.object(armada_perf, "process_tids", side_effect=lambda pid: [101, 102] if pid == 10 else [201, 202]),
            patch.object(armada_perf, "child_pids", return_value=[20]),
            patch.object(os, "sched_getscheduler", return_value=os.SCHED_OTHER | os.SCHED_RESET_ON_FORK),
            patch.object(os, "getpriority", return_value=-20),
            patch.object(os, "sched_getaffinity", side_effect=lambda tid: set(tid_affinities[tid])),
            patch.object(os, "sched_setscheduler", side_effect=lambda *a: set_sched.append(a)),
            patch.object(os, "setpriority", side_effect=lambda *a: set_prio.append(a)),
            patch.object(os, "sched_setaffinity", side_effect=lambda *a: set_aff.append(a)),
            patch("builtins.open", side_effect=lambda p, *a, **kw: open_fake(p)),
        ):
            import io
            def open_fake(p):
                if p == "/proc/20/comm":
                    return io.StringIO("steam\n")
                raise OSError(p)

            armada_perf.apply_gamescope({"gamescopeNice": -20, "gamescopeCores": [3, 4, 5, 6, 7]}, pids=[10])

        self.assertEqual(set_sched, [])
        self.assertEqual(set_prio, [])
        # Only child tid 201 (which inherited gamescope's mask) is reset; tid 202 ({0, 1}) is untouched!
        self.assertEqual(set_aff, [(201, set(all_cpus))])

    def test_fan_tick_skips_redundant_sysfs_and_dbus_and_resets_on_s2idle_wake(self):
        d = self._make_daemon()
        hwmon = self.root / "hwmon0"
        hwmon.mkdir()
        (hwmon / "name").write_text("pwmfan\n")
        (hwmon / "pwm1_enable").write_text("3\n")
        (hwmon / "pwm1").write_text("51\n")
        (hwmon / "fan1_input").write_text("2000\n")
        d.fan_hwmon = hwmon
        d.fan_pwm = hwmon / "pwm1"
        d.fan_enable = hwmon / "pwm1_enable"
        d.fan_rpm = hwmon / "fan1_input"
        d.temp_paths = []
        d.perf_tick = lambda: None
        emitted = []
        d.emit_properties = lambda ch: emitted.append({k: v.unpack() for k, v in ch.items()})
        d.connection = object()

        temps = [30]
        d.read_temp = lambda: temps[0]

        writes = []
        orig_write_text = powerd.write_text
        def spy_write(path, value):
            writes.append((Path(path).name, str(value)))
            return orig_write_text(path, value)

        with patch.object(powerd, "write_text", side_effect=spy_write):
            d.fan_tick()
            self.assertEqual(writes, [("pwm1_enable", "3"), ("pwm1", "51")])
            self.assertEqual(len(emitted), 1)
            self.assertEqual(emitted[0], {"FanPwm": 51, "FanRpm": 2000, "Temperature": 30})

            writes.clear()
            emitted.clear()
            # Steady state: zero sysfs writes, zero D-Bus signals.
            d.fan_tick()
            self.assertEqual(writes, [])
            self.assertEqual(emitted, [])

            # Wake from s2idle when SoC cooled from 80C to 30C: resets smoothed_temp and forces fan refresh.
            d.smoothed_temp = 80.0
            d.handle_prepare_for_sleep(None, None, None, None, None, FakeVariant("(b)", (False,)))
            self.assertEqual(d.smoothed_temp, 30.0)
            self.assertIn(("pwm1_enable", "3"), writes)
            self.assertIn(("pwm1", "51"), writes)

    def test_gpu_performance_governor_and_scx_schedutil_switch(self):
        d = self._make_daemon()
        gpu = self.root / "3d00000.gpu"
        gpu.mkdir()
        (gpu / "available_frequencies").write_text("220000000 500000000 680000000\n")
        (gpu / "available_governors").write_text("userspace performance simple_ondemand\n")
        (gpu / "governor").write_text("simple_ondemand\n")
        (gpu / "min_freq").write_text("220000000\n")
        (gpu / "max_freq").write_text("680000000\n")
        d.gpu = gpu

        policy = self.root / "cpufreq/policy0"
        schedutil_dir = self.root / "cpufreq/schedutil"
        (policy / "conservative").mkdir(parents=True)
        schedutil_dir.mkdir(parents=True)
        (schedutil_dir / "rate_limit_us").write_text("500\n")
        (policy / "scaling_available_governors").write_text("conservative ondemand performance schedutil\n")
        (policy / "scaling_available_frequencies").write_text("300000 1000000 1555200\n")
        (policy / "scaling_governor").write_text("conservative\n")
        (policy / "scaling_min_freq").write_text("300000\n")
        (policy / "scaling_max_freq").write_text("1555200\n")
        d.cpu_policies = [policy]

        d.profile = "performance"
        d.apply_profile()
        self.assertEqual((gpu / "governor").read_text().strip(), "performance")

        d.profile = "balanced"
        d.apply_profile()
        self.assertEqual((gpu / "governor").read_text().strip(), "simple_ondemand")
        self.assertEqual((policy / "scaling_governor").read_text().strip(), "conservative")

        with patch.object(powerd.subprocess, "Popen", FakeProc), patch.object(powerd.os.path, "exists", return_value=True):
            d.enforce_scheduler({"scheduler": "lavd"})
            self.assertEqual((policy / "scaling_governor").read_text().strip(), "schedutil")
            self.assertEqual((schedutil_dir / "rate_limit_us").read_text().strip(), "2000")

            # Profile switch keeps schedutil while scx is active.
            d.profile = "eco"
            d.apply_profile()
            self.assertEqual((policy / "scaling_governor").read_text().strip(), "schedutil")

            # Returning to EEVDF restores the profile's governor.
            d.enforce_scheduler({"scheduler": "eevdf"})
            self.assertEqual((policy / "scaling_governor").read_text().strip(), "conservative")

    def test_perf_tick_skips_proc_scan_when_cached_and_suspended(self):
        d = self._make_daemon()
        state_file = self.root / "perf-state.json"
        state_file.write_text(json.dumps({"global": {"gamescopeNice": -20}}))
        scan_calls = []
        apply_calls = []

        d.suspended = True
        with (
            patch.object(armada_perf, "STATE_FILE", state_file),
            patch.object(armada_perf, "gamescope_pids", side_effect=lambda: scan_calls.append(1) or []),
            patch.object(armada_perf, "apply_gamescope", side_effect=lambda v, pids=None: apply_calls.append(pids)),
        ):
            d.fan_tick()
            self.assertEqual(apply_calls, [])

            d.suspended = False
            d.perf_tick()
            d.perf_tick()
            d.perf_tick()
        self.assertEqual(len(scan_calls), 1)


if __name__ == "__main__":
    unittest.main()
