"""Чем мы меряем чих.

Громкость с микрофона — величина относительная: у одного ноутбук с усилением
на полную, у другого телефон в кармане. Поэтому главная цифра здесь не «сколько
децибел до полной шкалы», а **размах**: насколько всплеск громче той тишины, в
которой человек сидит. Комнату каждый приносит свою, и она же служит линейкой.

Считаем по кадрам в 20 мс, как это делают детекторы речи:

* `noise_db`  — нижний квартиль кадров: фон комнаты;
* `peak_db`   — самый громкий отсчёт;
* `punch_db`  — peak минус фон. Вот это и есть «громкость чиха»;
* `attack_ms` — сколько шло от фона до вершины. У чиха — мгновенно, у «ААА» —
                долго;
* `burst_ms`  — сколько держится вершина. Чих короткий, крик длинный;
* `hf_ratio`  — доля энергии выше 2 кГц: у чиха шипящий хвост, у стука — нет;
* `clip_pct`  — сколько отсчётов упёрлось в потолок. Упёрлось много — настоящую
                громкость уже не узнать, и это не в пользу автора.

`hint` — наша собственная оценка 0..100 по этим цифрам. Она нужна, чтобы у
модели-судьи была твёрдая опора и доска не поехала от настроения.
"""
from __future__ import annotations

import math
import subprocess
import sys
from pathlib import Path

import numpy as np

SR = 16000          # чиху хватает: вся его энергия ниже 8 кГц
FRAME = 320         # 20 мс
MAX_SECONDS = 20    # длиннее не слушаем даже если прислали
FLOOR = 1e-6        # чтобы логарифм не улетел на тишине


class AudioError(RuntimeError):
    pass


def decode(path: Path | str) -> np.ndarray:
    """Любой контейнер браузера -> моно 16 кГц, float в диапазоне ±1."""
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-i", str(path),
         "-map", "a:0", "-ac", "1", "-ar", str(SR),
         "-t", str(MAX_SECONDS), "-f", "s16le", "-"],
        capture_output=True)
    if proc.returncode != 0 or len(proc.stdout) < FRAME * 2:
        why = proc.stderr.decode("utf-8", "replace").strip().splitlines()
        # Подробности ffmpeg — в журнал; человеку от них никакой пользы.
        sys.stderr.write(f"sneeze: {path}: {why[-1] if why else 'пусто'}\n")
        raise AudioError("не разобрать запись")
    return np.frombuffer(proc.stdout, dtype="<i2").astype(np.float32) / 32768.0


def db(value: float) -> float:
    return round(20.0 * math.log10(max(float(value), FLOOR)), 1)


def to_wav(src: Path, dst: Path) -> None:
    """Копия для распознавания: whisper любит ровный wav."""
    proc = subprocess.run(
        ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(src),
         "-map", "a:0", "-ac", "1", "-ar", str(SR), "-t", str(MAX_SECONDS),
         str(dst)], capture_output=True)
    if proc.returncode != 0:
        raise AudioError("не пересобрать запись в wav")


def metrics(x: np.ndarray) -> dict:
    n = (len(x) // FRAME) * FRAME
    if n < FRAME * 5:                     # меньше 100 мс — это не запись
        raise AudioError("запись слишком короткая")
    frames = x[:n].reshape(-1, FRAME)
    rms = np.sqrt((frames.astype(np.float64) ** 2).mean(axis=1))
    frame_db = 20.0 * np.log10(np.maximum(rms, FLOOR))

    peak = float(np.abs(x).max())
    peak_db = db(peak)
    top = int(np.argmax(frame_db))
    top_db = float(frame_db[top])
    noise_db = float(np.percentile(frame_db, 25))
    # Фон ниже -70 dBFS — это не комната, а выключенный микрофон; такой «тишины»
    # не бывает, и размах от неё получился бы дутый.
    noise_db = max(noise_db, -70.0)
    punch = round(top_db - noise_db, 1)

    # Всплеск: непрерывный участок вокруг вершины, где громкость в пределах 10 дБ
    # от неё. Именно его длина отличает чих от крика.
    edge = top_db - 10.0
    start = top
    while start > 0 and frame_db[start - 1] >= edge:
        start -= 1
    end = top
    while end < len(frame_db) - 1 and frame_db[end + 1] >= edge:
        end += 1
    burst_ms = (end - start + 1) * 20

    # Подъём: от фона + 6 дБ до вершины.
    rise = noise_db + 6.0
    a = start
    while a > 0 and frame_db[a - 1] >= rise:
        a -= 1
    attack_ms = max(20, (top - a) * 20)

    window = x[start * FRAME:(end + 1) * FRAME]
    spectrum = np.abs(np.fft.rfft(window * np.hanning(len(window))))
    freqs = np.fft.rfftfreq(len(window), 1.0 / SR)
    energy = float((spectrum ** 2).sum()) or 1.0
    hf_ratio = round(float((spectrum[freqs >= 2000] ** 2).sum()) / energy, 3)

    clip_pct = round(100.0 * float((np.abs(x) >= 0.995).mean()), 2)
    body = float(np.sqrt((x.astype(np.float64) ** 2).mean()))

    data = {
        "duration": round(len(x) / SR, 2),
        "peak_db": peak_db,
        "noise_db": round(noise_db, 1),
        "punch_db": punch,
        "attack_ms": attack_ms,
        "burst_ms": burst_ms,
        "crest_db": round(peak_db - db(body), 1),
        "hf_ratio": hf_ratio,
        "clip_pct": clip_pct,
    }
    data["hint"] = hint(data)
    return data


def hint(m: dict) -> int:
    """Наша оценка до всякой модели: 18 дБ размаха — ноль, 52 — сотня."""
    score = 100.0 * (m["punch_db"] - 18.0) / (52.0 - 18.0)
    score = max(0.0, min(100.0, score))

    if m["attack_ms"] <= 80:                 # резкий старт — это чих
        score += 5
    elif m["attack_ms"] >= 400:              # раскачивался — это не чих
        score -= 12

    if m["burst_ms"] > 900:                  # длинный ор
        score -= 15
    elif m["burst_ms"] < 60:                 # щелчок по микрофону
        score -= 10

    if m["hf_ratio"] < 0.08:                 # глухой удар без шипения
        score -= 8

    if m["clip_pct"] > 2.0:                  # микрофон в потолке
        score = min(score, 85.0)
    if m["peak_db"] < -30.0:                 # записано совсем тихо
        score = min(score, 40.0)

    return int(max(0, min(100, round(score))))
