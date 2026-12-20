import asyncio
import os
import re
from datetime import datetime
from pathlib import Path
from aiogram import Bot, Dispatcher, F
from aiogram.client.session.aiohttp import AiohttpSession
from aiogram.filters import Command, CommandObject, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.fsm.state import State, StatesGroup
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import CallbackQuery, InlineKeyboardButton, InlineKeyboardMarkup, Message

ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
STORAGE_DIR = Path("/app/storage")

dp = Dispatcher(storage=MemoryStorage())
ask_rename_mode = False
current_custom_folder: str | None = None


class BotStates(StatesGroup):
    waiting_for_name = State()
    waiting_for_folder = State()


def sanitize_name(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]', "_", name).strip()
    return cleaned or "unnamed"


def get_target_dir() -> tuple[Path, str]:
    if current_custom_folder:
        folder = STORAGE_DIR / current_custom_folder
        label = current_custom_folder
    else:
        date_str = datetime.now().strftime("%Y-%m-%d")
        folder = STORAGE_DIR / date_str
        label = date_str
    folder.mkdir(parents=True, exist_ok=True)
    return folder, label


def get_rename_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Да", callback_data="rename_yes"),
                InlineKeyboardButton(text="Нет", callback_data="rename_no"),
            ]
        ]
    )


def get_folders_keyboard() -> InlineKeyboardMarkup:
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
    # Показываем пользовательские папки (исключая папки формата YYYY-MM-DD)
    custom_dirs = sorted(
        [
            d.name
            for d in STORAGE_DIR.iterdir()
            if d.is_dir() and not re.match(r"^\d{4}-\d{2}-\d{2}$", d.name)
        ]
    )
    buttons = []
    for folder_name in custom_dirs:
        mark = "[v] " if folder_name == current_custom_folder else ""
        buttons.append([InlineKeyboardButton(text=f"{mark}{folder_name}", callback_data=f"setfolder:{folder_name}")])

    auto_mark = "[v] " if current_custom_folder is None else ""
    buttons.append([InlineKeyboardButton(text=f"{auto_mark}По дате (авто)", callback_data="setfolder:__auto__")])
    buttons.append([InlineKeyboardButton(text="[+] Новая папка", callback_data="new_folder")])
    return InlineKeyboardMarkup(inline_keyboard=buttons)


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
    status = "Да" if ask_rename_mode else "Нет"
    await message.answer(
        f"Изменять название на ваше придуманное при сохранении файла?\nСейчас: {status}",
        reply_markup=get_rename_keyboard(),
    )


@dp.callback_query(F.from_user.id == ALLOWED_USER_ID, F.data.in_({"rename_yes", "rename_no"}))
async def process_rename_choice(callback: CallbackQuery, state: FSMContext):
    global ask_rename_mode
    await state.clear()
    if callback.data == "rename_yes":
        ask_rename_mode = True
        await callback.message.edit_text("Переименование: Да (буду спрашивать имя)")
    else:
        ask_rename_mode = False
        await callback.message.edit_text("Переименование: Нет (автоматически)")
    await callback.answer()


@dp.message(Command("folder"))
async def cmd_folder(message: Message, command: CommandObject, state: FSMContext):
    global current_custom_folder
    if message.from_user.id != ALLOWED_USER_ID:
        return
    await state.clear()

    if command.args:
        folder_name = sanitize_name(command.args)
        (STORAGE_DIR / folder_name).mkdir(parents=True, exist_ok=True)
        current_custom_folder = folder_name
        await message.answer(f"Текущая папка: {folder_name}")
        return

    current_label = current_custom_folder or "По дате (авто)"
    await message.answer(
        f"Куда сохранять файлы?\nСейчас выбрано: {current_label}",
        reply_markup=get_folders_keyboard(),
    )


@dp.callback_query(F.from_user.id == ALLOWED_USER_ID, F.data.startswith("setfolder:"))
async def process_folder_select(callback: CallbackQuery, state: FSMContext):
    global current_custom_folder
    await state.clear()
    selected = callback.data.split(":", 1)[1]
    if selected == "__auto__":
        current_custom_folder = None
        await callback.message.edit_text("Режим папок: По дате (авто)")
    else:
        (STORAGE_DIR / selected).mkdir(parents=True, exist_ok=True)
        current_custom_folder = selected
        await callback.message.edit_text(f"Текущая папка: {selected}")
    await callback.answer()


@dp.callback_query(F.from_user.id == ALLOWED_USER_ID, F.data == "new_folder")
async def process_new_folder_btn(callback: CallbackQuery, state: FSMContext):
    await state.set_state(BotStates.waiting_for_folder)
    await callback.message.edit_text("Введите название новой папки:")
    await callback.answer()


@dp.message(BotStates.waiting_for_folder, F.from_user.id == ALLOWED_USER_ID)
async def handle_new_folder_name(message: Message, state: FSMContext):
    global current_custom_folder
    if not message.text:
        await message.answer("Отправьте название папки текстом:")
        return
    folder_name = sanitize_name(message.text)
    (STORAGE_DIR / folder_name).mkdir(parents=True, exist_ok=True)
    current_custom_folder = folder_name
    await state.clear()
    await message.answer(f"Создана и выбрана папка: {folder_name}")


@dp.message(BotStates.waiting_for_name, F.from_user.id == ALLOWED_USER_ID)
async def handle_custom_name(message: Message, state: FSMContext, bot: Bot):
    if not message.text:
        await message.answer("Отправьте новое название текстом:")
        return

    data = await state.get_data()
    file_id = data["file_id"]
    ext = data["ext"]
    has_text = data["has_text"]

    custom_name = sanitize_name(message.text)
    if ext and not custom_name.lower().endswith(ext.lower()):
        custom_name += ext

    folder, folder_label = get_target_dir()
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
        await message.answer(f"Сохранено в [{folder_label}]: {dest.name} и текст")
    else:
        await message.answer(f"Сохранено в [{folder_label}]: {dest.name}")


@dp.message(F.from_user.id == ALLOWED_USER_ID)
async def handle_any_content(message: Message, state: FSMContext, bot: Bot):
    folder, folder_label = get_target_dir()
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
            await state.set_state(BotStates.waiting_for_name)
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
            await message.answer(f"Сохранено в [{folder_label}]: {filename} и текст")
        else:
            await message.answer(f"Сохранено в [{folder_label}]: {filename}")
    elif has_text:
        await message.answer(f"Сохранено в заметки [{folder_label}]")


async def main():
    proxy_url = os.getenv("BOT_PROXY")
    session = AiohttpSession(proxy=proxy_url) if proxy_url else None
    bot = Bot(token=os.getenv("BOT_TOKEN"), session=session)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
