"""macOS 사용자 세션에서 실행하는 AirPrint 브리지."""

import asyncio
import ipaddress
import json
import signal
import sys
import uuid
from pathlib import Path

import ipp
import jobs
import transport


async def advertise(config, ip):
    txt = [
        "txtvers=1",
        "qtotal=1",
        "rp=" + transport.PATH[1:],
        "ty=" + config["name"],
        "product=(" + config["model"] + ")",
        "Color=T",
        "Duplex=F",
        "PaperMax=legal-A4",
        "UUID=" + config["uuid"],
        "pdl=" + ",".join(ipp.MAGIC),
        "URF=" + ",".join(ipp.URF),
    ]
    return await asyncio.create_subprocess_exec(
        Path(__file__).parent / "build/announce",
        config["interface"],
        ip,
        "airprint-" + config["uuid"] + ".local.",
        config["name"],
        str(config["port"]),
        *txt,
        stdin=asyncio.subprocess.PIPE,
    )


async def probe(config):
    try:
        await transport.locate(config)
        print("프린터 모델과 UUID 확인", flush=True)
    except OSError:
        print("프린터 확인 실패", flush=True)


async def main(path):
    config = json.loads(path.read_text())
    for key in ("uuid", "printer_uuid"):
        config[key] = str(uuid.UUID(config[key]))
    network = ipaddress.IPv4Network(config["network"])
    if ipaddress.IPv4Address(config["printer_ip"]) not in network:
        raise ValueError("프린터 주소가 허용 대역 밖에 있습니다")
    queue = jobs.Queue(config, path.parent)
    listener = transport.Listener(network, queue.dispatch)
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    local = await listener.bind("127.0.0.1", config["port"], "lo0")
    lan = process = address = None
    check = asyncio.create_task(probe(config))
    try:
        while not stop.is_set():
            queue.expire()
            try:
                raw = await transport.run(
                    "/usr/sbin/ipconfig",
                    "getifaddr",
                    config["interface"],
                    stdout=asyncio.subprocess.PIPE,
                )
                ip = raw.decode().strip()
                if ipaddress.IPv4Address(ip) not in network:
                    ip = None
            except (OSError, ValueError, asyncio.TimeoutError):
                ip = None
            if address != ip or (process and process.returncode is not None):
                if process:
                    process.stdin.close()
                    await process.wait()
                    process = None
                if lan:
                    lan.close()
                    lan = None
                if ip:
                    lan = await listener.bind(ip, config["port"], config["interface"])
                    process = await advertise(config, ip)
                address = ip
            try:
                await asyncio.wait_for(stop.wait(), 5)
            except asyncio.TimeoutError:
                pass
    finally:
        check.cancel()
        local.close()
        if lan:
            lan.close()
        if process:
            process.stdin.close()
            await process.wait()


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
