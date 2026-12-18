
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
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0 Safari/537.36",
    "Accept-Language": "ru-RU,ru;q=0.9",
}


def get_images(url):
    response = requests.get(url, headers=HEADERS, timeout=25)
    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    images = []

    for tag in soup.find_all("meta"):
        if tag.get("property") == "og:image":
            images.append(tag.get("content", ""))

        elif tag.get("name") == "twitter:image":
            images.append(tag.get("content", ""))

    for script in soup.find_all(
        "script", type="application/ld+json"
    ):
        try:
            data = json.loads(script.string or script.get_text())

            def scan(obj):
                if isinstance(obj, dict):
                    for key, value in obj.items():
                        if key.lower() == "image":
                            if isinstance(value, str):
                                images.append(value)
                            else:
                                scan(value)
                        elif isinstance(value, (dict, list)):
                            scan(value)

                elif isinstance(obj, list):
                    for item in obj:
                        scan(item)

            scan(data)

        except Exception:
            continue

    result = []

    for image in images:
        if not isinstance(image, str):
            continue

        image = image.strip()

        if image.startswith("//"):
            image = "https:" + image

        host = (urlparse(image).hostname or "").lower()

        if (
            image.startswith("https://")
            and (
                host.endswith("avito.ru")
                or host.endswith("avito.st")
            )
            and image not in result
        ):
            result.append(image)

    return result[:10]


def download_image(url):
    response = requests.get(
        url,
        headers=HEADERS,
        timeout=20
    )

    response.raise_for_status()

    content_type = response.headers.get("Content-Type", "")

    if not content_type.startswith("image/"):
        raise ValueError(
            f"Сайт вернул не фотографию: {content_type}"
        )

    if len(response.content) > 8 * 1024 * 1024:
        raise ValueError("Фотография слишком большая")

    return response.content


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я Avito Photo Bot 📸\n\n"
        "Отправь ссылку на объявление Авито."
    )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    match = AVITO_PATTERN.search(update.message.text or "")

    if not match:
        await update.message.reply_text(
            "Отправь ссылку на объявление Авито."
        )
        return

    url = match.group(0).rstrip(".,!?)")

    message = await update.message.reply_text(
        "🔍 Ищу фотографии объявления..."
    )

    try:
        images = await asyncio.to_thread(get_images, url)

        if not images:
            await message.edit_text(
                "❌ Фотографии не найдены.\n"
                "Возможно, Авито блокирует автоматический доступ "
                "или загружает изображения динамически."
            )
            return

        sent = 0
        errors = []

        await message.edit_text(
            f"Найдено фотографий: {len(images)}.\n"
            "Начинаю скачивание..."
        )

        for image_url in images:
            try:
                data = await asyncio.to_thread(
                    download_image, image_url
                )

                photo = BytesIO(data)
                photo.name = "avito_photo.jpg"

                await update.message.reply_photo(photo=photo)
                sent += 1

            except Exception as error:
                logger.exception("Ошибка фотографии")
                errors.append(str(error)[:150])

        result = (
            f"Готово! 📸\n"
            f"Найдено: {len(images)}\n"
            f"Отправлено: {sent}"
        )

        if errors:
            result += "\n\nОшибки:\n" + "\n".join(errors[:3])

        await message.edit_text(result)

    except Exception as error:
        logger.exception("Ошибка обработки объявления")

        await message.edit_text(
            f"❌ Ошибка: {str(error)[:300]}"
        )


def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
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

