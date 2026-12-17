"""한 번에 한 작업만 변환하고 전송한다."""

import asyncio
import os
import tempfile
import time
from dataclasses import dataclass
from pathlib import Path

import ipp
import transport

PENDING, HELD, PROCESSING, CANCELED, ABORTED, COMPLETED = 3, 4, 5, 7, 8, 9
REASONS = {
    PENDING: "none",
    HELD: "job-data-insufficient",
    PROCESSING: "job-printing",
    CANCELED: "job-canceled-by-user",
    ABORTED: "aborted-by-system",
    COMPLETED: "job-completed-successfully",
}


@dataclass
class Job:
    number: int
    copies: int
    mode: str
    created: int
    state: int = HELD
    fmt: str = ""
    data: bytes = b""
    submitted: bool = False
    cancel: bool = False

    def describe(self, uri, uptime):
        return ipp.group(
            ipp.JOB,
            {
                "job-id": (ipp.INT, self.number),
                "job-uri": (ipp.URI, f"{uri}/{self.number}"),
                "job-printer-uri": (ipp.URI, uri),
                "job-state": (ipp.ENUM, self.state),
                "job-state-reasons": (ipp.KEY, REASONS[self.state]),
                "job-name": (ipp.NAME, f"Job {self.number}"),
                "job-originating-user-name": (ipp.NAME, "anonymous"),
                "job-printer-up-time": (ipp.INT, uptime),
                "time-at-creation": (ipp.INT, self.created),
                "copies": (ipp.INT, self.copies),
            },
        )

    def finish(self, state):
        self.data = b""
        self.state = state


class Queue:
    def __init__(self, config, directory):
        self.config = config
        self.counter = directory / "last-id"
        self.jobs = {}
        self.start = time.monotonic()
        self.lock = asyncio.Lock()
        self.tasks = set()
        self.uri = (
            f"ipp://airprint-{config['uuid']}.local:{config['port']}{transport.PATH}"
        )

    def allocate(self):
        number = int(self.counter.read_text()) + 1 if self.counter.exists() else 1
        staging = self.counter.with_suffix(".new")
        with staging.open("w") as f:
            f.write(str(number))
            f.flush()
            os.fsync(f.fileno())
        staging.replace(self.counter)
        return number

    def expire(self):
        uptime = int(time.monotonic() - self.start)
        for job in list(self.jobs.values()):
            age = uptime - job.created
            if job.state == HELD and age >= 120:
                job.finish(ABORTED)
            if job.state >= CANCELED and (age > 3600 or len(self.jobs) >= 128):
                del self.jobs[job.number]
        return uptime

    def dispatch(self, packet):
        version, op, rid, attrs, data = ipp.parse(packet)
        try:
            if version not in (0x101, 0x200):
                raise ipp.Error(0x503)
            groups = self.handle(op, attrs, data)
            return ipp.message(0, rid, groups=groups, version=version)
        except ipp.Error as error:
            return ipp.message(error.args[0], rid, version=version)

    def handle(self, op, attrs, data):
        now = self.expire()
        active = sum(job.state < CANCELED for job in self.jobs.values())
        if op not in ipp.OPS:
            raise ipp.Error(0x501)
        if op == ipp.GET_PRINTER:
            return ipp.printer(self.config, self.uri, now, active, self.lock.locked())
        if op == ipp.GET_JOBS:
            which = attrs.get("which-jobs", "not-completed")
            jobs = [
                j
                for j in self.jobs.values()
                if which == "all" or (which == "completed") == (j.state >= CANCELED)
            ]
            limit = attrs.get("limit", 0)
            if type(limit) is not int or limit < 0:
                raise ipp.Error(ipp.BAD)
            return b"".join(j.describe(self.uri, now) for j in jobs[: limit or None])
        if op in (ipp.SEND, ipp.GET_JOB, ipp.CANCEL):
            number = attrs.get("job-id")
            uri = attrs.get("job-uri")
            if (
                number is None
                and isinstance(uri, str)
                and uri.startswith(self.uri + "/")
            ):
                number = int(uri.split("/")[-1])
            if type(number) is not int or number not in self.jobs:
                raise ipp.Error(ipp.MISSING)
            job = self.jobs[number]
            if op == ipp.GET_JOB:
                return job.describe(self.uri, now)
            if op == ipp.CANCEL:
                if job.state >= CANCELED:
                    raise ipp.Error(ipp.FORBIDDEN)
                job.cancel = True
                if not job.submitted:
                    job.finish(CANCELED)
                return b""
            if job.state != HELD or (data and job.data):
                raise ipp.Error(ipp.MULTIPLE)
            last = attrs.get("last-document")
            if type(last) is not bool or (not data and not (last and job.data)):
                raise ipp.Error(ipp.BAD)
        else:
            copies = attrs.get("copies", 1)
            mode = attrs.get("print-color-mode", "auto")
            if (
                type(copies) is not int
                or not 1 <= copies <= 99
                or mode not in ipp.MODES
                or attrs.get("sides", "one-sided") != "one-sided"
                or attrs.get("media", ipp.A4) != ipp.A4
            ):
                raise ipp.Error(ipp.UNSUPPORTED)
            last = op == ipp.PRINT
            if bool(data) != last:
                raise ipp.Error(ipp.BAD)

        if attrs.get("compression", "none") != "none":
            raise ipp.Error(0x40F)
        fmt = attrs.get("document-format", "application/pdf")
        if fmt not in ipp.MAGIC or (data and not data.startswith(ipp.MAGIC[fmt])):
            raise ipp.Error(ipp.FORMAT)
        if op == ipp.VALIDATE:
            return b""
        if sum(len(j.data) for j in self.jobs.values()) + len(data) > 128 << 20:
            raise ipp.Error(0x507)
        if op != ipp.SEND:
            if active >= 8:
                raise ipp.Error(0x507)
            job = Job(self.allocate(), copies, mode, now)
            self.jobs[job.number] = job
        if data:
            job.fmt, job.data = fmt, data
        if last:
            job.state = PENDING
            task = asyncio.create_task(self.process(job))
            self.tasks.add(task)
            task.add_done_callback(self.tasks.discard)
        return job.describe(self.uri, now)

    async def process(self, job):
        async with self.lock:
            if job.cancel:
                return
            job.state = PROCESSING
            try:
                with tempfile.TemporaryFile() as raster:
                    with tempfile.TemporaryFile() as src:
                        src.write(job.data)
                        job.data = b""
                        src.seek(0)
                        await transport.run(
                            Path(__file__).parent / "build/render",
                            job.fmt,
                            job.mode,
                            stdin=src,
                            stdout=raster,
                            timeout=100,
                        )
                    if job.cancel:
                        return
                    printer = await transport.locate(self.config)
                    if job.cancel:
                        return
                    raster.seek(0)
                    job.submitted = True
                    number = await printer.submit(raster, job.copies, job.mode)
                await asyncio.wait_for(self.monitor(job, printer, number), 1800)
            except (
                OSError,
                ValueError,
                asyncio.TimeoutError,
                asyncio.IncompleteReadError,
                asyncio.LimitOverrunError,
            ) as exc:
                print("작업 처리 실패", job.number, type(exc).__name__, flush=True)
                if job.state != CANCELED:
                    job.finish(ABORTED)

    async def monitor(self, job, printer, number):
        attrs = {"job-id": (ipp.INT, number)}
        while True:
            if job.cancel:
                await printer.request(ipp.CANCEL, attrs)
                job.cancel = False
            result = await printer.request(ipp.GET_JOB, attrs)
            state = result.get("job-state")
            if state in (CANCELED, ABORTED, COMPLETED):
                job.finish(state)
                return
            if state not in (3, 4, 5, 6):
                raise OSError("작업 상태 확인 실패")
            await asyncio.sleep(2)
