"""실제 사용자 설정과 launchd에 접근하지 않는 설치 검사."""

import contextlib
import io
import ipaddress
import json
import os
import plistlib
import random
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import patch

import setup
from capabilities import detect


class Setup(unittest.TestCase):
    def test_preview_install(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            rng = random.Random(int(os.environ.get("SEED", random.getrandbits(32))))
            network = ipaddress.IPv4Network("192.0.2.0/24")
            ip = str(network[rng.randint(2, 254)])
            printer = {
                "printer_ip": ip,
                "model": "Test",
                "printer_uuid": str(uuid.uuid4()),
                "network": str(network),
                "allowed_cidrs": [str(network)],
                "printer_port": 631,
                "interface": "lo0",
            }
            uri = "ipp://printer.local:631/ipp/print"
            output = io.StringIO()
            with (
                patch("setup.Path.home", return_value=root),
                patch(
                    "setup.interface_info", return_value=("lo0", "192.0.2.1", network)
                ),
                patch("setup.browse", return_value=[uri]),
                patch("setup.identify", return_value=(printer, detect({}))),
                patch("setup.subprocess.run"),
                patch("setup.subprocess.check_output", return_value="/usr/bin/python3"),
                contextlib.redirect_stdout(output),
            ):
                args = ["--non-interactive", "--printer", "1"]
                for preview in ("--discover-only", "--dry-run"):
                    setup.main([preview, *args])
                    self.assertIn(ip, output.getvalue())
                    self.assertIn("AirPrint", output.getvalue())
                    self.assertEqual(list(root.iterdir()), [])
                setup.main(args)
                config = root / ".config/airprint-bridge/config.json"
                plist = root / "Library/LaunchAgents" / (setup.LABEL + ".plist")
                self.assertEqual(config.stat().st_mode & 0o777, 0o600)
                data = json.loads(config.read_bytes())
                self.assertEqual(data["printer_ip"], ip)
                self.assertNotEqual(data["uuid"], data["printer_uuid"])
                service = plistlib.loads(plist.read_bytes())
                self.assertEqual(service["ProgramArguments"][-1], str(config))
                self.assertTrue(service["KeepAlive"] and service["RunAtLoad"])
                with self.assertRaises(ValueError):
                    setup.install({}, config, plist)
                self.assertEqual(data, json.loads(config.read_bytes()))


class Discovery(unittest.IsolatedAsyncioTestCase):
    async def test_address_boundary(self):
        network = ipaddress.IPv4Network("192.0.2.0/25")
        uri = "ipp://printer.local:631/ipp/print"
        own = str(uuid.uuid4())
        attrs = {"printer-uuid": "urn:uuid:" + own, "printer-make-and-model": "Test"}

        async def inspect(printer):
            printer.caps = detect({})
            return attrs

        rng = random.Random(int(os.environ.get("SEED", random.getrandbits(32))))
        for address, allowed in [
            (rng.randint(2, 126), True),
            (1, False),
            (rng.randint(128, 254), False),
        ]:
            ip = f"192.0.2.{address}"
            with (
                patch(
                    "asyncio.BaseEventLoop.getaddrinfo",
                    return_value=[(0, 0, 0, "", (ip, 631))],
                ),
                patch("transport.Printer.inspect", inspect),
            ):
                args = (uri, "lo0", "192.0.2.1", network)
                self.assertEqual(bool(await setup.identify(*args, None)), allowed)
                self.assertIsNone(await setup.identify(*args, own))
