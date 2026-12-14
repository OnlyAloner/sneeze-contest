"""АПЧХИ: конкурс чихов на 127.0.0.1:8796.

Правила: чтобы попасть на доску, надо чихнуть прямо в браузере. Запись уходит
сюда, сервер меряет её (`audio.py`), whisper слушает, что в ней вообще звучит,
а модель выносит приговор (`judge.py`). Понравился балл — вписываешь имя, и
чих встаёт в таблицу вместе с записью: её можно переслушать.

Наружу страницу выводит дверь tgc-web: `apchi.onlyalonery.uz` -> Caddy на VPS
-> туннель -> :80 этой машины -> сюда (маршрут в WEB_ROUTES из
~/tg-claude-bridge/.env).

Громкость здесь — не абсолютные децибелы (их с микрофона в браузере не узнать:
у каждого своё усиление), а размах над фоном собственной комнаты. Подробности —
в шапке audio.py.

Черновик живёт в базе без имени и через два часа исчезает вместе с записью:
чихнул, не понравилось — ничего не осталось.
"""
from __future__ import annotations

import html
import json
import os
import re
import secrets
import sqlite3
import sys
import threading
import time
import urllib.parse
import uuid
from datetime import datetime, timezone
from functools import partial
from http.cookies import CookieError, SimpleCookie
from http.server import ThreadingHTTPServer, SimpleHTTPRequestHandler
from pathlib import Path

import audio
import cert
import judge

HERE = Path(__file__).resolve().parent
STATIC = HERE / "static"
DATA = Path(os.environ.get("SNEEZE_DATA", HERE / "data"))
AUDIO = DATA / "audio"
DB_PATH = DATA / "sneeze.db"
BIND = os.environ.get("SNEEZE_BIND", "127.0.0.1")
PORT = int(os.environ.get("SNEEZE_PORT", "8796"))
SITE = os.environ.get("SNEEZE_SITE", "https://apchi.onlyalonery.uz").rstrip("/")

MAX_UPLOAD = 6 << 20           # 6 МБ: 20 секунд opus весят в двадцать раз меньше
MAX_TRIES_HOUR = 12            # чихов с одного гостя в час
JUDGES = threading.Semaphore(2)  # столько разборов одновременно, не больше
DRAFT_TTL = 2 * 3600           # черновик без имени живёт два часа
COOKIE = "apchi"
NAME_LIMIT = 24
BOARD_LIMIT = 30

KINDS = {
    "audio/webm": "webm", "audio/ogg": "ogg", "audio/mp4": "m4a",
    "audio/mpeg": "mp3", "audio/wav": "wav", "audio/x-wav": "wav",
    "video/webm": "webm",   # Chrome иногда зовёт свой контейнер так
}
MIMES = {"webm": "audio/webm", "ogg": "audio/ogg", "m4a": "audio/mp4",
         "mp3": "audio/mpeg", "wav": "audio/wav"}

GUEST_RE = re.compile(r"^[A-Za-z0-9_-]{6,64}$")
ID_RE = re.compile(r"^[a-f0-9]{16}$")
# Имя на сертификат: буквы, дефис, апостроф. Цифр и знаков там быть не должно —
# бумага всё-таки официальная.
PART_RE = re.compile(r"^[А-Яа-яЁёA-Za-z][А-Яа-яЁёA-Za-z'\- ]{1,19}$")

DDL = """
CREATE TABLE IF NOT EXISTS sneezes (
    id       TEXT PRIMARY KEY,
    ts       INTEGER NOT NULL,
    name     TEXT,
    score    INTEGER NOT NULL,
    punch    REAL NOT NULL,
    peak     REAL NOT NULL,
    duration REAL NOT NULL,
    kind     TEXT NOT NULL,
    verdict  TEXT NOT NULL,
    tip      TEXT NOT NULL,
    heard    TEXT NOT NULL,
    ext      TEXT NOT NULL,
    guest    TEXT NOT NULL,
    ip       TEXT NOT NULL,
    token    TEXT NOT NULL,
    hidden   INTEGER NOT NULL DEFAULT 0
);
CREATE INDEX IF NOT EXISTS board ON sneezes (score DESC, ts);
CREATE INDEX IF NOT EXISTS tries ON sneezes (guest, ts);
"""

_local = threading.local()


def conn() -> sqlite3.Connection:
    """По соединению на поток: их у сервера несколько, а база одна."""
    db = getattr(_local, "db", None)
    if db is None:
        DATA.mkdir(parents=True, exist_ok=True)
        db = sqlite3.connect(DB_PATH, timeout=10)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("PRAGMA busy_timeout=10000")
        db.executescript(DDL)
        _local.db = db
    return db


def e(value: object) -> str:
    return html.escape(str(value), quote=True)


def when(ts: int) -> str:
    return datetime.fromtimestamp(ts, timezone.utc).astimezone().strftime("%d.%m.%Y")


# --------------------------------------------------------------------------- #
# Доска
# --------------------------------------------------------------------------- #

def board(limit: int = BOARD_LIMIT) -> list[sqlite3.Row]:
    return conn().execute(
        "SELECT id, ts, name, score, punch, kind, verdict, ext FROM sneezes"
        " WHERE name IS NOT NULL AND hidden = 0"
        " ORDER BY score DESC, ts ASC LIMIT ?", (limit,)).fetchall()


def place(score: int) -> int:
    """Какое место занял бы такой балл прямо сейчас."""
    ahead = conn().execute(
        "SELECT COUNT(*) FROM sneezes WHERE name IS NOT NULL AND hidden = 0"
        " AND score > ?", (score,)).fetchone()[0]
    return int(ahead) + 1


def record() -> int:
    row = conn().execute(
        "SELECT MAX(score) FROM sneezes WHERE name IS NOT NULL AND hidden = 0"
    ).fetchone()
    return int(row[0] or 0)


def leader() -> sqlite3.Row | None:
    """Кто сейчас первый. Сертификат выдаётся только ему и только пока он первый."""
    return conn().execute(
        "SELECT id, token, name, score, punch, ts FROM sneezes"
        " WHERE name IS NOT NULL AND hidden = 0"
        " ORDER BY score DESC, ts ASC LIMIT 1").fetchone()


def tries(guest: str, ip: str) -> int:
    edge = int(time.time()) - 3600
    return int(conn().execute(
        "SELECT COUNT(*) FROM sneezes WHERE ts > ? AND (guest = ? OR ip = ?)",
        (edge, guest, ip)).fetchone()[0])


def sweep() -> None:
    """Черновики без имени: запись на диске и строка в базе живут два часа."""
    edge = int(time.time()) - DRAFT_TTL
    db = conn()
    rows = db.execute("SELECT id, ext FROM sneezes WHERE name IS NULL AND ts < ?",
                      (edge,)).fetchall()
    for row in rows:
        (AUDIO / f"{row['id']}.{row['ext']}").unlink(missing_ok=True)
    db.execute("DELETE FROM sneezes WHERE name IS NULL AND ts < ?", (edge,))
    db.commit()


def janitor() -> None:
    while True:
        try:
            sweep()
        except (sqlite3.Error, OSError) as trouble:
            sys.stderr.write(f"sneeze: уборка споткнулась: {trouble}\n")
        time.sleep(600)


# --------------------------------------------------------------------------- #
# Разбор одного чиха
# --------------------------------------------------------------------------- #

def stash(blob: bytes, ext: str) -> tuple[str, Path]:
    AUDIO.mkdir(parents=True, exist_ok=True)
    ident = uuid.uuid4().hex[:16]
    path = AUDIO / f"{ident}.{ext}"
    path.write_bytes(blob)
    return ident, path


def listen(path: Path, ident: str) -> str:
    """Расшифровка: копия в каталог вложений моста, откуда её видит контейнер."""
    room = judge.STT_MEDIA / "sneeze"
    try:
        room.mkdir(parents=True, exist_ok=True)
        wav = room / f"{ident}.wav"
        audio.to_wav(path, wav)
    except (OSError, audio.AudioError):
        return ""
    try:
        return judge.transcribe(wav)
    finally:
        wav.unlink(missing_ok=True)


def examine(blob: bytes, ext: str, guest: str, ip: str) -> dict:
    ident, path = stash(blob, ext)
    try:
        metrics = audio.metrics(audio.decode(path))
    except audio.AudioError:
        path.unlink(missing_ok=True)
        raise
    heard = listen(path, ident)
    with JUDGES:
        try:
            call = judge.verdict(metrics, heard)
        except judge.JudgeError as trouble:
            # Судья молчит — заход не пропадает: балл остаётся наш, измеренный,
            # и это видно на карточке. Иначе человек чихнул впустую.
            sys.stderr.write(f"sneeze: судья не ответил: {trouble}\n")
            call = {"sneeze": True, "kind": "чих", "score": metrics["hint"],
                    "verdict": "Судья отлучился — балл по одним приборам.",
                    "tip": ""}
    token = secrets.token_urlsafe(18)
    conn().execute(
        "INSERT INTO sneezes (id, ts, name, score, punch, peak, duration, kind,"
        " verdict, tip, heard, ext, guest, ip, token) VALUES (?,?,NULL,?,?,?,?,?,?,?,?,?,?,?,?)",
        (ident, int(time.time()), call["score"], metrics["punch_db"],
         metrics["peak_db"], metrics["duration"], call["kind"], call["verdict"],
         call["tip"], heard, ext, guest, ip, token))
    conn().commit()
    return {"id": ident, "token": token, "metrics": metrics, **call,
            "place": place(call["score"]), "record": record()}


# --------------------------------------------------------------------------- #
# Страница
# --------------------------------------------------------------------------- #

def rows_html() -> str:
    rows = board()
    if not rows:
        return ('<p class="empty">Доска пуста. Первый чих войдёт в историю '
                'просто так.</p>')
    out = ['<ol class="board">']
    for i, row in enumerate(rows, 1):
        medal = {1: "🥇", 2: "🥈", 3: "🥉"}.get(i, f"{i}")
        out.append(
            f'<li class="row{" top" if i == 1 else ""}">'
            f'<span class="rank">{medal}</span>'
            f'<button class="play" data-src="/a/{row["id"]}.{e(row["ext"])}" '
            f'title="Послушать">▶</button>'
            f'<span class="who">{e(row["name"])}</span>'
            f'<span class="verdict">{e(row["verdict"])}</span>'
            f'<span class="db">{row["punch"]:.0f} дБ</span>'
            f'<span class="score">{row["score"]}</span>'
            f'<span class="date">{when(row["ts"])}</span></li>')
    out.append("</ol>")
    return "".join(out)


ICON = ("data:image/svg+xml,%3Csvg xmlns='http://www.w3.org/2000/svg' "
        "viewBox='0 0 32 32'%3E%3Ctext y='26' font-size='26'%3E%F0%9F%A4%A7"
        "%3C/text%3E%3C/svg%3E")


def page() -> bytes:
    best = record()
    top = f"{best} из 100" if best else "ещё не поставлен"
    # Кому предложить сертификат, решает браузер: ключ чемпионского чиха лежит
    # у него в localStorage. Сервер лишь называет, кто сейчас первый.
    first = leader()
    top_id = first["id"] if first else ""
    body = f"""<!doctype html>
<html lang="ru"><head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>АПЧХИ — кто громче всех чихает</title>
<meta name="description" content="Чихни в микрофон, ИИ измерит громкость и поставит балл. Доска рекордов.">
<link rel="canonical" href="{SITE}/">
<meta property="og:title" content="АПЧХИ — кто громче всех чихает">
<meta property="og:description" content="Рекорд доски: {top}. Чихни в микрофон и побей его.">
<meta property="og:url" content="{SITE}/">
<meta property="og:type" content="website">
<link rel="icon" href="{ICON}">
<link rel="stylesheet" href="/static/style.css?v=4">
</head><body>
<header>
  <h1>АПЧХИ</h1>
  <p class="lead">Кто громче всех чихает. Рекорд доски — <b>{top}</b>.</p>
</header>

<main>
<section class="stage" id="stage">
  <button id="go" class="go">Чихнуть в микрофон</button>
  <p class="hint" id="hint">Нажми, помолчи секунду — и чихай. Запись идёт прямо
  в браузере, десять секунд максимум.</p>
  <div class="meter"><div class="level" id="level"></div></div>
  <div id="card" class="card" hidden></div>
</section>

<section class="rules">
  <h2>Как считается громкость</h2>
  <p>Абсолютных децибел с микрофона не узнать: у каждого своё усиление. Поэтому
  меряется <b>размах</b> — насколько всплеск громче тишины твоей же комнаты.
  Комната у всех своя, и она же линейка. Дальше смотрим, как резко начался
  звук, сколько держался и много ли в нём шипения: у чиха всё это своё, и на
  крик «ААА» он не похож. Приговор выносит модель, но балл она может сдвинуть
  от измеренного лишь немного — доска живёт на приборах, а не на настроении.</p>
</section>

<section class="leaderboard">
  <h2>Доска</h2>
  <div id="rows">{rows_html()}</div>
  <div id="cert" class="certbox" data-top="{top_id}" hidden></div>
</section>
</main>

<footer><p>Записи хранятся, чтобы их можно было переслушать. Не понравился
балл — не вписывай имя, и через пару часов от записи не останется ничего.</p>
</footer>
<script src="/static/app.js?v=4"></script>
</body></html>"""
    return body.encode("utf-8")


# --------------------------------------------------------------------------- #
# HTTP
# --------------------------------------------------------------------------- #

class Handler(SimpleHTTPRequestHandler):
    server_version = "apchi"
    protocol_version = "HTTP/1.1"

    def log_message(self, fmt: str, *args) -> None:
        sys.stderr.write("%s %s\n" % (self.address_string(), fmt % args))

    def finish(self) -> None:
        """Поток у ThreadingHTTPServer одноразовый: без явного close его
        соединение с базой не отпускалось, и за двое суток процесс упёрся
        в лимит 1024 дескриптора — сайт встал с «unable to open database file»."""
        try:
            super().finish()
        finally:
            db = getattr(_local, "db", None)
            if db is not None:
                db.close()
                _local.db = None

    # -- мелочи ------------------------------------------------------------ #

    def client_ip(self) -> str:
        """Настоящий адрес виден только когда запрос пришёл от нашей же двери.

        Берём `CF-Connecting-IP`, а не `X-Forwarded-For`: перед нами Cloudflare,
        и в XFF доезжает адрес его узла — на verbose из-за этого все игроки
        слились в одну корзину лимитов.
        """
        if self.client_address[0] not in ("127.0.0.1", "::1"):
            return self.client_address[0]
        for header in ("CF-Connecting-IP", "X-Forwarded-For"):
            value = self.headers.get(header, "")
            if value:
                return value.split(",")[0].strip()[:64]
        return self.client_address[0]

    def guest(self) -> tuple[str, str | None]:
        """Кто чихает. Входа нет, гостя опознаёт кука — по ней же лимит."""
        raw = self.headers.get("Cookie", "")
        try:
            jar = SimpleCookie(raw)
        except CookieError:
            jar = SimpleCookie()
        have = jar[COOKIE].value if COOKIE in jar else ""
        if GUEST_RE.match(have or ""):
            return have, None
        fresh = secrets.token_urlsafe(12)
        return fresh, fresh

    def send_body(self, body: bytes, ctype: str, code: int = 200,
                  cookie: str | None = None, cache: str = "no-store") -> None:
        self.send_response(code)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        if cookie:
            secure = "; Secure" if self.headers.get("X-Forwarded-Proto") == "https" else ""
            self.send_header("Set-Cookie",
                             f"{COOKIE}={cookie}; Path=/; Max-Age=31536000; "
                             f"HttpOnly; SameSite=Lax{secure}")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def send_json(self, data: dict, code: int = 200, cookie: str | None = None) -> None:
        body = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_body(body, "application/json; charset=utf-8", code, cookie)

    def fail(self, code: int, why: str, cookie: str | None = None) -> None:
        self.send_json({"ok": False, "error": why}, code, cookie)

    def read_body(self, limit: int) -> bytes | None:
        try:
            size = int(self.headers.get("Content-Length") or 0)
        except ValueError:
            return None
        if size <= 0 or size > limit:
            return None
        chunks, left = [], size
        while left > 0:
            part = self.rfile.read(min(left, 1 << 16))
            if not part:
                return None
            chunks.append(part)
            left -= len(part)
        return b"".join(chunks)

    # -- маршруты ---------------------------------------------------------- #

    def do_GET(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/":
            guest, fresh = self.guest()
            self.send_body(page(), "text/html; charset=utf-8", cookie=fresh)
        elif path == "/healthz":
            self.send_body(b"ok\n", "text/plain; charset=utf-8")
        elif path == "/api/board":
            top = leader()
            self.send_json({"ok": True, "html": rows_html(), "record": record(),
                            "top": top["id"] if top else ""})
        elif path.startswith("/static/"):
            self.serve_static(path[len("/static/"):])
        elif path.startswith("/a/"):
            self.serve_audio(path[len("/a/"):])
        elif path == "/cert.png":
            self.serve_cert(urllib.parse.parse_qs(self.path.partition("?")[2]))
        elif path == "/robots.txt":
            self.send_body(f"User-agent: *\nAllow: /\nSitemap: {SITE}/\n".encode(),
                           "text/plain; charset=utf-8")
        else:
            self.send_body(b"not found\n", "text/plain; charset=utf-8", 404)

    do_HEAD = do_GET

    def serve_static(self, name: str) -> None:
        safe = re.fullmatch(r"[a-z0-9._-]+", name or "")
        path = STATIC / name if safe else None
        if not path or not path.is_file():
            self.send_body(b"not found\n", "text/plain; charset=utf-8", 404)
            return
        types = {".js": "application/javascript; charset=utf-8",
                 ".css": "text/css; charset=utf-8", ".png": "image/png"}
        ctype = types.get(path.suffix, "application/octet-stream")
        self.send_body(path.read_bytes(), ctype, cache="public, max-age=600")

    def serve_audio(self, name: str) -> None:
        stem, _, ext = name.rpartition(".")
        if not ID_RE.match(stem or "") or ext not in MIMES:
            self.send_body(b"not found\n", "text/plain; charset=utf-8", 404)
            return
        row = conn().execute("SELECT hidden FROM sneezes WHERE id = ?", (stem,)).fetchone()
        path = AUDIO / f"{stem}.{ext}"
        if row is None or row["hidden"] or not path.is_file():
            self.send_body(b"not found\n", "text/plain; charset=utf-8", 404)
            return
        self.send_body(path.read_bytes(), MIMES[ext], cache="public, max-age=86400")

    def serve_cert(self, query: dict[str, list[str]]) -> None:
        """Бумага «НАЧХАЛ» первому месту.

        Кто первый — решает доска, а не адресная строка: ключ чиха должен
        совпасть с ключом нынешнего чемпиона. Иначе сертификат себе выписал бы
        любой, и он перестал бы что-либо значить.
        """
        one = lambda key: (query.get(key) or [""])[0].strip()
        top = leader()
        if top is None or one("id") != top["id"]:
            self.send_body("Сертификат выдаётся только первому месту.".encode(),
                           "text/plain; charset=utf-8", 403)
            return
        if not secrets.compare_digest(top["token"].encode("utf-8"),
                                      one("token").encode("utf-8")):
            self.send_body("Этот рекорд не твой.".encode(),
                           "text/plain; charset=utf-8", 403)
            return
        first, last = one("first")[:20], one("last")[:20]
        if not PART_RE.match(first) or not PART_RE.match(last):
            self.send_body("Нужны имя и фамилия буквами.".encode(),
                           "text/plain; charset=utf-8", 400)
            return
        try:
            png = cert.render(f"{first} {last}", int(top["score"]),
                              float(top["punch"]), int(top["ts"]))
        except (OSError, ValueError) as trouble:
            sys.stderr.write(f"sneeze: сертификат не нарисовался: {trouble}\n")
            self.send_body("Бумага кончилась, попробуй позже.".encode(),
                           "text/plain; charset=utf-8", 500)
            return
        self.send_response(200)
        self.send_header("Content-Type", "image/png")
        self.send_header("Content-Length", str(len(png)))
        self.send_header("Cache-Control", "no-store")
        if one("dl"):
            self.send_header("Content-Disposition",
                             'attachment; filename="nachhal.png"')
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(png)

    def do_POST(self) -> None:
        path = self.path.split("?", 1)[0]
        if path == "/api/sneeze":
            self.post_sneeze()
        elif path == "/api/save":
            self.post_save()
        else:
            self.fail(404, "нет такой ручки")

    def post_sneeze(self) -> None:
        guest, fresh = self.guest()
        ip = self.client_ip()
        ctype = (self.headers.get("Content-Type") or "").split(";")[0].strip().lower()
        ext = KINDS.get(ctype)
        if not ext:
            self.fail(415, "такой звук я слушать не умею", fresh)
            return
        blob = self.read_body(MAX_UPLOAD)
        if not blob:
            self.fail(400, "запись не доехала", fresh)
            return
        try:
            if tries(guest, ip) >= MAX_TRIES_HOUR:
                self.fail(429, "на сегодня хватит чихать — попробуй через час", fresh)
                return
            result = examine(blob, ext, guest, ip)
        except audio.AudioError as trouble:
            self.fail(400, f"с записью беда: {trouble}", fresh)
            return
        except (sqlite3.Error, OSError) as trouble:
            sys.stderr.write(f"sneeze: заход сорвался: {trouble}\n")
            self.fail(500, "у судьи что-то упало, попробуй ещё раз", fresh)
            return
        self.send_json({"ok": True, **result}, cookie=fresh)

    def post_save(self) -> None:
        raw = self.read_body(4096)
        try:
            data = json.loads((raw or b"{}").decode("utf-8"))
        except ValueError:
            self.fail(400, "не разобрать запрос")
            return
        ident = str(data.get("id") or "")
        token = str(data.get("token") or "")
        name = " ".join(str(data.get("name") or "").split())[:NAME_LIMIT]
        if not ID_RE.match(ident) or not token:
            self.fail(400, "чих потерялся")
            return
        if len(name) < 2:
            self.fail(400, "имя покороче двух букв не считается")
            return
        db = conn()
        row = db.execute("SELECT token, name FROM sneezes WHERE id = ?", (ident,)).fetchone()
        # Сравниваем байтами: compare_digest на строке с кириллицей падает,
        # а подсунуть её в запрос может кто угодно.
        if row is None or not secrets.compare_digest(
                row["token"].encode("utf-8"), token.encode("utf-8")):
            self.fail(403, "этот чих не твой")
            return
        if row["name"] is not None:
            self.fail(409, "этот чих уже подписан")
            return
        db.execute("UPDATE sneezes SET name = ? WHERE id = ?", (name, ident))
        db.commit()
        score = db.execute("SELECT score FROM sneezes WHERE id = ?", (ident,)).fetchone()["score"]
        top = leader()
        self.send_json({"ok": True, "place": place(int(score)), "html": rows_html(),
                        "top": top["id"] if top else "",
                        "champion": bool(top and top["id"] == ident)})


def main() -> None:
    DATA.mkdir(parents=True, exist_ok=True)
    AUDIO.mkdir(parents=True, exist_ok=True)
    conn()
    threading.Thread(target=janitor, daemon=True).start()
    server = ThreadingHTTPServer((BIND, PORT), partial(Handler, directory=str(STATIC)))
    server.daemon_threads = True
    sys.stderr.write(f"apchi: слушаю http://{BIND}:{PORT}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
