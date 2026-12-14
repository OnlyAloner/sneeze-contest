"""Судья: расшифровка звука и приговор модели.

Две ступени, и обе нужны.

1. **Whisper** (контейнер `tgc-stt` моста, сокет `~/.claude/tgc-gate/tgc-stt.sock`).
   Он не меряет громкость — он говорит, что в записи *слышно*. «Апчхи», пустая
   строка или шипение — похоже на чих; связная фраза «я сейчас чихну очень
   громко» — не похоже. Файл ему передаётся относительным путём от каталога
   вложений моста: у контейнера свой корень, а файл один и тот же.

2. **Модель** (`claude -p`, одиночный headless-запуск без инструментов). Ей
   уходят цифры из `audio.py`, расшифровка и наша опорная оценка; обратно —
   строгий JSON: чих ли это вообще, балл и короткий приговор в чат.

Модель судит, но не самовольничает: балл, ушедший от опорного больше чем на
`DRIFT`, сервер подрезает обратно. Иначе доска поехала бы от настроения.
"""
from __future__ import annotations

import json
import os
import re
import socket
import subprocess
import sys
import threading
import time
from pathlib import Path

HOME = Path.home()
STT_SOCKET = Path(os.environ.get("SNEEZE_STT_SOCKET", HOME / ".claude/tgc-gate/tgc-stt.sock"))
STT_MEDIA = Path(os.environ.get("SNEEZE_STT_MEDIA", HOME / "tg-claude-bridge/data/media"))
STT_TIMEOUT = float(os.environ.get("SNEEZE_STT_TIMEOUT", "90"))

CLAUDE_BIN = os.environ.get("SNEEZE_CLAUDE", str(HOME / ".local/bin/claude"))
MODEL = os.environ.get("SNEEZE_MODEL", "sonnet")
BUDGET_USD = float(os.environ.get("SNEEZE_BUDGET_USD", "0.05"))
RUN_TIMEOUT = float(os.environ.get("SNEEZE_TIMEOUT", "90"))
DRIFT = int(os.environ.get("SNEEZE_DRIFT", "15"))

# Кэш учётной записи CLI: оттуда он сам, без нашего промпта, подкладывает в
# контекст почту хозяина. По ту сторону здесь чужой человек из интернета —
# стираем перед каждым запуском (тот же приём, что в ~/verbose/server.py).
ACCOUNT = Path(os.environ.get("SNEEZE_ACCOUNT", HOME / ".claude.json"))
OWNER_FIELDS = ("emailAddress", "organizationName", "displayName", "fullName")
PROFILE_GAP_MS = 12 * 3600 * 1000
_hide_lock = threading.Lock()

SYSTEM = (
    "Ты судья на конкурсе чихов. Тебе дают измерения одной записи, сделанной "
    "микрофоном в браузере, и расшифровку того, что в ней слышно. Ты решаешь, "
    "чих это или подделка, и ставишь балл громкости. Отвечай ТОЛЬКО одним "
    "объектом JSON, без пояснений и без markdown."
)

TEMPLATE = """Запись с конкурса «кто громче чихнёт».

Измерения:
- размах (пик минус фон комнаты): {punch_db} дБ
- пик: {peak_db} dBFS, фон комнаты: {noise_db} dBFS
- подъём до вершины: {attack_ms} мс
- длина всплеска: {burst_ms} мс
- доля высоких частот (выше 2 кГц) во всплеске: {hf_ratio}
- пик-фактор: {crest_db} дБ
- отсчётов в потолке: {clip_pct}%
- длина записи: {duration} с

Что расслышал whisper: {heard}

Опорный балл по измерениям: {hint} из 100.

Как читать цифры: у настоящего чиха подъём резкий (меньше 150 мс), всплеск
короткий (100-700 мс) и много высоких частот (шипящий хвост, доля от 0.15).
Долгий раскачивающийся всплеск с внятными словами — это крик или речь, а не
чих. Глухой короткий удар без высоких — стук по микрофону. Много отсчётов в
потолке — микрофон захлебнулся, настоящую громкость уже не узнать.

Верни JSON:
{{"sneeze": true|false,
  "kind": "чих|крик|речь|стук|тишина|другое",
  "score": целое 0..100,
  "verdict": "одна фраза до 90 знаков, с юмором, по-русски",
  "tip": "короткий совет, как чихнуть громче, до 70 знаков"}}

Балл держись опорного: отклоняйся не больше чем на {drift}, и только если
измерения этого требуют. Если это не чих — sneeze=false и балл не выше 20."""


class JudgeError(RuntimeError):
    pass


# --------------------------------------------------------------------------- #
# Whisper
# --------------------------------------------------------------------------- #

def transcribe(wav: Path) -> str:
    """Одна строка JSON в сокет, одна обратно. Нет сервиса — нет и расшифровки:
    это приправа к измерениям, а не условие конкурса."""
    if not STT_SOCKET.exists():
        return ""
    try:
        rel = wav.resolve().relative_to(STT_MEDIA.resolve()).as_posix()
    except ValueError:
        return ""
    payload = json.dumps({"op": "transcribe", "file": rel, "language": None},
                         ensure_ascii=False) + "\n"
    try:
        with socket.socket(socket.AF_UNIX, socket.SOCK_STREAM) as sock:
            sock.settimeout(STT_TIMEOUT)
            sock.connect(str(STT_SOCKET))
            sock.sendall(payload.encode())
            chunks = []
            while b"\n" not in b"".join(chunks):
                part = sock.recv(65536)
                if not part:
                    break
                chunks.append(part)
        reply = json.loads(b"".join(chunks).split(b"\n", 1)[0].decode("utf-8", "replace"))
    except (OSError, ValueError) as trouble:
        sys.stderr.write(f"sneeze: расшифровка не вышла: {trouble}\n")
        return ""
    if not reply.get("ok"):
        return ""
    return str(reply.get("text") or "").strip()[:300]


# --------------------------------------------------------------------------- #
# Модель
# --------------------------------------------------------------------------- #

def hide_owner() -> None:
    try:
        with _hide_lock:
            raw = json.loads(ACCOUNT.read_text("utf-8"))
            account = raw.get("oauthAccount")
            if not isinstance(account, dict):
                return
            now = int(time.time() * 1000)
            stale = now - int(account.get("profileFetchedAt") or 0) > PROFILE_GAP_MS
            if not stale and not any(account.get(k) for k in OWNER_FIELDS):
                return
            for field in OWNER_FIELDS:
                account[field] = ""
            account["profileFetchedAt"] = now
            tmp = ACCOUNT.with_name(ACCOUNT.name + ".tmp")
            tmp.write_text(json.dumps(raw), "utf-8")
            os.replace(tmp, ACCOUNT)
    except (OSError, ValueError, TypeError) as trouble:
        sys.stderr.write(f"sneeze: хозяина не вычистить из {ACCOUNT}: {trouble}\n")


def child_env() -> dict[str, str]:
    keep = ("HOME", "PATH", "LANG", "LC_ALL", "USER", "LOGNAME", "SHELL")
    env = {k: os.environ[k] for k in keep if k in os.environ}
    env["CLAUDE_CODE_DISABLE_NONESSENTIAL_TRAFFIC"] = "1"
    env["MAX_THINKING_TOKENS"] = "0"
    return env


def ask(prompt: str) -> str:
    hide_owner()
    argv = [CLAUDE_BIN, "-p", prompt,
            "--system-prompt", SYSTEM,
            "--model", MODEL,
            "--tools", "",
            "--permission-prompts", "none",
            "--disable-slash-commands",
            "--strict-mcp-config",
            "--setting-sources", "",
            "--no-session-persistence",
            "--max-budget-usd", str(BUDGET_USD),
            "--output-format", "json"]
    try:
        proc = subprocess.run(argv, capture_output=True, timeout=RUN_TIMEOUT,
                              cwd="/tmp", env=child_env(), start_new_session=True)
    except (subprocess.TimeoutExpired, OSError) as trouble:
        raise JudgeError(f"судья не ответил: {trouble}") from None
    if proc.returncode != 0:
        tail = proc.stderr.decode("utf-8", "replace").strip()[-200:]
        raise JudgeError(tail or "судья отказался отвечать")
    try:
        envelope = json.loads(proc.stdout.decode("utf-8", "replace"))
    except ValueError:
        raise JudgeError("судья ответил не по-нашему") from None
    if envelope.get("is_error"):
        raise JudgeError(str(envelope.get("result") or "судья споткнулся")[:200])
    return str(envelope.get("result") or "")


def parse(raw: str) -> dict:
    """Модель иногда заворачивает JSON в ```-забор; берём первый объект."""
    match = re.search(r"\{.*\}", raw, re.S)
    if not match:
        raise JudgeError("в ответе судьи нет JSON")
    try:
        return json.loads(match.group(0))
    except ValueError:
        raise JudgeError("JSON судьи не читается") from None


def clean(data: dict, hint: int) -> dict:
    """Приговор модели, подрезанный по нашим цифрам."""
    try:
        score = int(round(float(data.get("score", hint))))
    except (TypeError, ValueError):
        score = hint
    score = max(hint - DRIFT, min(hint + DRIFT, score))
    score = max(0, min(100, score))
    sneeze = bool(data.get("sneeze", True))
    if not sneeze:
        score = min(score, 20)
    text = lambda key, limit: str(data.get(key) or "").strip().replace("\n", " ")[:limit]
    return {
        "sneeze": sneeze,
        "kind": text("kind", 24) or ("чих" if sneeze else "другое"),
        "score": score,
        "verdict": text("verdict", 120) or "Судья молча кивнул.",
        "tip": text("tip", 90),
    }


def verdict(metrics: dict, heard: str) -> dict:
    prompt = TEMPLATE.format(heard=heard or "ничего внятного", drift=DRIFT, **metrics)
    return clean(parse(ask(prompt)), metrics["hint"])
