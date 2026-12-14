"""Проверка АПЧХИ: метрики честные, сервер отдаёт страницу, доска не врёт.

    python3 -m unittest discover -s tests

Судью (модель) в тестах не зовём: он стоит денег и отвечает по-разному. Вместо
него — заглушка; проверяем не его остроумие, а то, что сервер делает с его
ответом: подрезает балл, подписывает чих, прячет чужой.
"""
from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.parse
import urllib.request
import wave
from functools import partial
from http.server import ThreadingHTTPServer
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

ROOM = tempfile.mkdtemp(prefix="apchi-test-")
os.environ["SNEEZE_DATA"] = ROOM

import audio   # noqa: E402
import judge   # noqa: E402
import server  # noqa: E402


def sample(kind: str, path: Path) -> Path:
    """Чих и крик из шума: настоящую запись в тест не положишь."""
    sr = audio.SR
    rng = np.random.default_rng(7)
    room = rng.normal(0, 0.002, int(sr * 0.8))
    if kind == "sneeze":
        t = np.arange(int(sr * 0.3)) / sr
        body = rng.normal(0, 0.35, len(t)) * np.exp(-t * 9)
    else:
        t = np.arange(int(sr * 2.5)) / sr
        body = 0.3 * np.sin(2 * np.pi * 220 * t) * np.minimum(1, t * 4)
    x = np.clip(np.concatenate([room, body, room]), -1, 1)
    raw = path.with_suffix(".wav")
    with wave.open(str(raw), "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(sr)
        w.writeframes((x * 32767).astype("<i2").tobytes())
    subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(raw),
                    "-c:a", "libopus", "-b:a", "48k", str(path)], check=True)
    return path


class MetricsTest(unittest.TestCase):
    def setUp(self) -> None:
        self.room = Path(tempfile.mkdtemp(prefix="apchi-audio-"))

    def test_sneeze_beats_scream(self) -> None:
        chih = audio.metrics(audio.decode(sample("sneeze", self.room / "a.webm")))
        krik = audio.metrics(audio.decode(sample("scream", self.room / "b.webm")))
        self.assertGreater(chih["hint"], krik["hint"])
        self.assertLess(chih["attack_ms"], krik["attack_ms"])
        self.assertLess(chih["burst_ms"], krik["burst_ms"])

    def test_quiet_room_is_not_a_record(self) -> None:
        """Тишина не должна набирать баллы просто потому, что она тихая."""
        rng = np.random.default_rng(1)
        x = rng.normal(0, 0.002, audio.SR).astype(np.float32)
        self.assertLess(audio.metrics(x)["hint"], 20)

    def test_too_short_is_refused(self) -> None:
        with self.assertRaises(audio.AudioError):
            audio.metrics(np.zeros(100, dtype=np.float32))

    def test_garbage_is_refused(self) -> None:
        junk = self.room / "junk.webm"
        junk.write_bytes(b"not a sound at all")
        with self.assertRaises(audio.AudioError):
            audio.decode(junk)


class ClampTest(unittest.TestCase):
    """Балл судьи живёт внутри коридора вокруг измеренного."""

    def test_drift_is_cut(self) -> None:
        high = judge.clean({"sneeze": True, "score": 100, "verdict": "ого"}, 40)
        self.assertEqual(high["score"], 40 + judge.DRIFT)
        low = judge.clean({"sneeze": True, "score": 0, "verdict": "фи"}, 40)
        self.assertEqual(low["score"], 40 - judge.DRIFT)

    def test_not_a_sneeze_is_capped(self) -> None:
        call = judge.clean({"sneeze": False, "score": 95, "verdict": "это крик"}, 95)
        self.assertLessEqual(call["score"], 20)

    def test_junk_answer_falls_back_to_hint(self) -> None:
        self.assertEqual(judge.clean({"verdict": "?"}, 55)["score"], 55)

    def test_json_in_a_fence(self) -> None:
        raw = '```json\n{"sneeze": true, "score": 50}\n```'
        self.assertEqual(judge.parse(raw)["score"], 50)


class SiteTest(unittest.TestCase):
    """Сервер целиком, но с подменённым судьёй и без whisper."""

    @classmethod
    def setUpClass(cls) -> None:
        server.judge.verdict = lambda m, heard: {
            "sneeze": m["hint"] > 30, "kind": "чих", "score": m["hint"],
            "verdict": "заглушка", "tip": ""}
        server.listen = lambda path, ident: ""
        cls.http = ThreadingHTTPServer(("127.0.0.1", 0),
                                       partial(server.Handler, directory=str(server.STATIC)))
        cls.base = f"http://127.0.0.1:{cls.http.server_address[1]}"
        threading.Thread(target=cls.http.serve_forever, daemon=True).start()
        cls.room = Path(tempfile.mkdtemp(prefix="apchi-site-"))

    @classmethod
    def tearDownClass(cls) -> None:
        cls.http.shutdown()
        cls.http.server_close()

    def call(self, path: str, body: bytes | None = None, ctype: str = "") -> tuple[int, dict]:
        req = urllib.request.Request(self.base + path, data=body, method="POST" if body else "GET")
        if ctype:
            req.add_header("Content-Type", ctype)
        try:
            with urllib.request.urlopen(req, timeout=60) as res:
                raw, code = res.read(), res.status
        except urllib.error.HTTPError as err:
            raw, code = err.read(), err.code
        try:
            return code, json.loads(raw)
        except ValueError:
            return code, {"raw": raw.decode("utf-8", "replace")}

    def test_page_and_health(self) -> None:
        code, data = self.call("/healthz")
        self.assertEqual(code, 200)
        code, data = self.call("/")
        self.assertEqual(code, 200)
        self.assertIn("АПЧХИ", data["raw"])

    def test_full_round(self) -> None:
        blob = sample("sneeze", self.room / "s.webm").read_bytes()
        code, data = self.call("/api/sneeze", blob, "audio/webm")
        self.assertEqual(code, 200, data)
        self.assertTrue(data["ok"])
        self.assertTrue(data["sneeze"])
        ident, token = data["id"], data["token"]

        # Пока имени нет — на доске пусто.
        code, board = self.call("/api/board")
        self.assertNotIn(ident, board["html"])

        code, saved = self.call("/api/save", json.dumps(
            {"id": ident, "token": token, "name": "Тест"}).encode(), "application/json")
        self.assertEqual(code, 200, saved)
        self.assertEqual(saved["place"], 1)
        self.assertIn(ident, saved["html"])

        # Запись отдаётся и слушается.
        code, sound = self.call(f"/a/{ident}.webm")
        self.assertEqual(code, 200)

        # Второй раз тот же чих не подписать.
        code, again = self.call("/api/save", json.dumps(
            {"id": ident, "token": token, "name": "Ещё"}).encode(), "application/json")
        self.assertEqual(code, 409)

    def test_foreign_token_and_bad_input(self) -> None:
        code, data = self.call("/api/save", json.dumps(
            {"id": "0" * 16, "token": "кириллица", "name": "Вор"}).encode(), "application/json")
        self.assertIn(code, (403, 400))
        code, data = self.call("/api/sneeze", b"hello", "text/plain")
        self.assertEqual(code, 415)
        code, data = self.call("/api/sneeze", b"hello" * 500, "audio/webm")
        self.assertEqual(code, 400)

    def test_certificate_for_the_champion_only(self) -> None:
        blob = sample("sneeze", self.room / "c.webm").read_bytes()
        code, first = self.call("/api/sneeze", blob, "audio/webm")
        self.assertEqual(code, 200, first)
        code, saved = self.call("/api/save", json.dumps(
            {"id": first["id"], "token": first["token"], "name": "Чемпион"}).encode(),
            "application/json")
        self.assertEqual(code, 200, saved)

        top = server.leader()
        args = f"id={top['id']}&token={top['token']}&first=Михаил&last=Попов"
        code, paper = self.call("/cert.png?" + urllib.parse.quote(args, safe="=&"))
        self.assertEqual(code, 200)
        self.assertIn("PNG", paper["raw"][:8])

        # Чужой ключ бумаги не даёт.
        code, denied = self.call("/cert.png?" + urllib.parse.quote(
            f"id={top['id']}&token=нетакой&first=Вася&last=Пупкин", safe="=&"))
        self.assertEqual(code, 403)

        # И не первому месту — тоже.
        code, denied = self.call("/cert.png?" + urllib.parse.quote(
            f"id={'0' * 16}&token={top['token']}&first=Вася&last=Пупкин", safe="=&"))
        self.assertEqual(code, 403)

        # Цифры и мусор в имени на официальную бумагу не попадают.
        code, denied = self.call("/cert.png?" + urllib.parse.quote(
            f"id={top['id']}&token={top['token']}&first=x&last=<script>", safe="=&"))
        self.assertEqual(code, 400)

    def test_certificate_is_a_png(self) -> None:
        import cert
        png = cert.render("Михаил Попов", 92, 47.2, 1789994400)
        self.assertTrue(png.startswith(b"\x89PNG"))
        self.assertGreater(len(png), 5000)

    def test_no_path_tricks(self) -> None:
        code, data = self.call("/a/..%2f..%2fetc%2fpasswd.webm")
        self.assertEqual(code, 404)
        code, data = self.call("/static/../server.py")
        self.assertEqual(code, 404)


@unittest.skipUnless(shutil.which("qjs"), "нет quickjs — разметку не проверяем")
class ScriptTest(unittest.TestCase):
    """app.js в quickjs: до сертификата чемпиона иначе не добраться без микрофона."""

    def test_certificate_flow(self) -> None:
        here = Path(__file__).resolve().parent
        done = subprocess.run(["qjs", "--module", str(here / "dom_smoke.js")],
                              capture_output=True, text=True, cwd=here.parent)
        self.assertEqual(done.returncode, 0, done.stderr or done.stdout)


if __name__ == "__main__":
    unittest.main()
