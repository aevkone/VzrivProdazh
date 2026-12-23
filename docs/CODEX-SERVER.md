# Задание для Codex: сервер для программы реакций

Прочитай сначала `docs/PLAN.md`, особенно раздел «Договорённость между Codex и Claude». Твои задачи: S1–S4. Код программы (`app/`, `mac-app/`, `tools/`) **не меняй** — это задачи Claude. Свои файлы клади в `deploy/`.

## Входные данные (не из репозитория)

- Сервер: облачный VPS Reg.ru, Ubuntu 24.04, 1 vCPU, 1 ГБ RAM, Москва.
- IP-адрес владелец сообщит тебе в чате. **Не записывай IP в репозиторий** (он публичный). Используй в документах `<IP>`.
- Вход: `ssh -i ~/.ssh/vzriv_ed25519 root@<IP>`. Ключ уже создан на Mac владельца.

## Запрещено

- Коммитить IP, пароли, ключи, `telegram.env`, `*.session`, `*.sqlite3`, списки контактов.
- Запускать вход в Telegram и вводить за владельца api_id, api_hash, номер, коды. Вход делает только владелец.
- Открывать порт 18764 наружу.
- Входить в рабочие аккаунты Telegram через Telegram Web, браузер Codex или любое другое устройство. Рабочий аккаунт подключён только к серверу (и к телефону владельца). 22.12 Telegram отключил все сеансы аккаунта как подозрительные: за сутки было 5 новых входов из Польши и Финляндии.
- Запускать программу до готовности C1 (смотри статус в `docs/PLAN.md`).
- Удалять или менять данные в `~/.tsm-telegram-growth` на Mac.

## S1. Подготовка сервера

1. Обнови систему, включи автоматические обновления безопасности (`unattended-upgrades`).
2. Часовой пояс `Europe/Moscow`. Swap 1 ГБ (у сервера всего 1 ГБ памяти).
3. Создай системного пользователя `vzriv` без входа по паролю.
4. Каталоги: `/opt/vzriv/app`, `/opt/vzriv/data` (700, владелец `vzriv`), `/opt/vzriv/data/sessions` (700), `/opt/vzriv/backup` (700).
5. Python: `python3-venv`, виртуальное окружение `/opt/vzriv/venv`, `pip install telethon==1.44.0`. Также `sqlite3` и `git`.
6. SSH: только ключи, `PasswordAuthentication no`, `PermitRootLogin prohibit-password`. Firewall `ufw`: входящий только 22/tcp. Поставь `fail2ban`.
7. Проверка: `ssh` по ключу работает, по паролю нет; `ufw status` показывает только 22.

## S2. Службы systemd

Положи файлы в `deploy/systemd/` и установи на сервер.

1. `vzriv-gateway.service`:
   - `User=vzriv`, `Environment=VZRIV_DATA=/opt/vzriv/data`
   - `ExecStart=/opt/vzriv/venv/bin/python -B /opt/vzriv/app/gateway.py serve --headless`
   - `Restart=always`, `RestartSec=30`
   - Ограничения: `NoNewPrivileges=yes`, `ProtectSystem=strict`, `ReadWritePaths=/opt/vzriv/data`, `PrivateTmp=yes`.
   - Пока C1 не готов: служба установлена, но **не включена** (`systemctl disable`).
2. `vzriv-batches.service` + `vzriv-batches.timer`: запускает `batch_watch.py` раз в 30 минут, с теми же `User` и `Environment`. Тоже не включать до C4.
3. `vzriv-backup.service` + `.timer`: раз в сутки `sqlite3 /opt/vzriv/data/activity.sqlite3 ".backup /opt/vzriv/backup/activity-<дата>.sqlite3"`, хранить 14 последних, права 600.
4. Журналы: `journalctl -u vzriv-gateway`. Ограничь размер журнала (`SystemMaxUse=200M`).

## S3. Доступ к панели

Напиши `deploy/README.md` для владельца (простым языком, по-русски):
- как открыть панель: `ssh -i ~/.ssh/vzriv_ed25519 -N -L 18764:127.0.0.1:18764 root@<IP>` и затем `http://127.0.0.1:18764` в браузере;
- сделай на Mac файл `~/Desktop/Панель-сервера.command`, который поднимает туннель и открывает браузер (IP подставь в файл на Mac, в репозиторий — нет);
- как посмотреть журнал, перезапустить службу, проверить, что она работает;
- как войти в аккаунт Telegram (команда `login` из `docs/PLAN.md`).

Важно: на Mac порт 18764 сейчас занят локальной программой. Пока она работает, туннель поднимай на 18765 (`-L 18765:127.0.0.1:18764`).

## S4. Перенос с Mac (только когда C1 готов и владелец скажет «переносим»)

1. Владелец останавливает программу на Mac (Enter в её окне Терминала). Отключи сторож на Mac:
   `launchctl bootout gui/$(id -u)/ru.thestartmachine.vzrivprodazh.batches`
2. Скопируй на сервер через `scp` (не через git):
   - `~/.tsm-telegram-growth/activity.sqlite3` → `/opt/vzriv/data/` (сначала сделай на Mac `sqlite3 ... ".backup /tmp/activity-copy.sqlite3"` и копируй копию);
   - `~/.tsm-telegram-growth/batches/` → `/opt/vzriv/data/batches/`;
   - `~/.tsm-telegram-growth/batch-watch.json` → `/opt/vzriv/data/`.
   Права 600, владелец `vzriv`.
3. Разверни `app/` из ветки `server-multiaccount` в `/opt/vzriv/app`.
4. Владелец входит в @uznaysvoyrod командой `login`. Затем `systemctl enable --now vzriv-gateway vzriv-batches.timer vzriv-backup.timer`.
5. Проверка: `systemctl status`, журнал без ошибок, через туннель запрос к панели `accounts` показывает аккаунт без паузы.
6. Отметь S1–S4 в `docs/PLAN.md`, закоммить `deploy/` в `server-multiaccount`, push. Сообщи владельцу коммит и результат проверок.

## Сдача

Коммиты в ветку `server-multiaccount`, только файлы `deploy/` и отметки статуса в `docs/PLAN.md`. Перед коммитом проверь: `git diff --cached | grep -E '[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+'` не должен находить реальный IP.
