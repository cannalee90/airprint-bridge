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


def records(config, caps):
    txt = [
        "txtvers=1",
        "qtotal=1",
        "rp=" + transport.PATH[1:],
        "ty=" + config["name"],
        "product=(" + config["model"] + ")",
        "Color=" + ("T" if caps.color else "F"),
        "Duplex=" + ("T" if len(caps.sides) > 1 else "F"),
        "PaperMax=legal-A4",
        "UUID=" + config["uuid"],
        "pdl=" + ",".join(ipp.MAGIC),
        "URF=" + ",".join(caps.urf),
    ]
    return txt


async def advertise(config, ip, caps):
    return await asyncio.create_subprocess_exec(
        Path(__file__).parent / "build/announce",
        config["interface"],
        ip,
        "airprint-" + config["uuid"] + ".local.",
        config["name"],
        str(config["port"]),
        *records(config, caps),
        stdout=asyncio.subprocess.PIPE,
        stdin=asyncio.subprocess.PIPE,
    )


async def probe(queue):
    previous = None
    while True:
        if not queue.lock.locked():
            async with queue.lock:
                try:
                    await queue.refresh()
                    result = "프린터 모델과 UUID 확인"
                except (OSError, ValueError, asyncio.TimeoutError):
                    result = "프린터 확인 실패"
                if result != previous:
                    print(result, flush=True)
                    previous = result
        await asyncio.sleep(30)


async def withdraw(process):
    if process:
        process.stdin.close()
        await process.wait()


async def main(path):
    config = json.loads(path.read_text())
    for key in ("uuid", "printer_uuid"):
        config[key] = str(uuid.UUID(config[key]))
    network = ipaddress.IPv4Network(config["network"])
    if ipaddress.IPv4Address(config["printer_ip"]) not in network:
        raise ValueError("프린터 주소가 허용 대역 밖에 있습니다")
    queue = jobs.Queue(config, path.parent)
    listener = transport.Listener(
        config.get("allowed_cidrs", [config["network"]]), queue.dispatch, queue
    )
    stop = asyncio.Event()
    for sig in (signal.SIGTERM, signal.SIGINT):
        asyncio.get_running_loop().add_signal_handler(sig, stop.set)
    local = await listener.bind("127.0.0.1", config["port"], "lo0")
    lan = process = advertised = None
    check = asyncio.create_task(probe(queue))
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
            if queue.address != ip:
                if lan:
                    lan.close()
                    lan = None
                if ip:
                    lan = await listener.bind(ip, config["port"], config["interface"])
                queue.address = ip
            target = (ip, queue.caps) if ip and queue.online else None
            if advertised != target or (process and process.returncode is not None):
                queue.advertising = False
                await withdraw(process)
                process = None
                advertised = None
                if target:
                    process = await advertise(config, ip, queue.caps)
                    try:
                        ready = await asyncio.wait_for(process.stdout.readline(), 4)
                        if ready == b"OK\n":
                            queue.advertising = True
                            advertised = target
                    except asyncio.TimeoutError:
                        pass
            try:
                await asyncio.wait_for(stop.wait(), 5)
            except asyncio.TimeoutError:
                pass
    finally:
        check.cancel()
        local.close()
        if lan:
            lan.close()
        await withdraw(process)


if __name__ == "__main__":
    asyncio.run(main(Path(sys.argv[1])))
