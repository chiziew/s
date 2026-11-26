# ТЗ: Кастомные ссылки для бэкапов (Personal Backup Links)

## Назначение
Каждому участнику выдается **уникальная персональная ссылка** на вход в бэкап вместо общей прямой ссылки. Это позволяет:
- Отслеживать, кто именно переходил по ссылке
- Детектировать утечки (если ссылку используют с разных IP)
- Наказывать за передачу ссылки третьим лицам

---

## Как это работает (архитектура)

### 1. Генерация токена
При нажатии кнопки "Get backup link":
- Проверяется существующий активный токен для этого пользователя + бэкап (`rb_get_token_by_backup_and_user`)
- Если есть — переиспользуется
- Если нет — создается новый (`rb_create_join_token`):
  - `token` — UUID v4 (32 символа)
  - `backup_id` — ID бэкапа
  - `discord_id` — ID пользователя Discord
  - `roblox_nick_declared` — ник пользователя (display_name)
  - `expires_at` — TTL (настраиваемый, по умолчанию 6 часов)
  - `revoked = 0`

### 2. Формат ссылки
```
https://brsqpanel.duckdns.org/j/{token}
```
Панель (web/app.py) обрабатывает `/j/{token}`:
- Проверяет токен в `backup_join_tokens`
- Логирует клик в `backup_join_clicks` (IP, User-Agent, timestamp)
- Проверяет утечку (уникальные IP за окно времени)
- Показывает страницу с кнопкой входа в Roblox (`roblox://placeID=...&gameInstanceId=...`)

### 3. Детекция утечек (Leak Detection)
Настраивается через .env:
```
BACKUP_LEAK_MIN_IPS=2          # мин. уникальных IP
BACKUP_LEAK_MIN_CLICKS=5       # мин. кликов
BACKUP_LEAK_WINDOW_SEC=3600    # окно в секундах (1 час)
```

Алгоритм:
1. При каждом клике панель считает уникальные IP и общее кол-во кликов за окно
2. Если превышены оба порога — шлёт вебхук боту: `POST http://bot:8081/webhook/backup-leak`
3. Бот обновляет `raid_backups` (`leak_detected_at`, `leak_hits`, `leak_unique_ips`, `leak_reason`, `leak_discord_id`, `leak_notified=0`)
4. Пинг-луп бота видит `leak_notified=0` → шлёт алерт в лог-канал с пингом `HIGH_STAFF_ROLE_ID`
5. Лайв-эмбед обновляется с инфой об утечке

### 4. Отзыв токена
- Автоматически при закрытии бэкапа (`revoked=1`)
- Вручную админом через панель

---

## Что нужно сделать для возобновления работы (следующая обнова)

### 1. Раскомментировать / включить код
Найти все места с комментариями `# CUSTOM_LINKS:` или `# TODO: custom links` и убрать комментарии.

### 2. Убрать выдачу прямой ссылки
В `bot/commands/raid_backup.py`:
- В `_give_backup_link` — убрать логику прямой ссылки, оставить только генерацию кастомного токена
- Кнопка "Get backup link" должна выдавать только `https://panel/j/{token}`

### 3. Проверить/добавить недостающее
- [ ] Индекс `idx_backup_join_clicks_token_time` в обеих БД (PostgreSQL + SQLite) — уже добавлен
- [ ] Вебхук сервер бота на порту 8081 запускается при старте (`BACKUP_LEAK_WEBHOOK_PORT`)
- [ ] Переменные окружения синхронизированы между ботом и панелью:
  - `BOT_LEAK_WEBHOOK_URL=http://bot:8081/webhook/backup-leak`
  - `BACKUP_LEAK_WEBHOOK_SECRET` — одинаковый
  - `WEB_PANEL_URL=https://brsqpanel.duckdns.org`
- [ ] Панель доступна извне для кликов по ссылкам
- [ ] Кнопка "Over" корректно отзывает токены

### 4. Тестирование
1. Создать бэкап → нажать "Get backup link" → получить `https://panel/j/xxx`
2. Перейти по ссылке → должна открыться страница с кнопкой "Join Roblox"
3. Перейти с другого IP / устройства → повторить
4. Проверить детекцию утечки (3+ IP, 5+ кликов за час)
5. Проверить алерт в лог-канале с пингом HIGH_STAFF
6. Проверить отзыв токена при "Over"

---

## Файлы, задействованные в кастомных ссылках

### Бот (`bot/commands/raid_backup.py`)
- `_give_backup_link` — генерация/получение токена, отправка ссылки
- `get_btn` — обработчик кнопки "Get backup link"
- `over_btn` + `_close_backup` — отзыв токенов при закрытии
- `rb_create_join_token`, `rb_get_token_by_backup_and_user`, `rb_add_join` — БД
- Leak webhook handler (`/webhook/backup-leak`) — приём алертов от панели
- `_notify_leak`, `_send_leak_alert` — уведомления в Discord

### Панель (`web/app.py`)
- `backup_join_page` (`/j/{token}`) — страница входа, логирование кликов, детекция утечек
- Leak detection logic внутри `backup_join_page`
- `ensure_extra_tables` — создание таблиц `backup_join_tokens`, `backup_join_clicks`

### БД (`bot/database.py`, `web/db_engine.py`)
- Таблицы: `backup_join_tokens`, `backup_join_clicks`
- Колонки в `raid_backups`: `custom_token`, `leak_detected_at`, `leak_hits`, `leak_unique_ips`, `leak_reason`, `leak_discord_id`, `leak_notified`
- Индекс: `idx_backup_join_clicks_token_time`

### Конфиг (`.env`)
```
# Бот
BACKUP_LEAK_MIN_IPS=2
BACKUP_LEAK_MIN_CLICKS=5
BACKUP_LEAK_WINDOW_SEC=3600
BACKUP_LEAK_WEBHOOK_SECRET=...
BACKUP_LEAK_WEBHOOK_PORT=8081
BOT_LEAK_WEBHOOK_URL=http://127.0.0.1:8081/webhook/backup-leak

# Панель
BOT_LEAK_WEBHOOK_URL=http://bot:8081/webhook/backup-leak
BACKUP_LEAK_WEBHOOK_SECRET=... (тот же)
WEB_PANEL_URL=https://brsqpanel.duckdns.org
```

---

## Текущее состояние (закомментировано)
Код кастомных ссылок временно отключён. Бот выдает прямую ссылку (`roblox://...` или `https://...` из поля `link` бэкапа).
При следующей обнове раскомментировать и протестировать по чек-листу выше.