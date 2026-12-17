"""브리지에 필요한 IPP 속성과 메시지 형식."""

import struct

from capabilities import EDGES, SIZES

PRINT, VALIDATE, CREATE, SEND = 2, 4, 5, 6
CANCEL, GET_JOB, GET_JOBS, GET_PRINTER = 8, 9, 10, 11
OPS = [PRINT, VALIDATE, CREATE, SEND, CANCEL, GET_JOB, GET_JOBS, GET_PRINTER]
OP, JOB, END, PRINTER = 1, 2, 3, 4
INT, BOOL, ENUM = 0x21, 0x22, 0x23
RES, RANGE, COLLECTION, END_COLLECTION = 0x32, 0x33, 0x34, 0x37
TEXT, NAME, KEY, URI, CHARSET, LANG, MIME, MEMBER = (
    0x41,
    0x42,
    0x44,
    0x45,
    0x47,
    0x48,
    0x49,
    0x4A,
)
PWG = "image/pwg-raster"
MAGIC = {
    "application/pdf": b"%PDF-",
    "image/urf": b"UNIRAST\0",
    PWG: b"RaS2",
    "image/jpeg": b"\xff\xd8\xff",
    "image/png": b"\x89PNG\r\n\x1a\n",
}
BAD, FORBIDDEN, MISSING, FORMAT, UNSUPPORTED, MULTIPLE = (
    0x400,
    0x404,
    0x406,
    0x40A,
    0x40B,
    0x509,
)


class Error(Exception):
    pass


def sized(data):
    return struct.pack(">H", len(data)) + data


def attr(tag, name, value):
    tail = b""
    if tag in (INT, ENUM):
        raw = struct.pack(">i", value)
    elif tag == BOOL:
        raw = bytes([value])
    elif tag == RANGE:
        raw = struct.pack(">ii", *value)
    elif tag == RES:
        raw = struct.pack(">iiB", value, value, 3)
    elif tag == COLLECTION:
        raw = b""
        for member, (kind, item) in value.items():
            tail += attr(MEMBER, "", member) + attr(kind, "", item)
        tail += attr(END_COLLECTION, "", "")
    else:
        raw = value.encode()
    return bytes([tag]) + sized(name.encode()) + sized(raw) + tail


def group(kind, attrs):
    data = bytearray([kind])
    for name, (tag, values) in attrs.items():
        for value in values if isinstance(values, list) else [values]:
            data.extend(attr(tag, name, value))
            name = ""
    return bytes(data)


def message(code, request, attrs=None, groups=b"", version=0x200):
    op = {
        "attributes-charset": (CHARSET, "utf-8"),
        "attributes-natural-language": (LANG, "en"),
    }
    op.update(attrs or {})
    return (
        struct.pack(">HHi", version, code, request)
        + group(OP, op)
        + groups
        + bytes([END])
    )


def parse(data):
    if len(data) < 9 or data[8] != OP:
        raise ValueError
    version, code, req = struct.unpack_from(">HHi", data)
    offset = 8
    attrs = {}
    stack: list[dict] = [attrs]
    previous = member = ""

    def read():
        nonlocal offset
        if offset + 2 > len(data):
            raise ValueError
        size = struct.unpack_from(">H", data, offset)[0]
        start = offset + 2
        offset = start + size
        if offset > min(len(data), 65536):
            raise ValueError
        return bytes(data[start:offset])

    while offset < min(len(data), 65536):
        tag = data[offset]
        offset += 1
        if tag == END and len(stack) == 1:
            return version, code, req, attrs, data[offset:]
        if tag < 16:
            if len(stack) != 1 or not tag:
                raise ValueError
            previous = ""
            continue
        name, raw = read().decode("ascii"), read()
        if tag == END_COLLECTION:
            if len(stack) < 2:
                raise ValueError
            stack.pop()
            continue
        if tag == MEMBER:
            if len(stack) < 2:
                raise ValueError
            member = raw.decode("ascii")
            continue
        if len(stack) > 1:
            name, member = member, ""
        else:
            previous = name or previous
            name = previous
        if tag in (INT, ENUM):
            if len(raw) != 4:
                raise ValueError
            value = int.from_bytes(raw, "big", signed=True)
        elif tag == BOOL:
            if raw not in (b"\0", b"\1"):
                raise ValueError
            value = bool(raw[0])
        elif tag == RES:
            if len(raw) != 9:
                raise ValueError
            x, y, unit = struct.unpack(">iiB", raw)
            value = x if x == y and unit == 3 else 0
        elif tag in (TEXT, NAME, KEY, URI, CHARSET, LANG, MIME):
            value = raw.decode()
        elif tag == COLLECTION:
            if len(stack) > 8:
                raise ValueError
            value = {}
        else:
            continue
        if name.endswith("-supported") and name not in (
            "color-supported",
            "multiple-document-jobs-supported",
        ):
            stack[-1].setdefault(name, []).append(value)
        elif name:
            stack[-1][name] = value
        if isinstance(value, dict):
            stack.append(value)
    raise ValueError


def printer(config, uri, uptime, queued, busy, caps):
    name = config["name"]
    sizes = [
        {"x-dimension": (INT, SIZES[p][0]), "y-dimension": (INT, SIZES[p][1])}
        for p in caps.papers
    ]
    margins = {f"media-{edge}-margin": (INT, n) for edge, n in zip(EDGES, caps.margins)}
    media = [{"media-size": (COLLECTION, size), **margins} for size in sizes]
    attrs = {
        "printer-uri-supported": (URI, uri),
        "printer-uuid": (URI, "urn:uuid:" + config["uuid"]),
        "printer-name": (NAME, name),
        "printer-info": (TEXT, name),
        "printer-location": (TEXT, ""),
        "printer-make-and-model": (TEXT, name),
        "printer-more-info": (
            URI,
            uri.replace("ipp:", "http:").removesuffix("ipp/print"),
        ),
        "printer-state": (ENUM, 4 if busy else 3),
        "printer-state-reasons": (KEY, "none"),
        "printer-is-accepting-jobs": (BOOL, queued < 8),
        "queued-job-count": (INT, queued),
        "printer-up-time": (INT, uptime),
        "uri-authentication-supported": (KEY, "none"),
        "uri-security-supported": (KEY, "none"),
        "charset-configured": (CHARSET, "utf-8"),
        "charset-supported": (CHARSET, "utf-8"),
        "natural-language-configured": (LANG, "en"),
        "generated-natural-language-supported": (LANG, "en"),
        "ipp-versions-supported": (KEY, ["1.1", "2.0"]),
        "operations-supported": (ENUM, OPS),
        "compression-supported": (KEY, "none"),
        "document-format-default": (MIME, "application/pdf"),
        "document-format-supported": (MIME, list(MAGIC)),
        "urf-supported": (KEY, caps.urf),
        "pwg-raster-document-type-supported": (KEY, list(caps.types)),
        "pwg-raster-document-resolution-supported": (RES, list(caps.resolutions)),
        "copies-supported": (RANGE, (1, 99)),
        "copies-default": (INT, 1),
        "color-supported": (BOOL, caps.color),
        "print-color-mode-supported": (KEY, caps.modes),
        "print-color-mode-default": (KEY, "auto"),
        "media-col-supported": (KEY, list(media[0])),
        "media-size-supported": (COLLECTION, sizes),
        **{key + "-supported": value for key, value in margins.items()},
        "job-creation-attributes-supported": (
            KEY,
            [
                "copies",
                "media",
                "media-col",
                "print-color-mode",
                "sides",
                "printer-resolution",
                "job-name",
            ],
        ),
        "multiple-document-jobs-supported": (BOOL, False),
        "multiple-operation-time-out": (INT, 120),
        "multiple-operation-time-out-action": (KEY, "abort-job"),
    }
    attrs.update(
        {
            "media-default": (KEY, caps.papers[0]),
            "media-ready": (KEY, caps.papers[0]),
            "media-supported": (KEY, list(caps.papers)),
            "media-col-default": (COLLECTION, media[0]),
            "media-col-ready": (COLLECTION, media[0]),
            "media-col-database": (COLLECTION, media),
            "sides-default": (KEY, "one-sided"),
            "sides-supported": (KEY, list(caps.sides)),
            "printer-resolution-default": (RES, caps.resolutions[-1]),
            "printer-resolution-supported": (RES, list(caps.resolutions)),
            "pwg-raster-document-sheet-back": (KEY, caps.back),
        }
    )
    for key, value in {
        "print-quality": (ENUM, 4),
        "finishings": (ENUM, 3),
        "output-bin": (KEY, "face-up"),
        "orientation-requested": (ENUM, 3),
    }.items():
        attrs[key + "-default"] = attrs[key + "-supported"] = value
    return group(PRINTER, attrs)
