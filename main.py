import asyncio
import os
import re
from datetime import datetime
from pathlib import Path
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
STORAGE_DIR = Path("/app/storage")

dp = Dispatcher(storage=MemoryStorage())
ask_rename_mode = False


class RenameState(StatesGroup):
    waiting_for_name = State()


def get_today_dir() -> Path:
    folder = STORAGE_DIR / datetime.now().strftime("%Y-%m-%d")
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def sanitize_filename(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]', "_", name).strip()
    return cleaned or "file"


def get_rename_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Да", callback_data="rename_yes"),
                InlineKeyboardButton(text="Нет", callback_data="rename_no"),
            ]
        ]
    )


def extract_media_info(message: Message):
    if message.document:
        orig = message.document.file_name or "document"
        ext = Path(orig).suffix
        return message.document.file_id, orig, ext
    if message.photo:
        return message.photo[-1].file_id, "photo.jpg", ".jpg"
    if message.video:
        orig = message.video.file_name or "video.mp4"
        ext = Path(orig).suffix or ".mp4"
        return message.video.file_id, orig, ext
    if message.video_note:
        return message.video_note.file_id, "round_video.mp4", ".mp4"
    if message.audio:
        orig = message.audio.file_name or "audio.mp3"
        ext = Path(orig).suffix or ".mp3"
        return message.audio.file_id, orig, ext
    if message.voice:
        return message.voice.file_id, "voice.ogg", ".ogg"
    return None, None, None


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    await state.clear()
    await message.answer("Облако запущено")


@dp.message(Command("rename"))
async def cmd_rename(message: Message):
    if message.from_user.id != ALLOWED_USER_ID:
        return
    status = "Включено (Да)" if ask_rename_mode else "Выключено (Нет)"
    await message.answer(
        f"Изменять название на ваше придуманное при сохранении файла?\nТекущий режим: {status}",
        reply_markup=get_rename_keyboard(),
    )


@dp.callback_query(F.from_user.id == ALLOWED_USER_ID, F.data.in_({"rename_yes", "rename_no"}))
async def process_rename_choice(callback: CallbackQuery, state: FSMContext):
    global ask_rename_mode
    await state.clear()
    if callback.data == "rename_yes":
        ask_rename_mode = True
        await callback.message.edit_text("Режим переименования: Да (буду спрашивать имя перед сохранением)")
    else:
        ask_rename_mode = False
        await callback.message.edit_text("Режим переименования: Нет (сохраняю автоматически)")
    await callback.answer()


@dp.message(RenameState.waiting_for_name, F.from_user.id == ALLOWED_USER_ID)
async def handle_custom_name(message: Message, state: FSMContext, bot: Bot):
    if not message.text:
        await message.answer("Отправьте новое название текстом:")
        return

    data = await state.get_data()
    file_id = data["file_id"]
    ext = data["ext"]
    has_text = data["has_text"]

    custom_name = sanitize_filename(message.text)
    if ext and not custom_name.lower().endswith(ext.lower()):
        custom_name += ext

    folder = get_today_dir()
    dest = folder / custom_name
    if dest.exists():
        timestamp = datetime.now().strftime("%H-%M-%S")
        dest = folder / f"{Path(custom_name).stem}_{timestamp}{ext}"

    try:
        file_info = await bot.get_file(file_id)
        await bot.download_file(file_info.file_path, destination=dest)
    except Exception as e:
        await state.clear()
        await message.answer(f"Ошибка загрузки: {e}")
        return

    await state.clear()
    if has_text:
        await message.answer(f"Сохранено: {dest.name} и текст")
    else:
        await message.answer(f"Сохранено: {dest.name}")


@dp.message(F.from_user.id == ALLOWED_USER_ID)
async def handle_any_content(message: Message, state: FSMContext, bot: Bot):
    folder = get_today_dir()
    timestamp = datetime.now().strftime("%H-%M-%S")
    has_text = False

    text_content = message.text or message.caption
    if text_content:
        source = " [Переслано]" if message.forward_origin else ""
        note_file = folder / "notes.txt"
        with open(note_file, "a", encoding="utf-8") as f:
            f.write(f"\n--- {timestamp}{source} ---\n{text_content}\n")
        has_text = True

    file_id, orig_name, ext = extract_media_info(message)

    if file_id:
        if ask_rename_mode:
            await state.set_state(RenameState.waiting_for_name)
            await state.update_data(file_id=file_id, ext=ext, has_text=has_text)
            await message.answer(f"Введите новое название для файла (расширение {ext} добавится само):")
            return

        filename = f"{timestamp}_{orig_name}"
        try:
            file_info = await bot.get_file(file_id)
            dest = folder / filename
            await bot.download_file(file_info.file_path, destination=dest)
        except Exception as e:
            await message.answer(f"Ошибка загрузки: {e}")
            return

        if has_text:
            await message.answer(f"Сохранено: {filename} и текст")
        else:
            await message.answer(f"Сохранено: {filename}")
    elif has_text:
        await message.answer("Сохранено в заметки")


async def main():
    proxy_url = os.getenv("BOT_PROXY")
    session = AiohttpSession(proxy=proxy_url) if proxy_url else None
    bot = Bot(token=os.getenv("BOT_TOKEN"), session=session)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
