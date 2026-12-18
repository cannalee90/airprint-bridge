"""Bonjour에서 프린터를 찾아 현재 사용자의 LaunchAgent로 등록한다."""

import argparse
import asyncio
import ipaddress
import json
import os
import plistlib
import re
import socket
import subprocess
import tempfile
import uuid
from pathlib import Path
from urllib.parse import urlsplit

import transport
from capabilities import A4

ROOT = Path(__file__).resolve().parent
LABEL = "com.local.airprint-bridge"


def interface_info(interface):
    if not interface:
        route = subprocess.check_output(
            ["/sbin/route", "-n", "get", "default"], text=True, timeout=3
        )
        match = re.search(r"interface:\s+(en\d+)\b", route)
        if not match:
            raise ValueError(
                "기본 경로가 Wi-Fi 또는 Ethernet이 아닙니다. --interface로 지정하세요."
            )
        interface = match[1]
    if not re.fullmatch(r"en\d+", interface):
        raise ValueError("활성 Wi-Fi 또는 Ethernet 인터페이스를 지정하세요.")
    data = subprocess.check_output(["/sbin/ifconfig", interface], text=True, timeout=3)
    match = re.search(r"inet ([\d.]+) netmask (0x[0-9a-f]+)", data)
    if not match or "status: active" not in data:
        raise ValueError("활성 IPv4 주소가 없습니다.")
    address = match[1]
    network = ipaddress.IPv4Network(
        (address, str(ipaddress.IPv4Address(int(match[2], 16)))), strict=False
    )
    if not network.is_private or network.prefixlen < 16 or network.is_link_local:
        raise ValueError(
            "사설 LAN에서만 설정할 수 있습니다. 허용 범위는 /16 이하 크기입니다."
        )
    return interface, address, network


async def browse(service):
    try:
        result = await transport.run(
            "/usr/bin/ippfind",
            "-4",
            "-T",
            "3",
            service,
            "--print",
            stdout=asyncio.subprocess.PIPE,
        )
    except OSError:
        return []
    return result.decode(errors="replace").splitlines()[:32]


async def candidate(uri, interface, local, network):
    url = urlsplit(uri)
    if (
        url.scheme != "ipp"
        or not url.hostname
        or not url.hostname.endswith(".local")
        or url.username is not None
        or url.query
        or url.fragment
        or not url.port
        or re.fullmatch(r"airprint-[0-9a-f-]{36}\.local", url.hostname)
        or not re.fullmatch(r"/[A-Za-z0-9._~/%+-]*", url.path)
    ):
        return None
    records = await asyncio.wait_for(
        asyncio.get_running_loop().getaddrinfo(
            url.hostname, url.port, family=socket.AF_INET
        ),
        2,
    )
    for record in records:
        addr = ipaddress.IPv4Address(record[4][0])
        if (
            addr not in network
            or str(addr) == local
            or addr in (network.network_address, network.broadcast_address)
        ):
            continue
        return {
            "interface": interface,
            "network": str(network),
            "allowed_cidrs": [str(network)],
            "printer_ip": str(addr),
            "printer_port": url.port,
            "printer_path": url.path,
        }
    return None


async def identify(uri, interface, local, network, own_uuid):
    try:
        config = await candidate(uri, interface, local, network)
        if not config:
            return None
        printer = transport.Printer(config, config["printer_ip"])
        attrs = await asyncio.wait_for(printer.inspect(), 3)
        model = attrs.get("printer-make-and-model")
        identifier = attrs.get("printer-uuid")
        if (
            not isinstance(model, str)
            or not model.strip()
            or not model.isprintable()
            or len(model.encode()) > 200
            or not isinstance(identifier, str)
        ):
            return None
        device = uuid.UUID(identifier.lower().removeprefix("urn:uuid:"))
        if not device.int or str(device) == own_uuid:
            return None
        config.update(model=model, printer_uuid=str(device))
        return config, printer.caps
    except (
        OSError,
        ValueError,
        asyncio.TimeoutError,
        asyncio.IncompleteReadError,
        asyncio.LimitOverrunError,
    ):
        return None


async def discover(interface, local, network, own_uuid):
    uris, universal = await asyncio.gather(
        browse("_ipp._tcp"), browse("_ipp._tcp,_universal")
    )
    found = []
    uris = sorted(set(uris))
    results = await asyncio.gather(
        *(identify(uri, interface, local, network, own_uuid) for uri in uris)
    )
    for uri, result in zip(uris, results):
        if result:
            config, caps = result
            found.append(config)
            print(
                f"{len(found)}. {config['model']} ({config['printer_ip']}) · {caps.resolutions[-1]}dpi · "
                f"{'컬러' if caps.color else '흑백'} · {'A4' if caps.papers[0] == A4 else 'Letter'}"
            )
        if uri in universal and not re.match(
            r"ipp://airprint-[0-9a-f-]{36}\.local:", uri
        ):
            print(
                f"  이미 AirPrint 광고 중입니다. 기본 인쇄를 먼저 사용해 보세요. {uri!a}"
            )
    return found


def save_new(path, data):
    if path.parent.is_symlink():
        raise ValueError("심볼릭 링크 폴더에는 설치하지 않습니다.")
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=path.parent) as temp:
        temp.write(data)
        temp.flush()
        os.fsync(temp.fileno())
        os.link(temp.name, path)


def install(config, cfg, plist):
    if cfg.exists() or plist.exists() or cfg.is_symlink() or plist.is_symlink():
        raise ValueError("기존 설정이나 LaunchAgent가 있습니다. 덮어쓰지 않습니다.")
    with socket.socket() as sock:
        sock.bind(("", config["port"]))
    subprocess.run(["/usr/bin/make", "all"], cwd=ROOT, check=True)
    python = subprocess.check_output(
        ["/usr/bin/xcrun", "-f", "python3"], text=True
    ).strip()
    agent = {
        "Label": LABEL,
        "ProgramArguments": [python, "-E", "-s", str(ROOT / "bridge.py"), str(cfg)],
        "RunAtLoad": True,
        "KeepAlive": True,
        "StandardOutPath": str(cfg.parent / "service.log"),
        "StandardErrorPath": str(cfg.parent / "error.log"),
    }
    save_new(cfg, json.dumps(config, ensure_ascii=False, indent=2).encode())
    try:
        save_new(plist, plistlib.dumps(agent))
        try:
            subprocess.run(
                ["/bin/launchctl", "bootstrap", f"gui/{os.getuid()}", str(plist)],
                check=True,
            )
        except (OSError, subprocess.CalledProcessError):
            plist.unlink()
            raise
    except (OSError, ValueError, subprocess.CalledProcessError):
        cfg.unlink()
        raise


async def setup(args):
    home = Path.home()
    cfg = home / ".config/airprint-bridge/config.json"
    plist = home / "Library/LaunchAgents" / (LABEL + ".plist")
    own_uuid = (
        json.loads(cfg.read_text())["uuid"]
        if cfg.is_file() and not cfg.is_symlink()
        else None
    )
    interface, local, network = interface_info(args.interface)
    print(f"{interface} · {local} · {network}")
    found = await discover(interface, local, network, own_uuid)
    if not found:
        raise ValueError(
            "호환되는 IPP 2.0 PWG 프린터가 없습니다. 전원과 로컬 네트워크 권한을 확인하세요."
        )
    if args.discover_only:
        return
    number = args.printer
    if number is None and args.dry_run and len(found) == 1:
        number = 1
    if number is None and not args.non_interactive:
        number = int(input("프린터 번호를 입력하세요. "))
    if not number or not 1 <= number <= len(found):
        raise ValueError("목록에서 --printer 번호를 지정하세요.")
    config = found[number - 1]
    name = args.name or (
        config["model"].encode()[:52].decode(errors="ignore") + " AirPrint"
    )
    if (
        not name.strip()
        or not name.isprintable()
        or len(name.encode()) > 63
        or not 1024 <= args.port <= 65535
    ):
        raise ValueError("표시 이름은 63바이트 이내, 포트는 1024~65535로 지정하세요.")
    config.update(name=name, port=args.port, uuid=own_uuid or str(uuid.uuid4()))
    print(
        f"{name} · {config['printer_ip']} · {network} 전체에 암호화나 인증 없이 공유합니다."
    )
    if args.dry_run:
        print(f"미리보기만 실행했습니다. {cfg} · {plist}")
    else:
        if (
            not args.non_interactive
            and input("설치하고 실행할까요? [y/N] ").strip().lower() != "y"
        ):
            return
        install(config, cfg, plist)
        print(
            "등록했습니다. Python의 로컬 네트워크 접근을 허용하세요. 시스템 설정 → 개인정보 보호 및 보안 → 로컬 네트워크 (TN3179)"
        )
    print(f"상태 화면 http://{local}:{args.port}/")


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--interface", help="Wi-Fi 또는 Ethernet 장치 이름")
    parser.add_argument(
        "--port",
        type=int,
        default=json.loads((ROOT / "config.json.example").read_text())["port"],
    )
    parser.add_argument("--name", help="공유할 이름")
    parser.add_argument("--printer", type=int, help="목록의 프린터 번호")
    flags = parser.add_mutually_exclusive_group()
    flags.add_argument(
        "--discover-only", action="store_true", help="호환 프린터만 표시"
    )
    flags.add_argument("--dry-run", action="store_true", help="설치 계획만 표시")
    parser.add_argument(
        "--non-interactive", action="store_true", help="선택 번호를 명시하고 확인 생략"
    )
    try:
        asyncio.run(setup(parser.parse_args(argv)))
    except (
        ValueError,
        OSError,
        KeyError,
        EOFError,
        subprocess.SubprocessError,
        asyncio.TimeoutError,
    ) as exc:
        parser.exit(1, f"설정 실패 · {exc}\n")


if __name__ == "__main__":
    main()
