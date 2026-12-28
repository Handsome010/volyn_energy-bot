"""Telegram-бот: повідомляє про зміни графіка відключень Волиньобленерго для однієї черги."""
import io
import json
import os
import sys
import time
from datetime import datetime
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

from PIL import Image

TOKEN = os.environ.get("BOT_TOKEN", "")
CHAT_ID = os.environ.get("CHAT_ID", "")
QUEUE = os.environ.get("QUEUE", "4.1")
INTERVAL = int(os.environ.get("INTERVAL", "600"))  # секунди між перевірками

API = "https://api-voe-poweron.inneti.net"
KYIV = ZoneInfo("Europe/Kyiv")
STATE_FILE = Path(__file__).with_name("state.json")
QUEUES = [f"{g}.{s}" for g in range(1, 7) for s in (1, 2)]

# Розмітка картинки 1750x2250: дві таблиці (00-12 та 12-24), 12 рядків, 24 клітинки по 30 хв
SIZE = (1750, 2250)
TABLE_TOP = (419, 1309)
ROW_H, COL_W, COL_X0 = 60, 65, 175
ON, OFF = (185, 200, 215), (68, 110, 155)


def http_get(url):
    req = Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/ld+json, image/png, */*"})
    with urlopen(req, timeout=30) as r:
        return r.read()


def close(a, b):
    return all(abs(x - y) <= 24 for x, y in zip(a, b))


def parse(png, queue):
    """Повертає список інтервалів без світла, напр. ['08:00-11:30']."""
    im = Image.open(io.BytesIO(png)).convert("RGB")
    if im.size != SIZE:
        raise ValueError(f"інший розмір картинки: {im.size}")
    row = QUEUES.index(queue)
    slots = []
    for top in TABLE_TOP:
        y = top + row * ROW_H + ROW_H // 2
        for col in range(24):
            color = im.getpixel((COL_X0 + col * COL_W + COL_W // 2, y))
            if close(color, OFF):
                slots.append(True)
            elif close(color, ON):
                slots.append(False)
            else:
                raise ValueError(f"невідомий колір клітинки: {color}")

    fmt = lambda i: f"{i // 2:02d}:{i % 2 * 30:02d}"
    result, start = [], None
    for i, off in enumerate(slots + [False]):
        if off and start is None:
            start = i
        elif not off and start is not None:
            result.append(f"{fmt(start)}-{fmt(i)}")
            start = None
    return result


def latest_images():
    """{дата графіка: шлях до найсвіжішої картинки} для сьогодні й наступних днів."""
    data = json.loads(http_get(f"{API}/api/archive_gpv_graphs?page=1"))
    today = datetime.now(KYIV).date().isoformat()
    best = {}
    for rec in data["hydra:member"]:
        day = (rec.get("dateGraph") or "")[:10]
        img = rec.get("imageUrl") or {}
        path = img.get("contentUrl")
        if day < today or not path:
            continue
        key = (img.get("uploadTimestamp") or rec.get("dateCreate") or "", rec.get("id") or 0)
        if day not in best or key > best[day][0]:
            best[day] = (key, path)
    return {day: path for day, (_, path) in sorted(best.items())}


def send(text):
    """Надсилає в усі чати з CHAT_ID (кілька ID через кому)."""
    ids = [c.strip() for c in CHAT_ID.split(",") if c.strip()]
    errors = []
    for number, chat_id in enumerate(ids, 1):
        body = urlencode({"chat_id": chat_id, "text": text}).encode()
        try:
            with urlopen(f"https://api.telegram.org/bot{TOKEN}/sendMessage", data=body, timeout=30) as r:
                r.read()
        except OSError as e:  # один недоступний чат не блокує інші
            errors.append(e)
            print(f"Не вдалося надіслати в чат №{number}: {e}", flush=True)
    if len(errors) == len(ids):
        raise RuntimeError(f"повідомлення не доставлено в жоден чат: {errors}")


def message(day, intervals, changed):
    date = datetime.fromisoformat(day).strftime("%d.%m")
    title = "🔄 Графік змінено" if changed else "⚡ Графік"
    text = "\n".join(f"🔴 {i}" for i in intervals) if intervals else "🟢 Відключень не заплановано"
    return f"{title} на {date}, черга {QUEUE}\n\n{text}"


def check(state):
    for day, path in latest_images().items():
        old = state.get(day, {})
        if old.get("path") == path:
            continue  # картинка та сама
        try:
            intervals = parse(http_get(API + path), QUEUE)
        except ValueError as e:
            send(f"⚠️ Не вдалося розпізнати графік на {day} ({e}). Перевірте вручну:\n{API}{path}")
            state[day] = {**old, "path": path}
        else:
            # пишемо лише якщо змінилася саме наша черга
            if old.get("intervals") != intervals:
                send(message(day, intervals, "intervals" in old))
            state[day] = {"path": path, "intervals": intervals}
        STATE_FILE.write_text(json.dumps(state), encoding="utf-8")


def main():
    if not TOKEN or not CHAT_ID:
        raise SystemExit("Задайте змінні BOT_TOKEN та CHAT_ID")
    if QUEUE not in QUEUES:
        raise SystemExit(f"Невідома черга: {QUEUE}")
    state = json.loads(STATE_FILE.read_text(encoding="utf-8")) if STATE_FILE.exists() else {}
    if "--once" in sys.argv:  # одна перевірка (для GitHub Actions)
        check(state)
        return
    print(f"Бот запущено, черга {QUEUE}", flush=True)
    while True:
        try:
            check(state)
        except Exception as e:  # мережа чи API тимчасово недоступні
            print(datetime.now(KYIV).strftime("%d.%m %H:%M"), "помилка:", e, flush=True)
        time.sleep(INTERVAL)


if __name__ == "__main__":
    main()
