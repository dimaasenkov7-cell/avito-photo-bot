
import os
import re
import logging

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

    if match:
        url = match.group(0).rstrip(".,!?)")

        await update.message.reply_text(
            "🔗 Ссылка на Авито распознана!\n\n"
            "Сейчас подготовлю объявление к обработке.\n"
            f"Ссылка: {url}"
        )
    else:
        await update.message.reply_text(
            "Я не нашёл ссылку на Авито.\n\n"
            "Отправь ссылку на объявление или фотографию."
        )


def main():
    if not TOKEN:
        raise RuntimeError("Не задан BOT_TOKEN")

    app = Application.builder().token(TOKEN).build()

    app.add_handler(CommandHandler("start", start))
    app.add_handler(MessageHandler(filters.PHOTO, handle_photo))
    app.add_handler(
        MessageHandler(filters.TEXT & ~filters.COMMAND, handle_text)
    )

    print("Бот запущен!")
    app.run_polling()


if __name__ == "__main__":
    main()
