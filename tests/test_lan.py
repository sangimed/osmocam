"""Hardware-free regression tests for OsmoCam's LAN mode."""
import argparse
import asyncio
import contextlib
import io
import unittest
from unittest.mock import AsyncMock, MagicMock, patch

import osmocam


class CliTests(unittest.TestCase):
    def invoke(self, *argv):
        with patch("sys.argv", ["osmocam.py", *argv]), patch(
            "osmocam.run", new_callable=AsyncMock
        ) as run, contextlib.redirect_stderr(io.StringIO()):
            osmocam.main()
            return run.await_args.args[0]

    def test_default_direct(self):
        self.assertEqual(self.invoke().network_mode, "direct")

    def test_lan_ipv4(self):
        args = self.invoke("--network-mode", "lan", "--camera-ip", "192.168.1.50")
        self.assertEqual(args.camera_ip, "192.168.1.50")

    def test_invalid_arguments(self):
        for argv in [
            ["--network-mode", "lan"],
            ["--camera-ip", "192.168.1.50"],
            ["--ssid", "router"],
            *[["--network-mode", "lan", "--camera-ip", ip]
              for ip in ("bad", "::1", "127.0.0.1", "0.0.0.0", "224.0.0.1")],
        ]:
            with self.subTest(argv=argv), self.assertRaises(SystemExit) as exc:
                self.invoke(*argv)
            self.assertEqual(exc.exception.code, 2)


class TransportTests(unittest.IsolatedAsyncioTestCase):
    async def exercise(self, mode="lan", ssid=None, join_error=None):
        args = argparse.Namespace(
            network_mode=mode, camera_ip="192.168.1.50", ssid=ssid,
            no_vcam=True, fps=30, preview_port=0, address="AA",
            home=None, interface=None, seconds=0, approve_timeout=1,
            join_timeout=1, stall=3, report=10,
        )
        with contextlib.ExitStack() as stack:
            def mock(name, **kwargs):
                return stack.enter_context(patch("osmocam." + name, **kwargs))

            mock("sys.platform", new="win32")
            outputs = mock("Outputs").return_value
            decoder = mock("VideoDecoder").return_value
            decoder.frames = decoder.errors = 0
            registry = mock("CameraRegistry").return_value
            registry.get.return_value = {"ssid": "camera", "password": "camera-pass"}
            link = mock("ble.BleLink").return_value
            link.address = "AA"
            link.disconnected.is_set.return_value = False
            link.connect = AsyncMock()
            link.close = AsyncMock()
            link.join_network = AsyncMock(side_effect=join_error, return_value=True)
            link.use_own_wifi = AsyncMock(return_value=True)
            current = mock("wifi.current_network", return_value="home")
            join = mock("wifi.join")
            restore = mock("wifi.restore")
            poke = mock("datalink.poke")
            factory = mock("datalink.Datalink")
            session = factory.return_value
            session.last_video = 0
            # End after one session, without a real socket or video decoder.
            decoder_factory = osmocam.VideoDecoder
            session.run.side_effect = lambda: decoder_factory.call_args.args[1].set()
            password = mock("getpass.getpass", return_value="router-pass")
            if join_error:
                with self.assertRaises(RuntimeError):
                    await osmocam.run(args)
                factory.assert_not_called()
            else:
                await asyncio.wait_for(osmocam.run(args), timeout=5)
                host = args.camera_ip if mode == "lan" else osmocam.datalink.CAMERA_HOST
                poke.assert_called_once_with(host)
                self.assertEqual(factory.call_args.kwargs["host"], host)
            if mode == "lan":
                current.assert_not_called()
                join.assert_not_called()
                restore.assert_not_called()
            else:
                current.assert_called_once_with(None)
                join.assert_called_once_with("camera", "camera-pass", 1, None)
                restore.assert_called_once_with("home", None)
            if ssid:
                password.assert_called_once()
                link.join_network.assert_awaited_once_with(ssid, "router-pass")
                link.use_own_wifi.assert_awaited_once()
            else:
                password.assert_not_called()
                link.join_network.assert_not_awaited()
                link.use_own_wifi.assert_not_awaited()
            link.close.assert_awaited_once()
            outputs.close.assert_called_once()

    async def test_lan_without_wifi_adapter(self):
        await self.exercise()

    async def test_lan_provisioning_and_restore(self):
        await self.exercise(ssid="router")

    async def test_provisioning_failure_restores_camera(self):
        await self.exercise(ssid="router", join_error=RuntimeError("refused"))

    async def test_direct_mode_regression(self):
        await self.exercise(mode="direct")


if __name__ == "__main__":
    unittest.main()
