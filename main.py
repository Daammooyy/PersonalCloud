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
from aiogram.types import (
    BotCommand,
    BotCommandScopeDefault,
    CallbackQuery,
    InlineKeyboardButton,
    InlineKeyboardMarkup,
    Message,
)

ALLOWED_USER_ID = int(os.getenv("ALLOWED_USER_ID", "0"))
STORAGE_DIR = Path("/app/storage")

dp = Dispatcher(storage=MemoryStorage())

ask_rename_mode: bool = False
template_prefix: str | None = None
current_custom_folder: str | None = None

media_groups_buffer: dict[str, list[Message]] = {}
media_groups_tasks: dict[str, asyncio.Task] = {}
pending_batches: list[dict] = []
is_waiting_for_input: bool = False


class BotStates(StatesGroup):
    waiting_for_single_name = State()
    waiting_for_batch_mode = State()
    waiting_for_batch_shared_name = State()
    waiting_for_batch_template_name = State()
    waiting_for_batch_each_name = State()
    waiting_for_folder = State()
    waiting_for_template = State()


def sanitize_name(name: str) -> str:
    cleaned = re.sub(r'[\\/*?:"<>|]', "_", name).strip()
    return cleaned or "file"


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


def get_next_template_index(folder: Path, prefix: str) -> int:
    max_idx = 0
    pattern = re.compile(rf"^{re.escape(prefix)}_(\d+)(?:\.[^.]+)?$", re.IGNORECASE)
    for item in folder.iterdir():
        if item.is_file():
            match = pattern.match(item.name)
            if match:
                idx = int(match.group(1))
                if idx > max_idx:
                    max_idx = idx
    return max_idx + 1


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


def get_rename_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Да", callback_data="rename_yes"),
                InlineKeyboardButton(text="Нет", callback_data="rename_no"),
            ]
        ]
    )


def get_batch_mode_keyboard() -> InlineKeyboardMarkup:
    tpl_label = f"По шаблону ({template_prefix}_N)" if template_prefix else "По шаблону"
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=tpl_label, callback_data="bmode:template")],
            [InlineKeyboardButton(text="Общее имя + цифры", callback_data="bmode:shared")],
            [InlineKeyboardButton(text="Каждое по отдельности", callback_data="bmode:each")],
            [InlineKeyboardButton(text="Сохранить автоматически", callback_data="bmode:auto")],
        ]
    )


def get_template_keyboard() -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text="Задать шаблон", callback_data="tpl_set"),
                InlineKeyboardButton(text="Отключить шаблон", callback_data="tpl_off"),
            ]
        ]
    )


def get_folders_keyboard() -> InlineKeyboardMarkup:
    STORAGE_DIR.mkdir(parents=True, exist_ok=True)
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


def write_batch_texts(folder: Path, timestamp: str, texts: list[tuple[str, bool]]):
    for text_content, is_fwd in texts:
        source = " [Переслано]" if is_fwd else ""
        note_file = folder / "notes.txt"
        with open(note_file, "a", encoding="utf-8") as f:
            f.write(f"\n--- {timestamp}{source} ---\n{text_content}\n")


async def download_single_item(bot: Bot, folder: Path, file_id: str, desired_name: str, ext: str) -> str:
    dest = folder / desired_name
    if dest.exists():
        timestamp = datetime.now().strftime("%H-%M-%S")
        dest = folder / f"{Path(desired_name).stem}_{timestamp}{ext}"
    file_info = await bot.get_file(file_id)
    await bot.download_file(file_info.file_path, destination=dest)
    return dest.name


async def save_batch(
    bot: Bot,
    chat_id: int,
    batch: dict,
    mode: str = "auto",
    base_name: str | None = None,
    custom_names: list[str] | None = None,
):
    folder, folder_label = get_target_dir()
    timestamp = datetime.now().strftime("%H-%M-%S")
    items = batch["items"]
    texts = batch["texts"]

    write_batch_texts(folder, timestamp, texts)

    saved_names = []
    prefix = base_name or template_prefix
    next_idx = get_next_template_index(folder, prefix) if (mode in {"template", "shared"} and prefix) else 1

    for idx, item in enumerate(items):
        file_id = item["file_id"]
        orig_name = item["orig_name"]
        ext = item["ext"]

        if mode == "single" and base_name:
            name = base_name if base_name.lower().endswith(ext.lower()) else f"{base_name}{ext}"
        elif mode == "each" and custom_names and idx < len(custom_names):
            raw = custom_names[idx]
            name = raw if raw.lower().endswith(ext.lower()) else f"{raw}{ext}"
        elif mode == "shared" and base_name:
            stem = Path(base_name).stem if base_name.lower().endswith(ext.lower()) else base_name
            name = f"{stem}_{idx + 1}{ext}"
        elif mode == "template" and prefix:
            name = f"{prefix}_{next_idx}{ext}"
            next_idx += 1
        else:
            name = f"{timestamp}_{orig_name}"

        try:
            saved = await download_single_item(bot, folder, file_id, name, ext)
            saved_names.append(saved)
        except Exception as e:
            await bot.send_message(chat_id, f"Ошибка загрузки: {e}")
            return

    suffix = " и текст" if texts else ""
    if len(saved_names) == 1:
        await bot.send_message(chat_id, f"Сохранено в [{folder_label}]: {saved_names[0]}{suffix}")
    elif len(saved_names) > 1:
        await bot.send_message(
            chat_id,
            f"Сохранено в [{folder_label}] ({len(saved_names)} шт.): {saved_names[0]} ... {saved_names[-1]}{suffix}",
        )
    elif texts:
        await bot.send_message(chat_id, f"Сохранено в заметки [{folder_label}]")


async def prompt_next_batch(bot: Bot, chat_id: int, state: FSMContext):
    global is_waiting_for_input
    if not pending_batches:
        is_waiting_for_input = False
        await state.clear()
        return

    is_waiting_for_input = True
    batch = pending_batches[0]
    items = batch["items"]

    if len(items) == 1:
        ext = items[0]["ext"]
        await state.set_state(BotStates.waiting_for_single_name)
        await bot.send_message(
            chat_id,
            f"Введите новое название для файла (расширение {ext} добавится само):",
        )
    else:
        await state.set_state(BotStates.waiting_for_batch_mode)
        await bot.send_message(
            chat_id,
            f"Получена пачка файлов ({len(items)} шт.). Как сохранить?",
            reply_markup=get_batch_mode_keyboard(),
        )


async def process_incoming_batch(bot: Bot, chat_id: int, state: FSMContext, batch: dict):
    if batch["items"] and ask_rename_mode:
        pending_batches.append(batch)
        if not is_waiting_for_input:
            await prompt_next_batch(bot, chat_id, state)
    elif batch["items"] and template_prefix:
        await save_batch(bot, chat_id, batch, mode="template")
    else:
        await save_batch(bot, chat_id, batch, mode="auto")


async def flush_media_group(group_id: str, bot: Bot, chat_id: int, state: FSMContext):
    await asyncio.sleep(1.0)
    messages = media_groups_buffer.pop(group_id, [])
    media_groups_tasks.pop(group_id, None)
    if not messages:
        return
    items = []
    texts = []
    for msg in messages:
        text_content = msg.text or msg.caption
        if text_content:
            texts.append((text_content, bool(msg.forward_origin)))
        file_id, orig_name, ext = extract_media_info(msg)
        if file_id:
            items.append({"file_id": file_id, "orig_name": orig_name, "ext": ext})
    await process_incoming_batch(bot, chat_id, state, {"items": items, "texts": texts})


def enqueue_if_media(message: Message, bot: Bot, state: FSMContext) -> bool:
    if message.media_group_id:
        media_groups_buffer.setdefault(message.media_group_id, []).append(message)
        if message.media_group_id not in media_groups_tasks:
            media_groups_tasks[message.media_group_id] = asyncio.create_task(
                flush_media_group(message.media_group_id, bot, message.chat.id, state)
            )
        return True
    file_id, orig_name, ext = extract_media_info(message)
    if file_id:
        texts = [(message.caption, bool(message.forward_origin))] if message.caption else []
        pending_batches.append({"items": [{"file_id": file_id, "orig_name": orig_name, "ext": ext}], "texts": texts})
        return True
    return False


@dp.message(CommandStart())
async def cmd_start(message: Message, state: FSMContext):
    global is_waiting_for_input
    if message.from_user.id != ALLOWED_USER_ID:
        return
    pending_batches.clear()
    is_waiting_for_input = False
    await state.clear()
    await message.answer("Облако запущено")


@dp.message(Command("cancel"))
async def cmd_cancel(message: Message, state: FSMContext):
    global is_waiting_for_input
    if message.from_user.id != ALLOWED_USER_ID:
        return
    pending_batches.clear()
    is_waiting_for_input = False
    await state.clear()
    await message.answer("Текущее действие отменено")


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
    global ask_rename_mode, is_waiting_for_input
    pending_batches.clear()
    is_waiting_for_input = False
    await state.clear()
    if callback.data == "rename_yes":
        ask_rename_mode = True
        await callback.message.edit_text("Переименование: Да (буду спрашивать перед сохранением)")
    else:
        ask_rename_mode = False
        await callback.message.edit_text("Переименование: Нет")
    await callback.answer()


@dp.callback_query(F.from_user.id == ALLOWED_USER_ID, F.data.startswith("bmode:"))
async def process_batch_mode(callback: CallbackQuery, state: FSMContext, bot: Bot):
    if not pending_batches:
        await state.clear()
        await callback.message.edit_text("Очередь файлов пуста")
        await callback.answer()
        return
    mode = callback.data.split(":", 1)[1]
    batch = pending_batches[0]
    items = batch["items"]
    if mode == "auto":
        pending_batches.pop(0)
        await callback.message.edit_text("Сохраняю пачку автоматически...")
        await save_batch(bot, callback.message.chat.id, batch, mode="auto")
        await prompt_next_batch(bot, callback.message.chat.id, state)
    elif mode == "template":
        if template_prefix:
            pending_batches.pop(0)
            await callback.message.edit_text(f"Сохраняю по шаблону ({template_prefix}_N)...")
            await save_batch(bot, callback.message.chat.id, batch, mode="template")
            await prompt_next_batch(bot, callback.message.chat.id, state)
        else:
            await state.set_state(BotStates.waiting_for_batch_template_name)
            await callback.message.edit_text("Шаблон еще не задан. Введите префикс (например: фото):")
    elif mode == "shared":
        await state.set_state(BotStates.waiting_for_batch_shared_name)
        await callback.message.edit_text("Введите общее название для пачки (сохранятся как название_1, название_2...):")
    elif mode == "each":
        await state.set_state(BotStates.waiting_for_batch_each_name)
        await state.update_data(each_index=0, each_names=[])
        first_ext = items[0]["ext"]
        await callback.message.edit_text(
            f"Файл 1 из {len(items)} ({first_ext}). Введите название:"
        )
    await callback.answer()


@dp.message(BotStates.waiting_for_batch_template_name, F.from_user.id == ALLOWED_USER_ID)
async def handle_batch_template_name(message: Message, state: FSMContext, bot: Bot):
    global template_prefix
    if enqueue_if_media(message, bot, state):
        return
    if not message.text or message.text.startswith("/"):
        await message.answer("Введите текстовый префикс шаблона (например: фото):")
        return
    prefix = sanitize_name(message.text)
    template_prefix = prefix
    if pending_batches:
        batch = pending_batches.pop(0)
        await save_batch(bot, message.chat.id, batch, mode="template", base_name=prefix)
        await prompt_next_batch(bot, message.chat.id, state)


@dp.message(BotStates.waiting_for_batch_shared_name, F.from_user.id == ALLOWED_USER_ID)
async def handle_batch_shared_name(message: Message, state: FSMContext, bot: Bot):
    if enqueue_if_media(message, bot, state):
        return
    if not message.text or message.text.startswith("/"):
        await message.answer("Введите общее название текстом:")
        return
    base = sanitize_name(message.text)
    if pending_batches:
        batch = pending_batches.pop(0)
        await save_batch(bot, message.chat.id, batch, mode="shared", base_name=base)
        await prompt_next_batch(bot, message.chat.id, state)


@dp.message(BotStates.waiting_for_batch_each_name, F.from_user.id == ALLOWED_USER_ID)
async def handle_batch_each_name(message: Message, state: FSMContext, bot: Bot):
    if enqueue_if_media(message, bot, state):
        return
    if not message.text or message.text.startswith("/"):
        await message.answer("Введите название файла текстом:")
        return
    if not pending_batches:
        await prompt_next_batch(bot, message.chat.id, state)
        return
    batch = pending_batches[0]
    items = batch["items"]
    data = await state.get_data()
    idx = data.get("each_index", 0)
    names = data.get("each_names", [])
    names.append(sanitize_name(message.text))
    idx += 1
    if idx < len(items):
        await state.update_data(each_index=idx, each_names=names)
        next_ext = items[idx]["ext"]
        await message.answer(f"Файл {idx + 1} из {len(items)} ({next_ext}). Введите название:")
    else:
        pending_batches.pop(0)
        await save_batch(bot, message.chat.id, batch, mode="each", custom_names=names)
        await prompt_next_batch(bot, message.chat.id, state)


@dp.message(BotStates.waiting_for_single_name, F.from_user.id == ALLOWED_USER_ID)
async def handle_single_name(message: Message, state: FSMContext, bot: Bot):
    if enqueue_if_media(message, bot, state):
        return
    if not message.text or message.text.startswith("/"):
        await message.answer("Отправьте новое название текстом:")
        return
    custom_base = sanitize_name(message.text)
    if pending_batches:
        batch = pending_batches.pop(0)
        await save_batch(bot, message.chat.id, batch, mode="single", base_name=custom_base)
        await prompt_next_batch(bot, message.chat.id, state)


@dp.message(Command("template"))
async def cmd_template(message: Message, command: CommandObject, state: FSMContext):
    global template_prefix
    if message.from_user.id != ALLOWED_USER_ID:
        return
    await state.clear()
    if command.args:
        prefix = sanitize_name(command.args)
        template_prefix = prefix
        await message.answer(f"Установлен шаблон: {prefix}_1, {prefix}_2...")
        return
    status = f"{template_prefix}_1, {template_prefix}_2..." if template_prefix else "Выключен"
    await message.answer(
        f"Автоматическое именование по шаблону.\nТекущий шаблон: {status}",
        reply_markup=get_template_keyboard(),
    )


@dp.callback_query(F.from_user.id == ALLOWED_USER_ID, F.data.in_({"tpl_set", "tpl_off"}))
async def process_template_choice(callback: CallbackQuery, state: FSMContext):
    global template_prefix
    if callback.data == "tpl_off":
        template_prefix = None
        await state.clear()
        await callback.message.edit_text("Шаблон именования отключен")
    else:
        await state.set_state(BotStates.waiting_for_template)
        await callback.message.edit_text("Введите префикс шаблона (например: фото):")
    await callback.answer()


@dp.message(BotStates.waiting_for_template, F.from_user.id == ALLOWED_USER_ID)
async def handle_template_input(message: Message, state: FSMContext):
    global template_prefix
    if not message.text or message.text.startswith("/"):
        await message.answer("Введите текстовое название шаблона (например: фото):")
        return
    prefix = sanitize_name(message.text)
    template_prefix = prefix
    await state.clear()
    await message.answer(f"Установлен шаблон: {prefix}_1, {prefix}_2...")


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
    if selected == "auto":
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
    if not message.text or message.text.startswith("/"):
        await message.answer("Отправьте название папки текстом:")
        return
    folder_name = sanitize_name(message.text)
    (STORAGE_DIR / folder_name).mkdir(parents=True, exist_ok=True)
    current_custom_folder = folder_name
    await state.clear()
    await message.answer(f"Создана и выбрана папка: {folder_name}")


@dp.message(F.from_user.id == ALLOWED_USER_ID)
async def handle_any_content(message: Message, state: FSMContext, bot: Bot):
    if message.media_group_id:
        media_groups_buffer.setdefault(message.media_group_id, []).append(message)
        if message.media_group_id not in media_groups_tasks:
            media_groups_tasks[message.media_group_id] = asyncio.create_task(
                flush_media_group(message.media_group_id, bot, message.chat.id, state)
            )
        return
    texts = []
    text_content = message.text or message.caption
    if text_content:
        texts.append((text_content, bool(message.forward_origin)))
    items = []
    file_id, orig_name, ext = extract_media_info(message)
    if file_id:
        items.append({"file_id": file_id, "orig_name": orig_name, "ext": ext})
    await process_incoming_batch(bot, message.chat.id, state, {"items": items, "texts": texts})


async def set_bot_commands(bot: Bot):
    commands = [
        BotCommand(command="start", description="Запустить облако"),
        BotCommand(command="folder", description="Выбрать или создать папку"),
        BotCommand(command="rename", description="Спрашивать имя при сохранении (Да/Нет)"),
        BotCommand(command="template", description="Шаблон именования (например, фото_1)"),
        BotCommand(command="cancel", description="Отменить текущее действие"),
    ]
    await bot.set_my_commands(commands, scope=BotCommandScopeDefault())


async def main():
    proxy_url = os.getenv("BOT_PROXY")
    session = AiohttpSession(proxy=proxy_url) if proxy_url else None
    bot = Bot(token=os.getenv("BOT_TOKEN"), session=session)
    await set_bot_commands(bot)
    await dp.start_polling(bot)


if __name__ == "__main__":
    asyncio.run(main())
