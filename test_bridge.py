"""실제 프린터를 찾지 않고 loopback에서 IPP 양쪽을 구동한다."""

import asyncio
import json
import os
import random
import struct
import subprocess
import tempfile
import unittest
import uuid
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import bridge
import ipp
import jobs
import transport
from capabilities import A4, LETTER


def sample(kind, pages=1, channels=3):
    args = ["build/fixture", kind, str(pages)]
    if kind in ("urf", "pwg-raster"):
        args.append(str(channels))
    return subprocess.check_output(args)


class Bridge(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.seed = int(os.environ.get("SEED", random.getrandbits(32)))
        self.rng = random.Random(self.seed)
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.directory = Path(self.tmp.name)
        self.config = {
            "name": "Test",
            "model": "Mock",
            "uuid": str(uuid.uuid4()),
            "printer_uuid": str(uuid.uuid4()),
            "network": "127.0.0.0/8",
            "interface": "lo0",
            "printer_ip": "127.0.0.1",
            "port": 0,
        }
        self.attributes: dict = {
            "document-format-supported": (
                ipp.MIME,
                ["application/octet-stream", ipp.PWG],
            ),
            "pwg-raster-document-resolution-supported": (ipp.RES, 600),
            "pwg-raster-document-type-supported": (ipp.KEY, ["srgb_8", "sgray_8"]),
            "media-default": (ipp.KEY, A4),
            "media-col-default": (
                ipp.COLLECTION,
                {
                    f"media-{edge}-margin": (ipp.INT, n)
                    for edge, n in zip(
                        ("left", "right", "top", "bottom"), (340, 340, 500, 500)
                    )
                },
            ),
        }
        self.received = []
        self.polls = []
        self.drop = False
        self.identity = self.config["printer_uuid"]
        self.config["printer_port"] = await self.listen(self.upstream)
        self.port = await self.listen(lambda packet: self.queue.dispatch(packet))
        self.config["port"] = self.port
        self.queue = jobs.Queue(self.config, self.directory)
        for mock in (
            patch("transport.discover", return_value=None),
            patch("tempfile.tempdir", self.tmp.name),
        ):
            mock.start()
            self.addCleanup(mock.stop)
        await self.queue.refresh()

    async def listen(self, dispatch):
        server = await transport.Listener([self.config["network"]], dispatch).bind(
            "127.0.0.1", 0, "lo0"
        )
        self.addAsyncCleanup(server.wait_closed)
        self.addCleanup(server.close)
        return server.sockets[0].getsockname()[1]

    def upstream(self, packet):
        _, op, rid, attrs, data = ipp.parse(packet)
        if op == ipp.GET_PRINTER:
            result = ipp.group(
                ipp.PRINTER,
                {
                    **self.attributes,
                    "printer-make-and-model": (ipp.TEXT, "Mock"),
                    "printer-uuid": (ipp.URI, f"urn:uuid:{self.identity}"),
                },
            )
        elif op == ipp.PRINT:
            self.received.append((attrs, data))
            if self.drop:
                return b""
            result = ipp.group(ipp.JOB, {"job-id": (ipp.INT, 1234)})
        else:
            self.polls.append((op, attrs["job-id"]))
            result = ipp.group(ipp.JOB, {"job-state": (ipp.ENUM, 9)})
        return ipp.message(0, rid, groups=result)

    async def request(self, op, data=b"", expected=0, **params):
        tags = {
            "copies": ipp.INT,
            "media": ipp.KEY,
            "printer_resolution": ipp.RES,
            "sides": ipp.KEY,
            "job_name": ipp.NAME,
            "job_id": ipp.INT,
            "last_document": ipp.BOOL,
            "document_format": ipp.MIME,
            "print_color_mode": ipp.KEY,
            "which_jobs": ipp.KEY,
        }
        attrs = {
            key.replace("_", "-"): (tags[key], value) for key, value in params.items()
        }
        rid = self.rng.randrange(1, 2**31)
        packet = ipp.message(op, rid, attrs) + data
        reader, writer = await asyncio.open_connection("127.0.0.1", self.port)
        writer.write(
            b"POST /ipp/print HTTP/1.1\r\nContent-Type: application/ipp\r\nTransfer-Encoding: chunked\r\n\r\n"
        )
        split = self.rng.randrange(1, len(packet))
        for chunk in (packet[:split], packet[split:]):
            writer.write(b"%x\r\n" % len(chunk) + chunk + b"\r\n")
        writer.write(b"0\r\n\r\n")
        line, fields = await transport.headers(reader)
        response = await transport.body(reader, fields, 1 << 20)
        writer.close()
        await writer.wait_closed()
        version, status, echoed, result, _ = ipp.parse(response)
        self.assertEqual(
            (line, version, status, echoed),
            ("HTTP/1.1 200 OK", 512, expected, rid),
            self.seed,
        )
        return result

    async def terminal(self, number, expected):
        for _ in range(200):
            result = await self.request(ipp.GET_JOB, job_id=number)
            if result["job-state"] >= 7:
                break
            await asyncio.sleep(0.02)
        self.assertEqual(result["job-state"], expected, self.seed)
        self.assertEqual([p.name for p in self.directory.iterdir()], ["last-id"])

    async def test_conversion(self):
        cases = [
            ("pdf", 1, 3),
            ("pdf", 2, 1),
            ("urf", 1, 1),
            ("urf", 2, 3),
            ("jpeg", 1, 1),
            ("jpeg", 1, 3),
            ("png", 1, 1),
            ("png", 1, 3),
            ("pwg-raster", 1, 1),
            ("pwg-raster", 1, 3),
        ]
        self.rng.shuffle(cases)
        for kind, pages, channels in cases:
            with self.subTest(
                seed=self.seed, kind=kind, pages=pages, channels=channels
            ):
                data = sample(kind, pages, channels)
                fmt = "application/pdf" if kind == "pdf" else "image/" + kind
                copies = self.rng.randint(2, 99)
                options = {
                    "copies": copies,
                    "print_color_mode": "monochrome"
                    if channels == 1 and kind in ("pdf", "jpeg", "png")
                    else "color"
                    if channels == 3
                    else "auto",
                }
                if pages == 1:
                    result = await self.request(
                        ipp.PRINT, data, document_format=fmt, **options
                    )
                    number = result["job-id"]
                else:
                    number = (await self.request(ipp.CREATE, **options))["job-id"]
                    await self.request(
                        ipp.SEND,
                        data,
                        job_id=number,
                        document_format=fmt,
                        last_document=False,
                    )
                    await self.request(
                        ipp.SEND,
                        data,
                        expected=0x509,
                        job_id=number,
                        document_format=fmt,
                        last_document=True,
                    )
                    await self.request(ipp.SEND, job_id=number, last_document=True)
                await self.terminal(number, 9)
                self.assertEqual(self.polls.pop(), (ipp.GET_JOB, 1234))
                attrs, raster = self.received.pop()
                self.assertEqual(
                    (attrs["copies"], attrs["document-format"], raster[:4]),
                    (copies, "image/pwg-raster", b"RaS2"),
                )
                output = await asyncio.to_thread(
                    subprocess.run,
                    ["build/fixture"],
                    input=raster,
                    capture_output=True,
                    check=False,
                )
                self.assertEqual(output.returncode, 0)
                self.assertEqual(len(output.stdout.splitlines()), pages)
                for line in output.stdout.splitlines():
                    dx, dy, space, count, left, right, top, bottom = map(
                        int, line.split()
                    )
                    self.assertEqual(
                        (dx, dy, space, count),
                        (600, 600, 18 if channels == 1 else 19, 1),
                    )
                    # A4를 채운 문서는 상하 여백 사이에 들어가고 가로세로 비율을 유지한다.
                    self.assertEqual((top, bottom), (119, 6895), line)
                    self.assertGreaterEqual(left, 81)
                    self.assertLessEqual(right, 4878)
                    self.assertAlmostEqual(left, 4959 - right, delta=1)
                    self.assertAlmostEqual(right - left + 1, 6777 * 210 / 297, delta=5)
                self.assertEqual(self.received, [])

    async def test_delivery(self):
        data = sample("png")
        for fault in ("none", "uuid", "loss"):
            with self.subTest(seed=self.seed, fault=fault):
                self.drop = fault == "loss"
                self.identity = (
                    str(uuid.uuid4())
                    if fault == "uuid"
                    else self.config["printer_uuid"]
                )
                result = await self.request(
                    ipp.PRINT,
                    data,
                    document_format="image/png",
                    copies=self.rng.randint(1, 99),
                )
                await self.terminal(result["job-id"], 9 if fault == "none" else 8)
                self.assertEqual(len(self.received), 0 if fault == "uuid" else 1)
                self.received.clear()

    async def test_lifecycle(self):
        numbers = set()
        for _ in range(6):
            number = (await self.request(ipp.CREATE, copies=self.rng.randint(1, 99)))[
                "job-id"
            ]
            self.assertNotIn(number, numbers)
            numbers.add(number)
            await self.request(
                ipp.SEND,
                sample("png"),
                job_id=number,
                document_format="image/png",
                last_document=False,
            )
            self.assertEqual((await self.request(ipp.GET_JOBS))["job-id"], number)
            if len(numbers) % 2:
                await self.request(ipp.CANCEL, job_id=number)
                await self.terminal(number, 7)
            else:
                self.queue.start -= self.rng.randint(121, 300)
                self.assertEqual(
                    (await self.request(ipp.GET_JOB, job_id=number))["job-state"],
                    8,
                    self.seed,
                )
            await self.request(
                ipp.SEND, job_id=number, last_document=True, expected=0x509
            )
            self.assertNotIn("job-id", await self.request(ipp.GET_JOBS))
        restarted = jobs.Queue(self.config, self.directory)
        self.port = await self.listen(restarted.dispatch)
        self.assertNotIn((await self.request(ipp.CREATE))["job-id"], numbers)
        self.assertEqual(self.received, [])

    async def test_rejection(self):
        for fmt in ipp.MAGIC:
            await self.request(ipp.VALIDATE, document_format=fmt)
            await self.request(
                ipp.PRINT,
                b"invalid" + self.rng.randbytes(32),
                expected=0x40A,
                document_format=fmt,
            )
        for copies in [-1, 0, self.rng.randint(100, 10000)]:
            await self.request(ipp.CREATE, copies=copies, expected=0x40B)
        self.assertNotIn("job-id", await self.request(ipp.GET_JOBS, which_jobs="all"))
        self.assertEqual(self.received, [])

    async def test_access(self):
        listener = transport.Listener(["192.0.2.0/25"], self.queue.dispatch, self.queue)
        for n in [self.rng.randint(1, 126), self.rng.randint(128, 254)]:
            for method, path, mime, status in [
                ("POST", "/ipp/print", "application/ipp", 200),
                ("GET", "/ipp/print", "application/ipp", 405),
                ("GET", "/", "", 200),
                ("HEAD", "/healthz", "", 200),
                ("GET", "/healthz", "", 200),
                ("POST", "/healthz", "", 404),
                ("POST", "/", "", 404),
                ("POST", "/wrong", "application/ipp", 404),
                ("POST", "/ipp/print", "text/plain", 415),
            ]:
                reader = asyncio.StreamReader()
                packet = ipp.message(ipp.GET_PRINTER, 1)
                reader.feed_data(
                    f"{method} {path} HTTP/1.1\r\nHost: localhost\r\nContent-Type: {mime}\r\nContent-Length: {len(packet)}\r\n\r\n".encode()
                    + packet
                )
                writer = Mock()
                writer.drain = AsyncMock()
                writer.get_extra_info.return_value = (f"192.0.2.{n}", 0)
                await listener.handle(reader, writer)
                self.assertEqual(
                    int(writer.write.call_args_list[0].args[0].split()[1]),
                    status if n < 128 else 403,
                    self.seed,
                )

    async def test_ipptool(self):
        uri = f"ipp://127.0.0.1:{self.port}/ipp/print"
        for test in ("get-printer-attributes.test", "validate-job.test"):
            proc = await asyncio.create_subprocess_exec(
                "/usr/bin/ipptool",
                "-V",
                "2.0",
                "-t",
                "-f",
                "/usr/share/cups/ipptool/onepage-a4.pdf",
                uri,
                test,
                stdout=asyncio.subprocess.PIPE,
            )
            output, _ = await proc.communicate()
            self.assertEqual(proc.returncode, 0, output)
        self.assertEqual(self.received, [])

    async def test_limits(self):
        for pages in [1, self.rng.randint(31, 40)]:
            result = await self.request(
                ipp.PRINT, sample("pdf", pages), document_format="application/pdf"
            )
            await self.terminal(result["job-id"], 9 if pages == 1 else 8)
            self.assertEqual(len(self.received), 1, self.seed)

    async def test_queued_cancel(self):
        data = sample("png")
        first, second = await asyncio.gather(
            *(
                self.request(ipp.PRINT, data, document_format="image/png", copies=n)
                for n in (1, 2)
            )
        )
        first, second = sorted((first, second), key=lambda job: job["job-id"])
        await self.request(ipp.CANCEL, job_id=second["job-id"])
        await self.terminal(first["job-id"], 9)
        await self.terminal(second["job-id"], 7)
        self.assertEqual(
            [a["copies"] for a, _ in self.received], [first["copies"]], self.seed
        )

    async def test_continue_before_chunked_response(self):
        # 프린터가 Expect 헤더 없이도 100 응답을 먼저 보내는 경우를 재현한다.
        async def respond(reader, writer):
            _, fields = await transport.headers(reader)
            await transport.body(reader, fields, 65536)
            data = ipp.message(
                0,
                1,
                groups=ipp.group(
                    ipp.PRINTER, {"printer-make-and-model": (ipp.TEXT, "Mock")}
                ),
            )
            writer.write(
                b"HTTP/1.1 100 Continue\r\n\r\nHTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\nContent-Type: application/ipp\r\n\r\n"
                + b"%x\r\n" % len(data)
                + data
                + b"\r\n0\r\n\r\n"
            )
            await writer.drain()
            writer.close()

        async with await asyncio.start_server(respond, "127.0.0.1", 0) as server:
            self.config["printer_port"] = server.sockets[0].getsockname()[1]
            printer = transport.Printer(self.config, "127.0.0.1")
            attrs = await printer.request(ipp.GET_PRINTER)
            self.assertEqual(attrs["printer-make-and-model"], "Mock")

    async def test_web(self):
        self.config["name"] = "<script>unsafe</script>"
        self.queue.advertising = True
        name = str(uuid.uuid4())
        job = await self.request(ipp.CREATE, job_name=name)
        listener = transport.Listener(
            [self.config["network"]], self.queue.dispatch, self.queue
        )
        async with await listener.bind("127.0.0.1", 0, "lo0") as server:
            for path in ["/", "/healthz"]:
                for method, host, code in [
                    ("GET", "localhost", 200),
                    ("HEAD", "127.0.0.1", 200),
                    ("GET", "untrusted.invalid", 403),
                ]:
                    reader, writer = await asyncio.open_connection(
                        "127.0.0.1", server.sockets[0].getsockname()[1]
                    )
                    writer.write(
                        f"{method} {path} HTTP/1.1\r\nHost: {host}\r\n\r\n".encode()
                    )
                    line, fields = await transport.headers(reader)
                    data = await reader.read()
                    writer.close()
                    await writer.wait_closed()
                    self.assertEqual(int(line.split()[1]), code)
                    self.assertNotIn(name.encode(), data)
                    if code != 200 or method == "HEAD":
                        self.assertEqual(data, b"")
                    elif path == "/":
                        self.assertIn(f"#{job['job-id']}".encode(), data)
                        self.assertIn(b"&lt;script&gt;", data)
                        self.assertNotIn(b"<script>", data)
                        self.assertEqual(fields["cache-control"], "no-store")
                    else:
                        status = json.loads(data)
                        self.assertTrue(status["ok"])
                        self.assertTrue(status["printer"]["online"])
                        self.assertEqual(status["jobs"]["active"], 1)
        await self.request(ipp.CANCEL, job_id=job["job-id"])

    async def test_capabilities(self):
        for paper in [LETTER, A4]:
            self.attributes = {
                "document-format-supported": (ipp.MIME, ipp.PWG),
                "media-supported": (ipp.KEY, [A4, LETTER]),
                "media-default": (ipp.KEY, paper),
                "pwg-raster-document-type-supported": (ipp.KEY, "sgray_8"),
                "pwg-raster-document-resolution-supported": (ipp.RES, 300),
                "media-left-margin-supported": (
                    ipp.INT,
                    [0, self.rng.randint(350, 700)],
                ),
                "sides-supported": (ipp.KEY, ["one-sided", "two-sided-long-edge"]),
            }
            await self.queue.refresh()
            attrs = await self.request(ipp.GET_PRINTER)
            self.assertEqual(attrs["media-default"], paper)
            self.assertEqual(attrs["printer-resolution-supported"], [300])
            self.assertEqual(
                attrs["media-col-default"]["media-left-margin"],
                self.attributes["media-left-margin-supported"][1][1],
            )
            self.assertFalse(attrs["color-supported"])
            self.assertIn("two-sided-long-edge", attrs["sides-supported"])
            txt = bridge.records(self.config, self.queue.caps)
            self.assertIn("Color=F", txt)
            self.assertIn("Duplex=T", txt)
            self.assertIn("URF=" + ",".join(attrs["urf-supported"]), txt)
            self.assertIn("RS300", attrs["urf-supported"])
            self.assertNotIn("SRGB24", attrs["urf-supported"])
            await self.request(ipp.VALIDATE, print_color_mode="color", expected=0x40B)
            await self.request(ipp.VALIDATE, printer_resolution=600, expected=0x40B)
            job = await self.request(
                ipp.PRINT, sample("pdf"), sides="two-sided-long-edge"
            )
            await self.terminal(job["job-id"], 9)
            options, raster = self.received.pop()
            self.assertEqual(
                (options["media"], options["printer-resolution"], options["sides"]),
                (paper, 300, "two-sided-long-edge"),
            )
            self.assertEqual(struct.unpack_from(">II", raster, 280), (300, 300))
            self.assertEqual(
                struct.unpack_from(">II", raster, 376),
                (2550, 3300) if paper == LETTER else (2480, 3507),
            )
            self.assertEqual(struct.unpack_from(">I", raster, 404)[0], 18)
            self.assertEqual(struct.unpack_from(">I", raster, 276)[0], 1)

    async def test_missing_and_incompatible(self):
        self.attributes = {"document-format-supported": (ipp.MIME, ipp.PWG)}
        await self.queue.refresh()
        attrs = await self.request(ipp.GET_PRINTER)
        self.assertEqual(
            (
                attrs["media-default"],
                attrs["printer-resolution-default"],
                attrs["color-supported"],
                attrs["sides-supported"],
            ),
            (A4, 300, False, ["one-sided"]),
        )
        self.attributes["printer-resolution-supported"] = (ipp.RES, [300, 600])
        await self.queue.refresh()
        self.assertEqual(
            (await self.request(ipp.GET_PRINTER))["printer-resolution-default"], 600
        )
        for key, value in [
            ("document-format-supported", (ipp.MIME, "application/pdf")),
            ("pwg-raster-document-type-supported", (ipp.KEY, "black_1")),
            (
                "pwg-raster-document-resolution-supported",
                (ipp.RES, self.rng.randint(700, 1200)),
            ),
            ("media-supported", (ipp.KEY, "iso_a5_148x210mm")),
        ]:
            with patch.dict(self.attributes, {key: value}):
                with self.assertRaises(OSError):
                    await self.queue.refresh()
                self.assertFalse(self.queue.online)
