"""One-time Telegram authorization on a loopback-only web page."""

import asyncio
import io
import json
import logging
import secrets

from aiohttp import web
import qrcode
from telethon.errors import PasswordHashInvalidError, SessionPasswordNeededError

from .client import make_client


HTML = """<!doctype html><html lang="ru"><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<title>Подключение Telegram</title><link rel="stylesheet" href="style.css">
<main><h1>Подключение Telegram</h1>
<p>Открой Telegram на телефоне: <b>Настройки → Устройства → Подключить устройство</b>.
Отсканируй QR-код. Он обновляется автоматически.</p>
<img id="qr" alt="QR-код для входа в Telegram" width="300" height="300">
<p id="status" role="status">Подключаюсь к Telegram…</p>
<form id="password-form" hidden><label>Пароль двухэтапной аутентификации
<input id="password" name="password" type="password" autocomplete="off" required></label>
<button>Подтвердить вход</button></form>
<p class="note">Ключи и сессия сохраняются на этом компьютере вне папки проекта.
Пароль не сохраняется. Коннектор предоставляет только инструменты чтения.</p></main>
<script src="app.js"></script></html>"""

CSS = """body{font:17px/1.5 system-ui;background:#f3f5f8;color:#17212b;margin:0;padding:24px}
main{max-width:560px;margin:24px auto;background:white;padding:32px;border-radius:20px}
h1{font-size:27px}img{display:block;margin:24px auto;max-width:100%;object-fit:contain}
label,input,button{display:block;width:100%;box-sizing:border-box}input,button{font:inherit;padding:12px;
margin-top:12px;border:1px solid #ccd3db;border-radius:8px}button{background:#2481cc;color:white;cursor:pointer}
.note{font-size:14px;color:#66717e}#status{font-weight:600} [hidden]{display:none!important}"""

JS = """let version=-1;
async function poll(){try{const s=await (await fetch('state',{cache:'no-store'})).json();
document.getElementById('status').textContent=s.message;
document.getElementById('password-form').hidden=s.status!=='password';
const qr=document.getElementById('qr');qr.hidden=s.status!=='qr';
if(s.status==='qr'&&s.version!==version){version=s.version;qr.src='qr.png?v='+version;}
if(s.status!=='done'&&s.status!=='error')setTimeout(poll,1500);
}catch(e){document.getElementById('status').textContent='Локальная страница недоступна.';}}
document.getElementById('password-form').addEventListener('submit',async e=>{e.preventDefault();
const input=document.getElementById('password');const value=input.value;input.value='';
await fetch('password',{method:'POST',headers:{'Content-Type':'application/json'},body:JSON.stringify({password:value})});});
poll();"""


async def run():
    logging.getLogger("telethon").setLevel(logging.CRITICAL)
    client = make_client()
    token = secrets.token_urlsafe(24)
    prefix = f"/{token}/"
    state = {"status": "connecting", "message": "Подключаюсь к Telegram…", "version": 0}
    qr_image = b""
    password_future = None
    done = asyncio.Event()
    origin = ""

    @web.middleware
    async def protect(request, handler):
        if not request.path.startswith(prefix):
            raise web.HTTPNotFound()
        if request.method == "POST" and request.headers.get("Origin") != origin:
            raise web.HTTPForbidden()
        response = await handler(request)
        response.headers.update({
            "Cache-Control": "no-store",
            "Referrer-Policy": "no-referrer",
            "X-Content-Type-Options": "nosniff",
            "Content-Security-Policy": "default-src 'self'; frame-ancestors 'none'; base-uri 'none'; form-action 'self'",
        })
        return response

    async def index(_request):
        return web.Response(text=HTML, content_type="text/html")

    async def app_js(_request):
        return web.Response(text=JS, content_type="application/javascript")

    async def style(_request):
        return web.Response(text=CSS, content_type="text/css")

    async def status(_request):
        return web.json_response(state)

    async def image(_request):
        return web.Response(body=qr_image, content_type="image/png")

    async def password(request):
        if state["status"] != "password" or password_future is None or password_future.done():
            return web.json_response({"accepted": False}, status=409)
        body = await request.json()
        value = body.get("password")
        if not isinstance(value, str) or not value or len(value) > 1024:
            return web.json_response({"accepted": False}, status=400)
        password_future.set_result(value)
        return web.json_response({"accepted": True})

    app = web.Application(middlewares=[protect], client_max_size=8192)
    app.router.add_get(prefix, index)
    app.router.add_get(prefix + "app.js", app_js)
    app.router.add_get(prefix + "style.css", style)
    app.router.add_get(prefix + "state", status)
    app.router.add_get(prefix + "qr.png", image)
    app.router.add_post(prefix + "password", password)
    runner = web.AppRunner(app, access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    origin = f"http://127.0.0.1:{port}"
    print(json.dumps({"login_url": origin + prefix}), flush=True)

    async def authorize():
        nonlocal qr_image, password_future
        try:
            await asyncio.wait_for(client.connect(), timeout=40)
            if not await client.is_user_authorized():
                qr = await client.qr_login()
                while True:
                    data = io.BytesIO()
                    qrcode.make(qr.url).save(data, format="PNG")
                    qr_image = data.getvalue()
                    state.update(status="qr", message="Отсканируй QR-код в Telegram на телефоне.", version=state["version"] + 1)
                    try:
                        await qr.wait(timeout=25)
                        break
                    except asyncio.TimeoutError:
                        await qr.recreate()
                    except SessionPasswordNeededError:
                        while True:
                            password_future = asyncio.get_running_loop().create_future()
                            state.update(status="password", message="Введи пароль двухэтапной аутентификации на этой странице.")
                            secret = await password_future
                            try:
                                await client.sign_in(password=secret)
                                del secret
                                break
                            except PasswordHashInvalidError:
                                del secret
                                state["message"] = "Неверный пароль. Попробуй ещё раз."
                        break
            me = await client.get_me()
            qr_image = b""
            name = " ".join(x for x in [me.first_name, me.last_name] if x)
            state.update(status="done", message=f"Telegram подключён: {name}. Можно закрыть страницу.")
            print(json.dumps({"authorized": True, "id": me.id, "name": name}, ensure_ascii=False), flush=True)
            done.set()
        except Exception as exc:
            qr_image = b""
            state.update(status="error", message="Не удалось подключиться. Причина доступна в локальном процессе настройки.")
            print(json.dumps({"authorized": False, "error_type": type(exc).__name__}), flush=True)
            done.set()

    task = asyncio.create_task(authorize())
    try:
        await done.wait()
        if state["status"] == "done":
            await asyncio.sleep(20)
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        await client.disconnect()
        await runner.cleanup()
    if state["status"] != "done":
        raise SystemExit(1)


def main():
    asyncio.run(run())


if __name__ == "__main__":
    main()
