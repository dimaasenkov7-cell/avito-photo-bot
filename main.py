
import os
import re
import json
import base64
import logging
from io import BytesIO
from urllib.parse import urlparse

import requests
from PIL import Image, ImageOps, ImageStat
from telegram import Update
from telegram.ext import (
    Application,
    CommandHandler,
    MessageHandler,
    ContextTypes,
    filters,
)

logging.basicConfig(level=logging.INFO)

TOKEN = os.getenv("BOT_TOKEN")
OPENAI_API_KEY = os.getenv("OPENAI_API_KEY")

HEADERS = {
    "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Version/17.0 Mobile/15E148 Safari/604.1"
}


def is_avito_url(url):
    host = (urlparse(url).hostname or "").lower()
    return host == "avito.ru" or host.endswith(".avito.ru")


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


def get_image_urls(page_url):
    response = requests.get(page_url, headers=HEADERS, timeout=20)

    if response.status_code == 429:
        raise Exception("Авито временно ограничило запросы (ошибка 429).")

    response.raise_for_status()

    from bs4 import BeautifulSoup
    soup = BeautifulSoup(response.text, "html.parser")
    urls = []

    for tag in soup.find_all("meta"):
        if tag.get("property") == "og:image" or tag.get("name") == "twitter:image":
            value = tag.get("content")
            if value:
                urls.append(value)

    for script in soup.find_all("script", type="application/ld+json"):
        try:
            data = json.loads(script.string or script.get_text())
            collect_json_images(data, urls)
        except Exception:
            pass

    matches = re.findall(
        r'https?://[^"\'\s<>]+?\.(?:jpg|jpeg|png|webp)(?:\?[^"\'\s<>]*)?',
        response.text,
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


def download_image(url):
    host = (urlparse(url).hostname or "").lower()

    if not url.startswith("https://") or not host:
        return None

    response = requests.get(
        url, headers=HEADERS, timeout=20, stream=True
    )
    response.raise_for_status()

    if not response.headers.get("Content-Type", "").startswith("image/"):
        return None

    data = response.content

    if len(data) > 10 * 1024 * 1024:
        return None

    return data


def find_photo_area(image):
    image = image.convert("RGB")
    width, height = image.size
    row_values = []

    for y in range(height):
        sample = image.crop(
            (0, y, width, y + 1)
        ).resize((80, 1))

        stat = ImageStat.Stat(sample)
        brightness = sum(stat.mean) / 3
        contrast = sum(stat.stddev) / 3

        row_values.append(brightness > 22 and contrast > 9)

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

    top, bottom = max(
        segments,
        key=lambda x: x[1] - x[0]
    )

    if bottom - top < height * 0.25:
        return image

    return image.crop((0, top, width, bottom))


# СТАРАЯ ОБРЕЗКА
def process_image(data):
    image = Image.open(BytesIO(data))
    image = ImageOps.exif_transpose(image).convert("RGB")

    image = find_photo_area(image)

    width, height = image.size

    crop_right = int(width * 0.04)
    crop_bottom = int(height * 0.09)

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


# AI-ФУНКЦИЯ: ЗАМЕНА ФОНА
def change_background(data):
    if not OPENAI_API_KEY:
        raise Exception("Не задан OPENAI_API_KEY в Railway Variables.")

    prompt = (
        "Replace only the background with a clean, light professional "
        "studio photography background. Use a seamless off-white or "
        "very light gray backdrop, soft diffused studio lighting and "
        "a subtle natural contact shadow. Preserve the exact original "
        "product: its shape, proportions, color, material, texture, "
        "logos, labels, stitching and every small detail. Do not redesign, "
        "retouch, recolor, deform, add or remove anything from the product. "
        "Keep the entire product visible and in the same position. "
        "Photorealistic professional product photography. No added text."
    )

    response = requests.post(
        "https://api.openai.com/v1/images/edits",
        headers={
            "Authorization": f"Bearer {OPENAI_API_KEY}"
        },
        files={
            "image": ("photo.jpg", data, "image/jpeg")
        },
        data={
            "model": "gpt-image-2.5-sunburst",
            "prompt": prompt,
            "size": "auto",
            "quality": "medium"
        },
        timeout=180
    )

    if not response.ok:
        try:
            error_text = response.json().get("error", {}).get("message", "")
        except Exception:
            error_text = response.text[:500]

        raise Exception(
            f"Ошибка OpenAI API ({response.status_code}): {error_text}"
        )

    result = response.json()
    image_base64 = result["data"][0]["b64_json"]
    image_bytes = base64.b64decode(image_base64)

    output = BytesIO(image_bytes)
    output.name = "studio_background.png"
    output.seek(0)

    return output


# НОВАЯ КОМАНДА: ТАБЛИЦА РАЗМЕРОВ
async def setka_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    table = (
        "📏 СЕТКА РАЗМЕРОВ ОБУВИ\n\n"
        "Длина стельки — размер\n\n"
        "22,5 см — 35\n"
        "23 см — 36\n"
        "23,5 см — 37\n"
        "24 см — 38\n"
        "24,5 см — 39\n"
        "25 см — 40\n"
        "26 см — 41\n"
        "26,5 см — 42\n"
        "27,5 см — 43\n"
        "28 см — 44\n"
        "29 см — 45\n"
        "29,5 см — 46\n\n"
        "⚠️ Длина стельки может отличаться в зависимости от модели."
    )

    await update.message.reply_text(table)


async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await update.message.reply_text(
        "Привет! Я умею:\n\n"
        "1. Обрезать фотографии — просто отправь фото.\n"
        "2. Менять фон через ИИ — отправь команду /background, "
        "а затем фотографию.\n"
        "3. Обрабатывать ссылки на Авито.\n"
        "4. Показывать размерную сетку — команда /setka."
    )


async def background_command(update: Update, context: ContextTypes.DEFAULT_TYPE):
    context.user_data["awaiting_background"] = True

    await update.message.reply_text(
        "Отправь фотографию товара. "
        "Я заменю фон на светлый студийный через ИИ."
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
        data = buffer.getvalue()

        if context.user_data.get("awaiting_background"):
            context.user_data["awaiting_background"] = False

            status = await update.message.reply_text(
                "ИИ меняет фон. Это может занять некоторое время..."
            )

            processed = change_background(data)

            await update.message.reply_photo(
                photo=processed,
                caption="Готово! Фон заменён на студийный."
            )

            await status.delete()

        else:
            await send_processed(update, data)

    except Exception as error:
        logging.exception("Ошибка обработки фотографии")
        context.user_data["awaiting_background"] = False

        await update.message.reply_text(
            f"Не получилось обработать фотографию:\n{str(error)[:800]}"
        )


async def handle_text(update: Update, context: ContextTypes.DEFAULT_TYPE):
    text = update.message.text or ""
    match = re.search(r"https?://\S+", text)

    if not match:
        await update.message.reply_text("Пришли ссылку на объявление Авито.")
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
                "Авито не позволило получить фотографии. Попробуй позже."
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
    app.add_handler(CommandHandler("setka", setka_command))
    app.add_handler(CommandHandler("background", background_command))

    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text)
    )

    app.run_polling()


if __name__ == "__main__":
    main()

