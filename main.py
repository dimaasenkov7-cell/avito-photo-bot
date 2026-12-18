
import os
import re
import json
import logging
from io import BytesIO
from urllib.parse import urlparse

import requests
from PIL import Image, ImageOps, ImageStat
from telegram import Update, InputMediaPhoto
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(level=logging.INFO)
TOKEN = os.getenv("BOT_TOKEN")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1"
}


def is_avito_url(url):
    host = (urlparse(url).hostname or "").lower()
    return host == "avito.ru" or host.endswith(".avito.ru")


def get_image_urls(page_url):
    response = requests.get(
        page_url,
        headers=HEADERS,
        timeout=20
    )

    if response.status_code == 429:
        raise Exception("Авито временно ограничило запросы (ошибка 429).")

    response.raise_for_status()
    html = response.text

    urls = []

    # Open Graph и Twitter
    soup = __import__("bs4").BeautifulSoup(html, "html.parser")

    for tag in soup.find_all("meta"):
        if tag.get("property") == "og:image" or tag.get("name") == "twitter:image":
            value = tag.get("content")
            if value:
                urls.append(value)

    # JSON-LD
    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text())
            collect_json_images(data, urls)
        except Exception:
            pass

    # Дополнительный поиск ссылок на изображения в коде страницы
    matches = re.findall(
        r'https?://[^"\'\s<>]+?\.(?:jpg|jpeg|png|webp)(?:\?[^"\'\s<>]*)?',
        html,
        re.IGNORECASE
    )
    urls.extend(matches)

    result = []
    seen = set()

    for url in urls:
        url = url.replace("\\u002F", "/").replace("\\/", "/")
        if url.startswith("//"):
            url = "https:" + url

        if url.startswith("https://") and url not in seen:
            seen.add(url)
            result.append(url)

    return result[:20]


def collect_json_images(data, result):
    if isinstance(data, dict):
        image = data.get("image")

        if isinstance(image, str):
            result.append(image)
        elif isinstance(image, list):
            result.extend(x for x in image if isinstance(x, str))

        for value in data.values():
            collect_json_images(value, result)

    elif isinstance(data, list):
        for item in data:
            collect_json_images(item, result)


def download_image(url):
    host = (urlparse(url).hostname or "").lower()

    if not url.startswith("https://") or not host:
        return None

    response = requests.get(
        url,
        headers=HEADERS,
        timeout=20,
        stream=True
    )

    response.raise_for_status()

    content_type = response.headers.get("Content-Type", "")
    if not content_type.startswith("image/"):
        return None

    data = response.content

    if len(data) > 10 * 1024 * 1024:
        return None

    return data


def find_photo_area(image):
    """
    Ищет большую область фотографии на скриншоте,
    отсекая чёрные полосы и элементы интерфейса.
    """
    image = image.convert("RGB")
    width, height = image.size

    # Анализируем среднюю яркость и контраст каждой строки
    row_values = []

    for y in range(height):
        sample = image.crop((0, y, width, y + 1)).resize((80, 1))
        stat = ImageStat.Stat(sample)
        brightness = sum(stat.mean) / 3
        contrast = sum(stat.stddev) / 3

        row_values.append(brightness > 22 and contrast > 9)

    # Находим самые длинные непрерывные участки
    segments = []
    start = None

    for y, active in enumerate(row_values):
        if active and start is None:
            start = y
        elif not active and start is not None:
            if y - start > height * 0.12:
                segments.append((start, y))
            start = None

    if start is not None and height - start > height * 0.12:
        segments.append((start, height))

    if not segments:
        return image

    top, bottom = max(segments, key=lambda x: x[1] - x[0])

    # Не обрезаем слишком маленькие участки
    if bottom - top < height * 0.25:
        return image

    return image.crop((0, top, width, bottom))


def process_image(data):
    image = Image.open(BytesIO(data))
    image = ImageOps.exif_transpose(image).convert("RGB")

    # Если это скриншот телефона — выделяем фотографию
    image = find_photo_area(image)

    width, height = image.size

    # Небольшая обрезка краёв, где обычно находится водяной знак
    # Товар при этом должен оставаться целиком в кадре.
    crop_right = int(width * 0.015)
    crop_bottom = int(height * 0.015)

    if width - crop_right > 100 and height - crop_bottom > 100:
        image = image.crop((
            0,
            0,
            width - crop_right,
            height - crop_bottom
        ))

    output = BytesIO()
    image.save(output, format="JPEG", quality=95, optimize=True)
    output.seek(0)

    return output


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Пришли ссылку на объявление Авито или скриншот с фотографией."
    )


async def send_processed(update, data):
    processed = process_image(data)
    await update.message.reply_photo(photo=processed)


async def handle_photo(update: Update, context: ContextTypes.DEFAULT_TYPE):
    try:
        photo = update.message.photo[-1]
        file = await context.bot.get_file(photo.file_id)

        buffer = BytesIO()
        await file.download_to_memory(buffer)

        await send_processed(update, buffer.getvalue())

    except Exception as error:
        logging.exception(error)
        await update.message.reply_text("Не получилось обработать фотографию.")


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""

    match = re.search(r"https?://\S+", text)

    if not match:
        await update.message.reply_text(
            "Пришли ссылку на объявление Авито."
        )
        return

    url = match.group(0).rstrip(".,!?)")

    if not is_avito_url(url):
        await update.message.reply_text("Это не ссылка на Авито.")
        return

    await update.message.reply_text("Ищу фотографии объявления...")

    try:
        urls = get_image_urls(url)

        if not urls:
            await update.message.reply_text(
                "Не удалось найти фотографии на странице Авито."
            )
            return

        sent = 0

        for image_url in urls:
            try:
                data = download_image(image_url)

                if not data:
                    continue

                processed = process_image(data)

                await update.message.reply_photo(photo=processed)
                sent += 1

            except Exception:
                logging.exception("Ошибка загрузки фотографии")

        if sent == 0:
            await update.message.reply_text(
                "Авито не позволило получить фотографии. "
                "Попробуй позже или отправь скриншот."
            )
        else:
            await update.message.reply_text(
                f"Готово! Обработано фотографий: {sent}"
            )

    except Exception as error:
        logging.exception(error)
        await update.message.reply_text(str(error))


def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN в Railway Variables")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text)
    )

    app.run_polling()


if __name__ == "__main__":
    main()
