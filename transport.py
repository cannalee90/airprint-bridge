"""IPv4 수신, Bonjour 탐색, 재시도 없는 IPP 전송."""

import asyncio
import ipaddress
import os
import socket
from http import HTTPStatus
from urllib.parse import urlsplit

import ipp
import status as web
from capabilities import detect, values

PATH = "/ipp/print"
IP_BOUND_IF = 25  # macOS netinet/in.h
MAX_BODY = 64 << 20


async def headers(reader):
    lines = (await reader.readuntil(b"\r\n\r\n")).decode("latin1").split("\r\n")
    fields = {}
    for line in lines[1:-2]:
        key, value = line.split(":", 1)
        key = key.lower()
        if key in fields and key in (
            "content-length",
            "transfer-encoding",
            "content-type",
        ):
            raise ValueError
        fields[key] = value.strip().lower()
    return lines[0], fields


async def body(reader, fields, limit):
    if "transfer-encoding" not in fields:
        size = int(fields.get("content-length", "-1"))
        if not 0 <= size <= limit:
            raise ValueError
        return await reader.readexactly(size)
    if "content-length" in fields or fields["transfer-encoding"] != "chunked":
        raise ValueError
    data = bytearray()
    while True:
        line = await reader.readuntil(b"\r\n")
        size = int(line.split(b";")[0], 16)
        if not 0 <= size <= limit - len(data):
            raise ValueError
        data.extend(await reader.readexactly(size))
        if await reader.readexactly(2) != b"\r\n":
            raise ValueError
        if not size:
            return data


def reply(writer, status, data=b""):
    writer.write(
        f"HTTP/1.1 {status} {HTTPStatus(status).phrase}\r\nContent-Type: application/ipp\r\nContent-Length: {len(data)}\r\nConnection: close\r\n\r\n".encode()
        + data
    )


class Listener:
    def __init__(self, networks, dispatch, queue=None):
        self.queue = queue
        self.networks = [ipaddress.IPv4Network(n) for n in networks]
        self.dispatch = dispatch
        self.active = 0

    async def receive(self, reader, writer):
        line, fields = await headers(reader)
        method, path, _version = line.split()
        if method in ("GET", "HEAD") and self.queue is not None and path != PATH:
            if path not in ("/", "/healthz"):
                return reply(writer, 404)
            host = fields.get("host", "").split(":")[0].rstrip(".")
            if host not in (
                "localhost",
                "127.0.0.1",
                self.queue.address,
                "airprint-" + self.queue.config["uuid"] + ".local",
            ):
                return reply(writer, 403)
            mime, data = web.page(self.queue, path)
            writer.write(
                (
                    f"HTTP/1.1 200 OK\r\nContent-Type: {mime}\r\nContent-Length: {len(data)}\r\n"
                    "Cache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\n"
                    "Content-Security-Policy: default-src 'none'; style-src 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'\r\n"
                    "Connection: close\r\n\r\n"
                ).encode()
            )
            if method == "GET":
                writer.write(data)
            await writer.drain()
            return
        if method != "POST":
            return reply(writer, 405)
        if path != PATH:
            return reply(writer, 404)
        if fields.get("content-type", "").split(";")[0].strip() != "application/ipp":
            return reply(writer, 415)
        if int(fields.get("content-length", "0")) > MAX_BODY:
            return reply(writer, 413)
        if fields.get("expect") == "100-continue":
            writer.write(b"HTTP/1.1 100 Continue\r\n\r\n")
        response = self.dispatch(await body(reader, fields, MAX_BODY))
        reply(writer, 200, response)
        await writer.drain()

    async def handle(self, reader, writer):
        self.active += 1
        try:
            addr = ipaddress.IPv4Address(writer.get_extra_info("peername")[0])
            if not addr.is_loopback and not any(
                addr in network for network in self.networks
            ):
                reply(writer, 403)
            elif self.active > 4:
                reply(writer, 503)
            else:
                await asyncio.wait_for(self.receive(reader, writer), 45)
        except (ValueError, asyncio.LimitOverrunError):
            reply(writer, 400)
        except (OSError, asyncio.TimeoutError, asyncio.IncompleteReadError):
            pass
        finally:
            self.active -= 1
            writer.close()

    async def bind(self, ip, port, interface):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        try:
            sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            sock.setsockopt(
                socket.IPPROTO_IP, IP_BOUND_IF, socket.if_nametoindex(interface)
            )
            sock.bind((ip, port))
            return await asyncio.start_server(self.handle, sock=sock)
        except BaseException:
            sock.close()
            raise


async def run(*args, timeout=5, **kwargs):
    proc = await asyncio.create_subprocess_exec(*args, **kwargs)
    try:
        data, _ = await asyncio.wait_for(proc.communicate(), timeout)
        if proc.returncode:
            raise OSError("하위 프로세스 실패")
        return data
    finally:
        if proc.returncode is None:
            proc.kill()
            await proc.wait()


async def discover(config):
    data = await run(
        "/usr/bin/ippfind",
        "-4",
        "-T",
        "2",
        "_ipp._tcp",
        "--txt-uuid",
        "^" + config["printer_uuid"] + "$",
        "--print",
        stdout=asyncio.subprocess.PIPE,
    )
    for line in data.decode().splitlines()[:4]:
        url = urlsplit(line)
        if (
            url.scheme == "ipp"
            and url.path == config.get("printer_path", PATH)
            and url.port == config["printer_port"]
            and url.hostname
            and url.hostname.endswith(".local")
        ):
            records = await asyncio.get_running_loop().getaddrinfo(
                url.hostname, url.port, family=socket.AF_INET
            )
            for record in records:
                ip = record[4][0]
                if ipaddress.IPv4Address(ip) in ipaddress.IPv4Network(
                    config["network"]
                ):
                    return ip
    return None


class Printer:
    def __init__(self, config, address):
        self.address = address
        self.interface = config["interface"]
        self.port = config["printer_port"]
        self.path = config.get("printer_path", PATH)
        self.uri = f"ipp://{address}:{self.port}{self.path}"

    async def exchange(self, operation, attrs, groups, document):
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setblocking(False)
        try:
            sock.setsockopt(
                socket.IPPROTO_IP, IP_BOUND_IF, socket.if_nametoindex(self.interface)
            )
            await asyncio.get_running_loop().sock_connect(
                sock, (self.address, self.port)
            )
            reader, writer = await asyncio.open_connection(sock=sock)
        except BaseException:
            sock.close()
            raise
        try:
            packet = ipp.message(
                operation, 1, {"printer-uri": (ipp.URI, self.uri), **attrs}, groups
            )
            length = len(packet) + (
                os.fstat(document.fileno()).st_size if document else 0
            )
            writer.write(
                f"POST {self.path} HTTP/1.1\r\nHost: {self.address}:{self.port}\r\nContent-Type: application/ipp\r\nContent-Length: {length}\r\nConnection: close\r\n\r\n".encode()
                + packet
            )
            if document:
                while chunk := document.read(65536):
                    writer.write(chunk)
                    await writer.drain()
            line, fields = await headers(reader)
            if line.split()[1:2] == ["100"]:
                line, fields = await headers(reader)
            if line.split()[1:2] != ["200"]:
                raise OSError("HTTP 오류")
            _, status, request, result, _ = ipp.parse(
                await body(reader, fields, 1 << 20)
            )
            if status >= 0x100 or request != 1:
                raise OSError("IPP 오류")
            return result
        finally:
            writer.close()

    async def request(self, op, attrs=None, groups=b"", document=None):
        return await asyncio.wait_for(
            self.exchange(op, attrs or {}, groups, document), 120 if document else 8
        )

    async def inspect(self):
        attrs = await self.request(
            ipp.GET_PRINTER,
            {
                "requested-attributes": (
                    ipp.KEY,
                    [
                        "printer-make-and-model",
                        "printer-uuid",
                        "ipp-versions-supported",
                        "document-format-supported",
                        "pwg-raster-document-resolution-supported",
                        "printer-resolution-supported",
                        "printer-resolution-default",
                        "pwg-raster-document-type-supported",
                        "color-supported",
                        "media-default",
                        "media-supported",
                        "media-col-default",
                        "sides-supported",
                        "pwg-raster-document-sheet-back",
                        "media-left-margin-supported",
                        "media-right-margin-supported",
                        "media-top-margin-supported",
                        "media-bottom-margin-supported",
                    ],
                )
            },
        )
        if ipp.PWG not in values(
            attrs, "document-format-supported"
        ) or "2.0" not in values(attrs, "ipp-versions-supported", "2.0"):
            raise ValueError("IPP 2.0과 PWG Raster 지원을 확인할 수 없습니다")
        self.caps = detect(attrs)
        return attrs

    async def submit(self, document, copies, mode, media, dpi, sides):
        options = {
            "copies": (ipp.INT, copies),
            "media": (ipp.KEY, media),
            "sides": (ipp.KEY, sides),
            "printer-resolution": (ipp.RES, dpi),
        }
        if mode != "auto":
            options["print-color-mode"] = (ipp.KEY, mode)
        result = await self.request(
            ipp.PRINT,
            {"document-format": (ipp.MIME, ipp.PWG)},
            ipp.group(ipp.JOB, options),
            document,
        )
        job_id = result.get("job-id")
        if type(job_id) is not int or job_id < 1:
            raise OSError("프린터 작업 번호 누락")
        return job_id


async def locate(config):
    try:
        address = await asyncio.wait_for(discover(config), 6)
    except (OSError, ValueError, asyncio.TimeoutError):
        address = None
    for ip in dict.fromkeys([address, config["printer_ip"]]):
        if not ip:
            continue
        printer = Printer(config, ip)
        try:
            attrs = await printer.inspect()
        except (
            ValueError,
            OSError,
            asyncio.TimeoutError,
            asyncio.IncompleteReadError,
            asyncio.LimitOverrunError,
        ):
            continue
        if (
            attrs.get("printer-make-and-model") == config["model"]
            and isinstance(attrs.get("printer-uuid"), str)
            and attrs["printer-uuid"].lower() == "urn:uuid:" + config["printer_uuid"]
        ):
            return printer
    raise OSError("대상 프린터를 확인할 수 없음")
