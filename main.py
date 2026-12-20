import asyncio
import os
from datetime import datetime
from pathlib import Path
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import CommandStart
from aiogram.types import Message

ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
STORAGE_DIR = Path("/app/storage")

dp = Dispatcher()

def get_today_dir() -> Path:
    folder = STORAGE_DIR / datetime.now().strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    return folder

@dp.message(CommandStart())
async def cmd_start(message: Message):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    await message.answer("Облако запущено")

@dp.message(F.from_user.id == ALLOWED_USER_ID)
async def handle_any_content(message: Message, bot: Bot):
    folder = get_today_dir()
    timestamp = datetime.now().strftime("%H-%M-%S")
    has_text = False
    saved_filename = None

    text_content = message.text or message.caption
    if text_content:
        source = " [Переслано]" if message.forward_origin else ""
        note_file = folder / "notes.txt"
        with open(note_file, "a", encoding="utf-8") as f:
            f.write(f"\n--- {timestamp}{source} ---\n{text_content}\n")
        has_text = True

    file_id = None
    filename = None

    if message.document:
        file_id = message.document.file_id
        filename = f"{timestamp}_{message.document.file_name or 'document'}"
    elif message.photo:
        file_id = message.photo[-1].file_id
        filename = f"{timestamp}_photo.jpg"
    elif message.video:
        file_id = message.video.file_id
        filename = f"{timestamp}_{message.video.file_name or 'video.mp4'}"
    elif message.video_note:
        file_id = message.video_note.file_id
        filename = f"{timestamp}_round_video.mp4"
    elif message.audio:
        file_id = message.audio.file_id
        filename = f"{timestamp}_{message.audio.file_name or 'audio.mp3'}"
    elif message.voice:
        file_id = message.voice.file_id
        filename = f"{timestamp}_voice.ogg"

    if file_id and filename:
        try:
            file_info = await bot.get_file(file_id)
            dest = folder / filename
            await bot.download_file(file_info.file_path, destination=dest)
            saved_filename = filename
        except Exception as e:
            await message.answer(f"Ошибка загрузки: {e}")
            return

    if saved_filename and has_text:
        await message.answer(f"Сохранено: {saved_filename} и текст")
    elif saved_filename:
        await message.answer(f"Сохранено: {saved_filename}")
    elif has_text:
        await message.answer("Сохранено в заметки")

async def main():
    proxy_url = os.getenv("BOT_PROXY")
    session = AiohttpSession(proxy=proxy_url) if proxy_url else None
    bot = Bot(token=os.getenv("BOT_TOKEN"), session=session)
    await dp.start_polling(bot)

if __name__ == "__main__":
    asyncio.run(main())
