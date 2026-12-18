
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

BOT_TOKEN = os.getenv("BOT_TOKEN")

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(message)s"
)

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/131.0.0.0 Safari/537.36",
    "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,*/*;q=0.8",
    "Accept-Language": "ru-RU,ru;q=0.9,en-US;q=0.8",
}


def is_avito_url(url):
    try:
        host = (urlparse(url).hostname or "").lower()
        return host == "avito.ru" or host.endswith(".avito.ru")
    except Exception:
        return False


def is_avito_image(url):
    try:
        host = (urlparse(url).hostname or "").lower()
        return (
            host.endswith(".avito.st")
            or host == "avito.st"
            or host.endswith(".avito.ru")
            or host == "avito.ru"
        )
    except Exception:
        return False


def add_image(result, url):
    if not isinstance(url, str):
        return

    url = url.strip().replace("\\u002F", "/").replace("\\/", "/")

    if url.startswith("//"):
        url = "https:" + url

    if not url.startswith("https://"):
        return

    if not is_avito_image(url):
        return

    if url not in result:
        result.append(url)


def extract_json_images(data, result):
    """
    Ищем изображения только в структурированных данных объявления.
    Не сканируем обычные теги img: там часто находятся рекомендации.
    """
    if isinstance(data, dict):
        for key, value in data.items():
            key_lower = str(key).lower()

            if key_lower in (
                "image",
                "images",
                "imageurl",
                "image_url",
                "src",
                "url",
            ):
                if isinstance(value, str):
                    add_image(result, value)

                elif isinstance(value, list):
                    for item in value:
                        if isinstance(item, str):
                            add_image(result, item)
                        elif isinstance(item, dict):
                            for subkey in ("url", "src", "image", "imageUrl"):
                                if subkey in item:
                                    add_image(result, item[subkey])

                elif isinstance(value, dict):
                    for subkey in ("url", "src", "image", "imageUrl"):
                        if subkey in value:
                            add_image(result, value[subkey])

            extract_json_images(value, result)

    elif isinstance(data, list):
        for item in data:
            extract_json_images(item, result)


def get_avito_images(url):
    response = requests.get(
        url,
        headers=HEADERS,
        timeout=25,
        allow_redirects=True
    )

    if response.status_code == 429:
        raise Exception(
            "Авито временно ограничило запросы (HTTP 429). "
            "Попробуй позже."
        )

    response.raise_for_status()

    soup = BeautifulSoup(response.text, "html.parser")
    result = []

    # 1. Структурированные данные JSON-LD
    for script in soup.find_all(
        "script",
        attrs={"type": "application/ld+json"}
    ):
        try:
            data = json.loads(script.string or script.get_text())
            extract_json_images(data, result)
        except Exception:
            continue

    # 2. Данные страницы, содержащие JSON
    for script in soup.find_all("script"):
        content = script.string or script.get_text()

        if not content or len(content) > 5_000_000:
            continue

        # Ищем только JSON-объекты с данными изображения.
        # Обычные HTML-картинки и ссылки рекомендаций не собираем.
        try:
            match = re.search(
                r'<escape>(?:window\\.__initialData__|window\\.__PRELOADED_STATE__|window\\.__data__)\s*=\s*(\{.*?\});?</escape>',
                content,
                re.DOTALL
            )
            if match:
                data = json.loads(match.group(1))
                extract_json_images(data, result)
        except Exception:
            continue

    # 3. Open Graph — только как запасной вариант,
    # если структурированные данные не дали фотографий.
    if not result:
        tag = soup.find("meta", property="og:image")
        if tag:
            add_image(result, tag.get("content", ""))

    # Убираем дубликаты и ограничиваем число изображений
    return result[:20]


def download_image(url):
    if not is_avito_image(url):
        return None

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=20
    )

    response.raise_for_status()

    content_type = response.headers.get("Content-Type", "")
    if not content_type.startswith("image/"):
        return None

    if len(response.content) > 10 * 1024 * 1024:
        return None

    return response.content


def remove_black_borders(image):
    image = ImageOps.exif_transpose(image).convert("RGB")
    width, height = image.size

    pixels = image.load()

    top = 0
    bottom = height - 1
    left = 0
    right = width - 1

    def dark_row(y):
        step = max(1, width // 100)
        count = 0
        total = 0
        for x in range(0, width, step):
            total += 1
            r, g, b = pixels[x, y]
            if r < 25 and g < 25 and b < 25:
                count += 1
        return count / max(total, 1) > 0.98

    def dark_col(x):
        step = max(1, height // 100)
        count = 0
        total = 0
        for y in range(0, height, step):
            total += 1
            r, g, b = pixels[x, y]
            if r < 25 and g < 25 and b < 25:
                count += 1
        return count / max(total, 1) > 0.98

    while top < height // 5 and dark_row(top):
        top += 1

    while bottom > height * 4 // 5 and dark_row(bottom):
        bottom -= 1

    while left < width // 5 and dark_col(left):
        left += 1

    while right > width * 4 // 5 and dark_col(right):
        right -= 1

    if right > left and bottom > top:
        image = image.crop((left, top, right + 1, bottom + 1))

    return image


def process_image(data):
    image = Image.open(BytesIO(data))
    image = remove_black_borders(image)

    target_size = (1200, 1500)

    background = ImageOps.fit(
        image,
        target_size,
        method=Image.Resampling.LANCZOS
    ).filter(ImageFilter.GaussianBlur(28))

    foreground = ImageOps.contain(
        image,
        target_size,
        method=Image.Resampling.LANCZOS
    )

    x = (target_size[0] - foreground.width) // 2
    y = (target_size[1] - foreground.height) // 2

    background.paste(foreground, (x, y))

    output = BytesIO()
    background.save(output, format="JPEG", quality=94)
    output.seek(0)

    return output


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Отправь фотографию товара или ссылку на объявление Авито."
    )


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        photo = update.message.photo[-1]
        telegram_file = await photo.get_file()
        data = await telegram_file.download_as_bytearray()

        processed = await asyncio.to_thread(process_image, bytes(data))

        await update.message.reply_photo(
            photo=processed,
            caption="Фото обработано!"
        )

    except Exception:
        logging.exception("Ошибка обработки фото")
        await update.message.reply_text("Не получилось обработать фотографию.")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""

    match = re.search(
        r"https?://(?:www\.)?avito\.ru/[^\s]+",
        text
    )

    if not match:
        await update.message.reply_text(
            "Отправь фотографию или ссылку на объявление Авито."
        )
        return

    url = match.group(0).rstrip(".,!?)")

    if not is_avito_url(url):
        await update.message.reply_text("Это не ссылка Авито.")
        return

    status = await update.message.reply_text(
        "Ищу фотографии объявления..."
    )

    try:
        images = await asyncio.to_thread(get_avito_images, url)

        if not images:
            await status.edit_text(
                "Не удалось найти фотографии самого объявления. "
                "Авито могло не передать данные галереи."
            )
            return

        sent = 0

        for image_url in images:
            try:
                data = await asyncio.to_thread(download_image, image_url)

                if not data:
                    continue

                processed = await asyncio.to_thread(process_image, data)

                await update.message.reply_photo(photo=processed)
                sent += 1

            except Exception:
                logging.exception("Не удалось загрузить изображение")

        await status.edit_text(
            f"Готово! Обработано фотографий: {sent} из {len(images)}."
            if sent
            else "Фотографии найдены, но скачать их не удалось."
        )

    except Exception as error:
        logging.exception("Ошибка получения фотографий")
        await status.edit_text(
            f"Не удалось получить фотографии: {error}"
        )


def main():
    if not BOT_TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в переменных Railway")

    app = Application.builder().token(BOT_TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text)
    )

    logging.info("Бот запущен")
    app.run_polling()


if __name__ == "__main__":
    main()
