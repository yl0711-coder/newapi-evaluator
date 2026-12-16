"""Local-only browser fixture. Real HTTP to this process and a controlled application clock."""
import asyncio
from datetime import datetime
import json
import random
from pathlib import Path
import sys
import time
from unittest.mock import AsyncMock

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from fastapi import Request
from fastapi.responses import Response
import uvicorn
import httpx

from features.admission import api as admission, main
from features.fullblood import domain, service, feishu, transport
from shared.registry import get_registry
from workbench import create_app

def loopback_only(event, args):
    if event == "socket.getaddrinfo" and args[0] != "127.0.0.1":
        raise AssertionError("non-loopback resolution")
    if event == "socket.connect" and isinstance(args[1],tuple) and args[1][0] != "127.0.0.1":
        raise AssertionError("non-loopback connection")


sys.addaudithook(loopback_only)
port = int(sys.argv[1])
now = datetime.now(domain.ZONE).replace(hour=14,minute=45,second=0,microsecond=0).timestamp()
time.time = lambda: now
app = create_app("all")
registry = get_registry()
requests = []
cards = []
main.wait_between_questions = AsyncMock()
admission.app.state.token_usage_check = None
for i, name in enumerate(("海风 · 合成渠道", "白桦 · 合成渠道"),1):
    prefix = "mock" if i == 1 else "alternate"
    registry.save(dict(name=name,base_url=f"http://127.0.0.1:{port}/{prefix}/v1",api_key=f"synthetic-channel-{i}",
                       multiplier=1,scope="mock",status="online"))
s = service.FullBlood(registry,clock=lambda:now)
service._service = s
s.rechecks.config = lambda: feishu.Config(origin="https://workbench.invalid",
                                         webhook="https://open.feishu.cn/open-apis/bot/v2/hook/synthetic")


async def notify(report):
    assert all("answer" not in r and "prompt" not in r for r in report["results"])
    cards.append(report["id"])
    return ""


s.rechecks.notifier = notify

# Original synthetic artwork for pixel tests. No fetched assets, fonts or production examples.
SKY = """<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 480 288" width="480" height="288">
<rect width="480" height="288" fill="#e2f4f5"/><circle cx="387" cy="57" r="33" fill="#ffcf64"/>
<path d="M0 197 Q112 100 217 190 T480 158 V288H0" fill="#acdbcd"/>
<path d="M0 207 Q102 173 195 218 T480 187 V288H0" fill="#76b69f"/>
<path d="M0 253 H480 V288 H0Z" fill="#e8daa3"/>
<path d="M39 68 h74 m-56 -12 h23 M313 94 h99" stroke="white" stroke-linecap="round" stroke-width="10"/>"""
WHEEL = """<g transform="translate(XPOS 209)">
<circle r="44" fill="#e7f3eb" stroke="#1d4248" stroke-width="8"/>
<g stroke="#719797" stroke-width="2.8"><path d="M-41 0H41M0 -41V41M-29 -29L29 29M-29 29L29 -29"/>
<path d="M0 -38A38 38 0 0 1 38 0" fill="none" stroke="#eb8c3e" stroke-width="7"/>
<animateTransform attributeName="transform" type="rotate" values="0;360" dur="1.4s" repeatCount="indefinite"/></g></g>"""
PELICAN = SKY + WHEEL.replace("XPOS","150") + WHEEL.replace("XPOS","313") + """
<g stroke-linecap="round" stroke-linejoin="round"><path d="M150 209L203 156L231 209H150M231 209L286 158H203M313 209L279 135"
 fill="none" stroke="#d8593b" stroke-width="9"/>
<path d="M269 135H294M202 156L191 138M174 139H208" stroke="#173942" stroke-width="9"/>
<circle cx="231" cy="209" r="13" fill="#254e56"/><path d="M231 209L247 225h11" fill="none" stroke="#e8ece6" stroke-width="5"/>
<g stroke="#244456" stroke-width="4"><path d="M204 125L236 167L215 188H237" fill="none" stroke="#e2853b" stroke-width="10"/>
<path d="M208 137 Q153 135 129 90 Q176 103 211 86 Q224 79 232 58 Q235 30 258 27 Q298 18 298 55
 Q269 65 266 84 Q261 100 274 128 Q273 143 249 139Z" fill="#fffdf7"/>
<path d="M227 101 Q187 87 158 108 L202 126 Q222 131 239 112" fill="#c5dfec"/>
<path d="M278 53 L379 69 Q366 101 320 97 Q284 94 278 53Z" fill="#ffad43"/>
<path d="M278 56 L377 69" fill="none"/><circle cx="270" cy="43" r="5" fill="#203845"/></g>
<path d="M215 133 L254 174 L247 215 L266 222" fill="none" stroke="#ff963c" stroke-width="11"/>
<path d="M93 141H62M120 160H68" stroke="#fff" stroke-width="5"/></g></svg>"""
RANDOM = """<html><head><style>
body{margin:0;padding:clamp(12px,3vw,36px);color:#173d39;background:#f5f9f8;font:16px system-ui}
header,main,footer{max-width:920px;margin:auto;box-sizing:border-box}
header,footer{display:flex;align-items:center;gap:12px}
header{font-size:22px;font-weight:650;margin-bottom:18px}
header svg{width:30px;height:30px}
main{background:#eef7f3;padding:12px;border:1px solid #c7e2d9;border-radius:20px}
main svg{display:block;width:100%;height:auto;border-radius:12px}
footer{margin-top:16px;justify-content:space-between;color:#496b61}
button{border:1px solid #b5ccc4;padding:7px 14px;border-radius:18px;background:white;
color:#4a675f;display:inline-flex;align-items:center;gap:6px}
button svg{width:16px;height:16px}
</style></head>
<body><header><svg viewBox="0 0 1200 1200"><circle cx="600" cy="600" r="600" fill="#265d54"/>
<path d="M230 660L970 250L680 950L550 680Z" fill="#fff8dc"/></svg>合成飞行展</header>
<main><svg xmlns="http://www.w3.org/2000/svg" width="480" height="288" viewBox="0 0 480 288">
<rect width="480" height="288" fill="#213055"/><circle cx="393" cy="65" r="34" fill="#ffda84"/>
<path d="M34 55h6m41 61h9m13 108h12m272 11h14M287 31h5" stroke="white" stroke-width="6" stroke-linecap="round"/>
<g id="craft"><path d="M172 149 52 177 159 196" fill="#ffa942"/><path d="M184 149 98 168 173 185" fill="#fff2af"/>
<path d="M149 133 Q295 84 369 148 Q289 222 149 194Z" fill="#ebf7ff"/>
<path d="M303 117 Q346 120 369 148 Q344 174 308 184Z" fill="#e66649"/>
<path d="M201 188 137 228H209L250 191M181 126 145 95 211 104 225 119" fill="#53bdb6"/>
<circle cx="269" cy="154" r="24" fill="#243151"/><circle cx="269" cy="154" r="17" fill="#84e2e4"/>
<g fill="#d59157" stroke="#593b39" stroke-width="4"><path d="M213 124 Q199 80 228 55 L259 77 245 134Z"/>
<circle cx="244" cy="78" r="30"/><ellipse cx="264" cy="85" rx="24" ry="15" fill="#ffe0ad"/>
<path d="M229 55Q197 28 200 88 Q208 110 229 55" fill="#915248"/><path d="M223 98 Q250 108 262 119" stroke-width="9"/>
<circle cx="254" cy="69" r="4" fill="#1c293a"/><ellipse cx="284" cy="80" rx="7" ry="5" fill="#202b39"/></g></g>
</svg></main><footer><span>夜航 · 小狗骑火箭</span><button><svg viewBox="0 0 24 24">
<path d="M4 11A8 8 0 1 1 6 18M4 4V11H11" fill="none" stroke="#4a675f" stroke-width="2"/></svg>重置</button></footer>
<script>const craft=document.getElementById('craft');
function fly(t){craft.setAttribute('transform','translate('+20*Math.sin(t/340)+' '+20*Math.cos(t/250)+')');
requestAnimationFrame(fly)} fly(0);</script></body></html>"""
CANDY = "合成演示。这里刻意保留一段不能证明最少性的论证，供人工核验。\n答案：21"


@app.post("/alternate/v1/{endpoint:path}")
@app.post("/mock/v1/{endpoint:path}")
async def model(endpoint: str, request: Request):
    body = await request.json()
    if endpoint == "responses":
        prompt = body["input"][0]["content"][0]["text"]
        assert body["stream"] is False and body["store"] is False
        assert body["max_output_tokens"] == (8192 if prompt == domain.CANDY else 32768)
    else:
        assert endpoint == "chat/completions"
        prompt = body["messages"][-1]["content"]
    question = {domain.PELICAN:"pelican",domain.RANDOM:"random",domain.CANDY:"candy"}.get(prompt,"other")
    if question in {"pelican","random"} and endpoint != "responses":
        assert len(body["messages"]) == 1 and body["max_tokens"] == 32768
    if not body["stream"] and body.get("max_tokens") == 2048:
        assert body["model"] == "gpt-6.2-sol" and len(body["messages"]) == 1 and "355" in prompt
        question = "trace"
    requests.append((endpoint,question,body.get("stream",False)))
    text = {"pelican":PELICAN,"random":RANDOM,"candy":CANDY}.get(question,"合成回答")
    if question == "trace":
        rng = random.Random(123)
        index = sum(part[1] == "trace" for part in requests) - 1
        text = [",".join(str(rng.randrange(1, 356)) for _ in range(n)) for n in (310, 320, 330)][index]
    if request.url.path.startswith("/alternate/"):
        text = (text.replace("#e2f4f5","#fde6d9").replace("#ffcf64","#ff8e62")
                .replace("#d8593b","#287194").replace("#76b69f","#8082a7")
                .replace("#acdbcd","#cec4d0").replace("#213055","#2e5856")
                .replace("#ffda84","#ffe5c4").replace("#e66649","#ef9e3f"))
    if endpoint == "responses":
        return {"status":"completed","output":[{"type":"message","role":"assistant",
                "content":[{"type":"output_text","text":text}]}]}
    if body.get("stream"):
        chunks = [{"choices":[{"delta":{"role":"assistant","content":text}}]},
                  {"choices":[{"delta":{},"finish_reason":"stop"}]},
                  {"choices":[],"usage":{"prompt_tokens":80,"completion_tokens":100}}]
        return Response("".join("data: "+json.dumps(chunk)+"\n\n" for chunk in chunks)+"data: [DONE]\n\n",
                        media_type="text/event-stream")
    return {"choices":[{"message":{"role":"assistant","content":text},"finish_reason":"stop"}]}


@app.get("/fixture/state")
async def state():
    return {"mockRequests":len(requests),"counts":{q:sum(item[1]==q for item in requests)
            for q in ("pelican","random","candy","other","trace")},"notifications":len(cards),"now":now}


@app.post("/fixture/temporary")
async def temporary():
    # Extension submissions require HTTPS. Map only this synthetic origin to the local Mock
    # before the transport boundary, keeping production URL checks and queue logic intact.
    original = "https://synthetic.invalid/v1"
    local = f"http://127.0.0.1:{port}/mock/v1"

    async def forward(req):
        assert req.method == "POST" and str(req.url) == original + "/chat/completions"
        async with httpx.AsyncClient(trust_env=False) as client:
            result = await client.post(local+"/chat/completions", content=req.content)
        return httpx.Response(200,stream=httpx.ByteStream(result.content),headers=result.headers)

    async def resend(channel, question, before):
        assert channel["base_url"] == original
        return await transport.send({**channel,"base_url":local},question,before)

    admission.app.state.upstream_transport = httpx.MockTransport(forward)
    s.rechecks.sender = resend
    return {"ready":True}


@app.post("/fixture/advance/{step}")
async def advance(step: str):
    global now
    if step == "patrol":
        now = domain.next_slot(now)
    elif step == "follow":
        now = s.rechecks.recent(10**6)[0]["due"]
    else:
        return Response(status_code=404)
    await s.tick(now)
    if s.worker:
        await s.worker
    await asyncio.gather(*s.rechecks.workers.values())
    await s.tick(now)
    if s.rechecks.delivery_worker:
        await s.rechecks.delivery_worker
    return await state()


@app.post("/fixture/history")
async def seed_history():
    # Backfill visual variety only; these records are excluded from actual mock request counts.
    with s.store.connect(True) as db:
        for target in s.store.targets():
            for n in range(1,48):
                for index,q in enumerate(domain.QUESTIONS):
                    content = (PELICAN,RANDOM,CANDY)[index]
                    status, note = domain.grade(q["id"], content)
                    if (n + target["id"]*5 + index*3)%17 == 0:
                        status = ["timeout","network_error","error","unknown","skipped"][n%5]
                        note, content = "http_503" if status=="error" else status,""
                    elif index == 2 and (n + target["id"])%12 == 0:
                        status, note, content = "wrong","20","合成演示\n答案：20"
                    elif index < 2 and (n + target["id"])%21 == 0:
                        status, note, content = "generation_failed","未识别完整 SVG","合成的非 SVG 回答"
                    db.execute("""INSERT INTO samples(target_id,revision,slot,name,wire_model,question_id,
                        prompt,state,reason,attempts,elapsed_ms,finished_at,answer,protocol)
                        VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (target["id"],1,now-n*1800,target["name"],target["wire_model"],q["id"],q["prompt"],
                         status,note,0 if status=="skipped" else 1,1234,now-n*1800+2,content,target["protocol"]))
    return await state()


if __name__ == "__main__":
    uvicorn.run(app, host="127.0.0.1",port=port,log_level="error",access_log=False)
