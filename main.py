import os
import re
import json
import logging
import asyncio
from io import BytesIO
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup

from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

TOKEN = os.getenv("BOT_TOKEN")

AVITO_PATTERN = re.compile(
    r"https?://(?:www\.)?avito\.ru/[^\s]+",
    re.IGNORECASE
)

HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) "
        "AppleWebKit/605.1.15 (KHTML, like Gecko) Version/17.0 "
        "Mobile/15E148 Safari/604.1"
    ),
    "Accept-Language": "ru-RU,ru;q=0.9",
}


def is_avito_url(url):
    host = (urlparse(url).hostname or "").lower()
    return host == "avito.ru" or host.endswith(".avito.ru")


def extract_images(data):
    images = []

    if isinstance(data, str):
        images.append(data)

    elif isinstance(data, list):
        for item in data:
            images.extend(extract_images(item))

    elif isinstance(data, dict):
        for key, value in data.items():
            if key.lower() == "image":
                images.extend(extract_images(value))
            elif isinstance(value, (dict, list)):
                images.extend(extract_images(value))

    return images


def get_avito_images(url):
    if not is_avito_url(url):
        return []

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=25
    )
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    images = []

    # Ищем фотографии в метатегах
    for tag in soup.find_all("meta"):
        if tag.get("property") == "og:image":
            images.append(tag.get("content", ""))

        if tag.get("name") == "twitter:image":
            images.append(tag.get("content", ""))

    # Ищем фотографии в JSON-LD
    for script in soup.find_all(
        "script",
        type="application/ld+json"
    ):
        try:
            data = json.loads(script.string or script.get_text())
            images.extend(extract_images(data))
        except (json.JSONDecodeError, TypeError):
            continue

    # Очищаем и проверяем ссылки
    result = []

    for image_url in images:
        if not isinstance(image_url, str):
            continue

        image_url = image_url.strip()

        if image_url.startswith("//"):
            image_url = "https:" + image_url

        parsed = urlparse(image_url)
        host = (parsed.hostname or "").lower()

        allowed = (
            host == "avito.ru"
            or host.endswith(".avito.ru")
            or host == "avito.st"
            or host.endswith(".avito.st")
        )

        if parsed.scheme != "https" or not allowed:
            continue

        if image_url not in result:
            result.append(image_url)

    return result[:10]


def download_image(url):
    response = requests.get(
        url,
        headers=HEADERS,
        timeout=20,
        stream=True
    )
    response.raise_for_status()

    final_host = (urlparse(response.url).hostname or "").lower()

    if not (
        final_host == "avito.ru"
        or final_host.endswith(".avito.ru")
        or final_host == "avito.st"
        or final_host.endswith(".avito.st")
    ):
        return None

    content_type = response.headers.get("Content-Type", "")

    if not content_type.startswith("image/"):
        return None

    data = response.raw.read(8 * 1024 * 1024 + 1)

    if len(data) > 8 * 1024 * 1024:
        return None

    return data


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я Avito Photo Bot 📸\n\n"
        "Отправляй фотографии для обработки "
        "или ссылку на объявление Авито."
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Фотография получена! 📸\n"
        "Обработку фотографий добавим следующим этапом."
    )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text
    match = AVITO_PATTERN.search(text)

    if not match:
        await update.message.reply_text(
            "Отправь ссылку на объявление Авито "
            "или фотографию."
        )
        return

    url = match.group(0).rstrip(".,!?)")

    if not is_avito_url(url):
        await update.message.reply_text("Это не ссылка на Авито.")
        return

    message = await update.message.reply_text(
        "🔍 Получил ссылку!\n"
        "Ищу фотографии в объявлении..."
    )

    try:
        images = await asyncio.to_thread(get_avito_images, url)

        if not images:
            await message.edit_text(
                "Не удалось найти фотографии.\n\n"
                "Возможно, Авито ограничило автоматический доступ "
                "к странице или фотографии загружаются динамически."
            )
            return

        await message.edit_text(
            f"✅ Нашёл фотографий: {len(images)}.\n"
            "Скачиваю..."
        )

        sent = 0

        for image_url in images:
            try:
                data = await asyncio.to_thread(
                    download_image,
                    image_url
                )

                if not data:
                    continue

                photo = BytesIO(data)
                photo.name = "avito_photo.jpg"

                await update.message.reply_photo(
                    photo=photo
                )

                sent += 1

            except Exception:
                logger.exception("Ошибка скачивания фотографии")

        await message.edit_text(
            f"Готово! 📸\n"
            f"Найдено: {len(images)}\n"
            f"Отправлено: {sent}"
        )

    except requests.RequestException:
        logger.exception("Ошибка получения объявления")

        await message.edit_text(
            "❌ Не удалось открыть объявление Авито.\n"
            "Возможно, сайт ограничил запросы бота."
        )

    except Exception:
        logger.exception("Неизвестная ошибка")

        await message.edit_text(
            "Произошла ошибка при обработке ссылки."
        )


def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_text
        )
    )

    print("Бот запущен!")
    app.run_polling()


if __name__ == "__main__":
    main()
