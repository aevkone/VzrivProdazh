# Программа VzrivProdazh для Mac

Копия установленной программы из `~/Library/Application Support/VzrivProdazh` от 21 декабря 2026 года. Служба запускается через LaunchAgent `ru.thestartmachine.vzrivprodazh` и работает на `http://127.0.0.1:18764`.

В этой версии:
- в `index.html` встроено подключение к панели на GitHub Pages (`Connect-Mac.command`);
- `mac_service.py` проверяет канал по имени только один раз для рабочего аккаунта, затем по сохранённому номеру (ключ `channel_peer_v1` в `~/.tsm-telegram-growth/activity.sqlite3`). Так при перезапусках не повторяются запросы по имени, из-за которых Telegram ставит длительное ожидание.

Здесь нет контактов, базы службы, сеанса Telegram и ключей. Они остаются на Mac: сеанс и ключи хранятся в связке ключей macOS, данные — в `~/.tsm-telegram-growth/`. Не добавляйте их в репозиторий.
