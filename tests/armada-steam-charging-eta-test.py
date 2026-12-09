import importlib.machinery
import importlib.util
import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

try:
    import gi

    gi.require_version("Gio", "2.0")
    from gi.repository import Gio, GLib
except (ImportError, ValueError):
    Gio = GLib = None


ROOT = Path(__file__).resolve().parents[1]

loader = importlib.machinery.SourceFileLoader(
    "armada_steam_charging_eta",
    str(ROOT / "system_files/usr/libexec/armada/armada-steam-charging-eta"),
)
spec = importlib.util.spec_from_loader(loader.name, loader)
eta = importlib.util.module_from_spec(spec)
loader.exec_module(eta)
eta.GLib = GLib
eta.Gio = Gio


class FakeConnection:
    def __init__(self, device_props, on_battery):
        self.device_props = dict(device_props)
        self.on_battery = on_battery
        self.calls = 0

    def call_sync(self, _bus, path, _iface, method, params, *_rest):
        self.calls += 1
        if method == "GetAll" and path == eta.DEVICE_PATH:
            return GLib.Variant("(a{sv})", ({k: self._variant(k, v)
                                             for k, v in self.device_props.items()},))
        if method == "Get" and path == eta.ROOT_PATH:
            return GLib.Variant("(v)", (GLib.Variant("b", self.on_battery),))
        raise AssertionError(f"unexpected call: {method} {path} {params}")

    @staticmethod
    def _variant(key, value):
        if key == "State":
            return GLib.Variant("u", value)
        if key == "Percentage":
            return GLib.Variant("d", value)
        return GLib.Variant("x", value)


class BuildValuesTest(unittest.TestCase):
    def test_charging_and_discharging_formatting(self):
        charging = eta.build_values(1, False, 64.5, 1800, 9999)
        self.assertEqual(charging, {
            "ac_status": "Connected",
            "battery_percent": "64.50",
            "battery_status": "Charging",
            "secs_until_battery_full": 1800,
            "secs_until_shutdown_request": -1,
        })

        discharging = eta.build_values(2, True, 88.0, 120, 7200)
        self.assertEqual(discharging, {
            "ac_status": "Disconnected",
            "battery_percent": "88.00",
            "battery_status": "Discharging",
            "secs_until_battery_full": -1,
            "secs_until_shutdown_request": 7200,
        })

        full = eta.build_values(4, False, 100.0, 0, 0)
        self.assertEqual(full["battery_status"], "Full")
        self.assertEqual(full["secs_until_battery_full"], -1)
        self.assertEqual(full["secs_until_shutdown_request"], -1)


@unittest.skipUnless(GLib, "needs PyGObject (python3-gobject)")
class PublisherDbusTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.vpower = Path(self.tmp.name)

    def test_sync_and_dedup_writes_no_subprocess(self):
        conn = FakeConnection(
            {"State": 4, "Percentage": 100.0, "TimeToFull": 0, "TimeToEmpty": 0},
            on_battery=False,
        )
        pub = eta.VpowerPublisher(connection=conn, root=self.vpower)
        with patch.object(subprocess, "check_output", side_effect=AssertionError("must not spawn busctl")):
            self.assertTrue(pub.sync())

        self.assertEqual((self.vpower / "ac_status").read_text(), "Connected\n")
        self.assertEqual((self.vpower / "battery_percent").read_text(), "100.00\n")
        self.assertEqual((self.vpower / "battery_status").read_text(), "Full\n")
        self.assertEqual((self.vpower / "secs_until_battery_full").read_text(), "-1\n")
        self.assertEqual((self.vpower / "secs_until_shutdown_request").read_text(), "-1\n")

        # Irrelevant property change or identical value must not rewrite files.
        with patch.object(eta, "write", wraps=eta.write) as write_spy:
            pub.on_properties_changed(
                conn, None, eta.DEVICE_PATH, eta.DEVICE_IFACE, "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (eta.DEVICE_IFACE, {"Temperature": GLib.Variant("d", 31.2)}, [])),
            )
            pub.on_properties_changed(
                conn, None, eta.DEVICE_PATH, eta.DEVICE_IFACE, "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (eta.DEVICE_IFACE, {"Percentage": GLib.Variant("d", 100.0)}, [])),
            )
            self.assertEqual(write_spy.call_count, 0)

            # Real property change rewrites only affected files.
            pub.on_properties_changed(
                conn, None, eta.ROOT_PATH, eta.ROOT_IFACE, "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (eta.ROOT_IFACE, {"OnBattery": GLib.Variant("b", True)}, [])),
            )
            pub.on_properties_changed(
                conn, None, eta.DEVICE_PATH, eta.DEVICE_IFACE, "PropertiesChanged",
                GLib.Variant("(sa{sv}as)", (eta.DEVICE_IFACE, {
                    "State": GLib.Variant("u", 2),
                    "Percentage": GLib.Variant("d", 99.5),
                    "TimeToEmpty": GLib.Variant("x", 14400),
                }, [])),
            )
            self.assertEqual(write_spy.call_count, 4)  # ac_status + status/pct/secs_until_shutdown_request

        self.assertEqual((self.vpower / "ac_status").read_text(), "Disconnected\n")
        self.assertEqual((self.vpower / "battery_percent").read_text(), "99.50\n")
        self.assertEqual((self.vpower / "battery_status").read_text(), "Discharging\n")
        self.assertEqual((self.vpower / "secs_until_shutdown_request").read_text(), "14400\n")


if __name__ == "__main__":
    unittest.main()
