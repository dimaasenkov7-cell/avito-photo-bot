
import os
import re
import json
import logging
import asyncio
from io import BytesIO
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup
from PIL import Image, ImageOps, ImageFilter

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

MAX_IMAGE_SIZE = 8 * 1024 * 1024


def allowed_host(url):
    host = (urlparse(url).hostname or "").lower()

    return (
        host == "avito.ru"
        or host.endswith(".avito.ru")
        or host == "avito.st"
        or host.endswith(".avito.st")
    )


def extract_images(data):
    result = []

    if isinstance(data, dict):
        for key, value in data.items():
            if key.lower() in ("image", "images"):
                result.extend(extract_images(value))
            elif isinstance(value, (dict, list)):
                result.extend(extract_images(value))

    elif isinstance(data, list):
        for item in data:
            result.extend(extract_images(item))

    elif isinstance(data, str):
        if data.startswith("https://"):
            result.append(data)

    return result


def get_avito_images(url):
    if not allowed_host(url):
        return []

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=30
    )

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    images = []

    for tag in soup.find_all("meta"):
        if tag.get("property") == "og:image":
            images.append(tag.get("content", ""))

        elif tag.get("name") == "twitter:image":
            images.append(tag.get("content", ""))

    for script in soup.find_all(
        "script",
        type="application/ld+json"
    ):
        try:
            data = json.loads(
                script.string or script.get_text()
            )
            images.extend(extract_images(data))

        except (json.JSONDecodeError, TypeError):
            continue

    result = []

    for image_url in images:
        if not isinstance(image_url, str):
            continue

        image_url = image_url.strip()

        if image_url.startswith("//"):
            image_url = "https:" + image_url

        if not allowed_host(image_url):
            continue

        if image_url not in result:
            result.append(image_url)

    return result[:20]


def download_image(url):
    if not allowed_host(url):
        return None

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=30,
        stream=True
    )

    response.raise_for_status()

    if not allowed_host(response.url):
        return None

    content_type = response.headers.get(
        "Content-Type", ""
    )

    if not content_type.startswith("image/"):
        return None

    data = response.raw.read(MAX_IMAGE_SIZE + 1)

    if len(data) > MAX_IMAGE_SIZE:
        return None

    return data


def is_black_border(image, horizontal, position):
    width, height = image.size

    if horizontal:
        points = [
            image.getpixel((x, position))
            for x in range(0, width, max(1, width // 100))
        ]
    else:
        points = [
            image.getpixel((position, y))
            for y in range(0, height, max(1, height // 100))
        ]

    brightness = [
        sum(pixel[:3]) / 3
        for pixel in points
    ]

    dark = sum(
        value < 18 for value in brightness
    )

    return (
        dark / len(brightness) > 0.98
        and max(brightness) < 30
    )


def remove_black_borders(image):
    image = image.convert("RGB")
    width, height = image.size

    top = 0
    bottom = height - 1
    left = 0
    right = width - 1

    # Убираем только очевидные чёрные поля.
    while top < height * 0.15:
        if not is_black_border(image, True, top):
            break
        top += 1

    while bottom > height * 0.85:
        if not is_black_border(image, True, bottom):
            break
        bottom -= 1

    while left < width * 0.15:
        if not is_black_border(image, False, left):
            break
        left += 1

    while right > width * 0.85:
        if not is_black_border(image, False, right):
            break
        right -= 1

    if right <= left or bottom <= top:
        return image

    return image.crop(
        (left, top, right + 1, bottom + 1)
    )


def process_image(data):
    image = Image.open(BytesIO(data))

    image = ImageOps.exif_transpose(image)
    image = image.convert("RGB")

    # Убираем чёрные поля, если они есть.
    image = remove_black_borders(image)

    # Итоговый формат 4:5.
    target_width = 1200
    target_height = 1500

    target_size = (
        target_width,
        target_height
    )

    # Создаём фон из самой фотографии.
    background = ImageOps.fit(
        image,
        target_size,
        method=Image.Resampling.LANCZOS
    )

    background = background.filter(
        ImageFilter.GaussianBlur(radius=35)
    )

    # Весь товар остаётся внутри фотографии.
    foreground = ImageOps.contain(
        image,
        target_size,
        method=Image.Resampling.LANCZOS
    )

    # Размещаем товар по центру.
    x = (target_width - foreground.width) // 2
    y = (target_height - foreground.height) // 2

    background.paste(
        foreground,
        (x, y)
    )

    output = BytesIO()

    background.save(
        output,
        format="JPEG",
        quality=95,
        optimize=True
    )

    output.seek(0)
    output.name = "avito_photo.jpg"

    return output


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я Avito Photo Bot 📸\n\n"
        "Отправь ссылку на объявление Авито "
        "или фотографию для обработки.\n\n"
        "Я подготовлю фотографии в формате 4:5."
    )


async def handle_photo(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    message = await update.message.reply_text(
        "📸 Обрабатываю фотографию..."
    )

    try:
        file = await context.bot.get_file(
            update.message.photo[-1].file_id
        )

        data = await file.download_as_bytearray()

        result = await asyncio.to_thread(
            process_image,
            bytes(data)
        )

        await update.message.reply_photo(
            photo=result,
            caption="✅ Фотография обработана!"
        )

        await message.delete()

    except Exception:
        logger.exception("Ошибка обработки фото")

        await message.edit_text(
            "❌ Не удалось обработать фотографию."
        )


async def handle_text(
    update: Update,
    context: ContextTypes.DEFAULT_TYPE
):
    match = AVITO_PATTERN.search(
        update.message.text or ""
    )

    if not match:
        await update.message.reply_text(
            "Отправь ссылку на объявление Авито "
            "или фотографию."
        )
        return

    url = match.group(0).rstrip(".,!?)")

    if not allowed_host(url):
        await update.message.reply_text(
            "❌ Некорректная ссылка."
        )
        return

    message = await update.message.reply_text(
        "🔍 Ищу фотографии объявления..."
    )

    try:
        images = await asyncio.to_thread(
            get_avito_images,
            url
        )

        if not images:
            await message.edit_text(
                "Не удалось найти фотографии.\n\n"
                "Возможно, Авито ограничило доступ "
                "или фотографии загружаются динамически."
            )
            return

        await message.edit_text(
            f"✅ Найдено фотографий: {len(images)}.\n"
            "Начинаю обработку..."
        )

        sent = 0

        for index, image_url in enumerate(images, start=1):
            try:
                data = await asyncio.to_thread(
                    download_image,
                    image_url
                )

                if not data:
                    continue

                result = await asyncio.to_thread(
                    process_image,
                    data
                )

                await update.message.reply_photo(
                    photo=result,
                    caption=f"📸 Фото {index}"
                )

                sent += 1

            except Exception:
                logger.exception(
                    "Ошибка обработки фото %s",
                    index
                )

        await message.edit_text(
            "🏁 Обработка завершена!\n\n"
            f"Найдено: {len(images)}\n"
            f"Отправлено: {sent}"
        )

    except requests.RequestException as error:
        logger.exception("Ошибка запроса Авито")

        await message.edit_text(
            "❌ Авито не разрешило открыть страницу.\n"
            "Возможно, ограничение 429.\n"
            f"{str(error)[:300]}"
        )

    except Exception:
        logger.exception("Неизвестная ошибка")

        await message.edit_text(
            "❌ Ошибка при обработке объявления."
        )


def main():
    if not TOKEN:
        raise RuntimeError(
            "Не задан BOT_TOKEN"
        )

    app = (
        Application.builder()
        .token(TOKEN)
        .build()
    )

    app.add_handler(
        CommandHandler("start", start)
    )

    app.add_handler(
        MessageHandler(
            filters.PHOTO,
            handle_photo
        )
    )

    app.add_handler(
        MessageHandler(
            filters.TEXT & ~filters.COMMAND,
            handle_text
        )
    )

    print("Avito Photo Bot запущен!")

    app.run_polling()


if __name__ == "__main__":
    main()


