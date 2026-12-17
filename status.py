"""저장된 상태만 읽어 응답한다. 문서와 클라이언트 속성은 사용하지 않는다."""

import html
import json
import time
from datetime import datetime

import ipp
from capabilities import A4

STATES = {3: "대기", 4: "문서 수신 중", 5: "처리 중", 7: "취소", 8: "실패", 9: "완료"}


def health(queue):
    active = sum(job.state < 7 for job in queue.jobs.values())
    return {
        "ok": queue.advertising and queue.online,
        "uptime_seconds": int(time.monotonic() - queue.start),
        "advertising": queue.advertising,
        "printer": {
            "online": queue.online,
            "model": queue.config["model"],
            "address": queue.upstream,
        },
        "jobs": {"active": active, "retained": len(queue.jobs)},
    }


def page(queue, path):
    state = health(queue)
    if path == "/healthz":
        return "application/json", json.dumps(state).encode()
    caps = queue.caps
    config = queue.config
    escape = html.escape
    uptime = state["uptime_seconds"]
    rows = []
    for job in list(queue.jobs.values())[-10:][::-1]:
        elapsed = max(0, (job.ended or time.time()) - job.started)
        stamp = datetime.fromtimestamp(job.started).strftime("%m/%d %H:%M:%S")
        fmt = job.fmt.split("/")[-1].upper() if job.fmt in ipp.MAGIC else "—"
        rows.append(
            f"<tr><td>#{job.number}</td><td>{stamp}</td><td>{fmt}</td><td>{STATES[job.state]}</td><td>{elapsed:.1f}초</td></tr>"
        )
    if not rows:
        rows.append(
            '<tr><td colspan="5" class="empty">아직 받은 작업이 없습니다.</td></tr>'
        )
    papers = " · ".join("A4" if p == A4 else "Letter" for p in caps.papers)
    colors = " · ".join("컬러" if t == "srgb_8" else "흑백" for t in caps.types)
    margins = " / ".join(f"{x / 100:g}" for x in caps.margins)
    summary = f"{papers} · {colors} · {'양면 가능' if len(caps.sides) > 1 else '단면'}"
    connection = "온라인" if queue.online else "오프라인"
    note = (
        ""
        if queue.online
        else "<p class=notice>프린터 전원과 네트워크, Mac의 Python 로컬 네트워크 권한을 확인하세요. 표시된 설정은 마지막 감지값 또는 기본값입니다.</p>"
    )
    address = queue.address or "127.0.0.1"
    formats = " · ".join(x.split("/")[-1].upper() for x in ipp.MAGIC)
    return (
        "text/html; charset=utf-8",
        f"""<!doctype html>
<html lang="ko"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>{escape(config["name"])} · 인쇄 상태</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#eef3f7;color:#142f46;font:16px/1.55 -apple-system,BlinkMacSystemFont,sans-serif;word-break:keep-all}}
main{{max-width:950px;margin:5vh auto;padding:38px 5%;background:white;border-radius:8px;box-shadow:0 10px 36px #14324710}}
header,footer,h2{{display:flex;align-items:center;justify-content:space-between;gap:12px;flex-wrap:wrap}}
header{{font-weight:650;color:#36536a}}svg{{width:68px;flex:none}}.brand{{display:flex;align-items:center;gap:16px}}
h1{{font-size:clamp(26px,4vw,44px);letter-spacing:-.045em;line-height:1.2;margin:30px 0 12px}}
h2{{font-size:19px;margin:0 0 18px}}.ok{{color:#00704e}}.warn,.notice{{color:#a54216}}
p{{margin:5px 0}}small,footer,dt,th{{font-size:14px;font-weight:450;color:#50677c}}
section{{border-top:1px solid #dbe4eb;margin-top:28px;padding-top:24px}}
dl{{display:grid;grid-template-columns:145px 1fr;gap:9px 12px;margin:0}}
dd{{margin:0}}dd small{{display:inline-block}}td{{overflow-wrap:anywhere}}h1,dd,p{{overflow-wrap:anywhere}}
table{{width:100%;border-collapse:collapse;text-align:left;font-variant-numeric:tabular-nums}}
td,th{{padding:10px 4px;border-bottom:1px solid #e4ebef}}td:last-child,th:last-child{{text-align:right}}
td.empty{{text-align:center;padding:28px;color:#50677c}}footer{{margin-top:26px}}a{{color:#0868a2}}
@media(max-width:650px){{main{{margin:0;padding:24px 5%;min-height:100vh}}dl{{grid-template-columns:84px minmax(0,1fr)}}td,th{{font-size:12px;padding:9px 2px}}td:nth-child(2){{width:68px}}svg{{width:45px}}.brand{{gap:8px}}header{{font-size:14px}}}}
</style><main>
<header><div class="brand"><svg viewBox="0 0 64 56" aria-hidden="true">
<path d="M13 22V3H51V22M5 41V19H59V41Z" fill="#eef3f7" stroke="#142f46" stroke-width="3"/>
<path d="M13 32H51V53H13Z" fill="white" stroke="#142f46" stroke-width="3"/>
<circle cx="51" cy="25" r="2" fill="#00704e"/>
<path fill="#00aedb" d="M18 38h7v9h-7z"/><path fill="#e73b81" d="M25 38h7v9h-7z"/>
<path fill="#ffda38" d="M32 38h7v9h-7z"/><path fill="#142f46" d="M39 38h7v9h-7z"/></svg>AirPrint Bridge</div>
<span class="ok">● Running</span></header>
<h1>{escape(config["name"])}</h1>
<p>{"AirPrint 광고 중" if queue.advertising else "광고 대기 중"} · {uptime // 3600}시간 {uptime // 60 % 60}분 {uptime % 60}초 가동</p>
<section><h2>프린터 <span class="{"ok" if queue.online else "warn"}">{connection}</span></h2>
{note}<dl><dt>모델</dt><dd>{escape(config["model"])}</dd>
<dt>감지 주소</dt><dd>{escape(queue.upstream or "—")}</dd>
<dt>용지와 인쇄</dt><dd>{summary}</dd>
<dt>해상도</dt><dd>{" / ".join(map(str, caps.resolutions))} dpi</dd>
<dt>여백 (mm)</dt><dd>{margins} <small>좌 / 우 / 상 / 하</small></dd></dl></section>
<section><h2>브리지</h2><dl><dt>수신 주소</dt><dd>{escape(address)}:{config["port"]}</dd>
<dt>입력 형식</dt><dd>{formats}</dd><dt>고정 UUID</dt><dd>{escape(config["uuid"])}</dd></dl></section>
<section><h2>최근 인쇄 작업 <small>진행 중 {state["jobs"]["active"]}건</small></h2>
<table><thead><tr><th>번호</th><th>접수 시각</th><th>형식</th><th>상태</th><th>소요 시간</th></tr></thead>
<tbody>{"".join(rows)}</tbody></table></section>
<footer><span>프린터 상태는 대기 중에 30초마다 확인합니다.</span><a href="/healthz">상태 JSON</a></footer>
</main></html>""".encode(),
    )
