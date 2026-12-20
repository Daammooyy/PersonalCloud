# Personal Telegram Cloud & Web Vault

Личное облачное хранилище на базе Python (aiogram 3), Docker и FileBrowser.

## Возможности
- Приём и сортировка файлов по датам (YYYY-MM-DD): фото, видео, видеосообщения (кружки), голосовые, документы и текстовые заметки.
- Доступ к сохранению строго по ALLOWED_USER_ID.
- Веб-интерфейс FileBrowser для просмотра архива и загрузки больших файлов.
- Поддержка SOCKS5-прокси (BOT_PROXY) и изоляция ресурсов в Docker.

## Быстрый запуск
1. Скопируйте .env.example в .env и укажите BOT_TOKEN и ALLOWED_USER_ID.
2. Запустите контейнеры: docker compose up -d --build
