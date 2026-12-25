#!/bin/bash
# Только для отдельной чистой машины. Не выполняет вход и не запускает службы.
set -euo pipefail
cd "$(dirname "$0")/.."
base=/opt/vzriv
if [[ $EUID != 0 || ! -d /run/systemd/system || ! -f /etc/os-release ]]; then
    echo "Нужна новая виртуальная машина Ubuntu с systemd и правами администратора." >&2
    exit 1
fi
# shellcheck source=/dev/null
source /etc/os-release
[[ $ID == ubuntu && ( $VERSION_ID == 24.04 || $VERSION_ID == 26.04 ) ]] || exit 1
if [[ -e "$base" || -L "$base" ]] || id vzriv &>/dev/null || getent group vzriv >/dev/null ||
   compgen -G '/etc/systemd/system/vzriv-*' >/dev/null || [[ -n "$(ss -H -ltn 'sport = :18764')" ]]; then
    echo "Обнаружена прежняя установка, пользователь или занятый порт. Установка отменена." >&2
    exit 1
fi
app=(app/{gateway,growth,pipeline,warm,candidates,discovery,batch_watch}.py app/catalog.json app/index.html)
units=(deploy/systemd/vzriv-{gateway.service,batches.service,batches.timer,backup.service,backup.timer})
for file in "${app[@]}" "${units[@]}" deploy/{backup,check_link,test_deploy}.py; do
    [[ -s "$file" && ! -L "$file" ]] || { echo "Проверьте файл $file"; exit 1; }
done
export DEBIAN_FRONTEND=noninteractive
apt-get update
apt-get install -y --no-install-recommends python3-venv sqlite3 util-linux ca-certificates tzdata
useradd --system --user-group --home-dir "$base/data" --no-create-home --shell /usr/sbin/nologin vzriv
install -d -m 755 "$base" "$base/app" "$base/deploy" "$base/deploy/systemd"
install -d -m 700 -o vzriv -g vzriv "$base/data" "$base/data/sessions" "$base/backup"
install -m 644 "${app[@]}" "$base/app/"
install -m 644 deploy/{backup,check_link,test_deploy}.py "$base/deploy/"
install -m 644 "${units[@]}" "$base/deploy/systemd/"
python3 -m venv "$base/venv"
"$base/venv/bin/python" -m pip install --no-cache-dir 'telethon==1.44.0'
cd "$base"
runuser -u vzriv -- "$base/venv/bin/python" -B deploy/test_deploy.py
systemd-analyze verify "$base"/deploy/systemd/vzriv-*
install -m 644 deploy/systemd/vzriv-* /etc/systemd/system/
install -d -m 755 /etc/needrestart/conf.d
install -m 644 deploy/needrestart/vzriv.conf /etc/needrestart/conf.d/vzriv.conf
systemctl daemon-reload
echo 'Службы установлены, автозапуск выключен. Для проверки связи без входа:'
echo 'runuser -u vzriv -- /opt/vzriv/venv/bin/python -B /opt/vzriv/deploy/check_link.py'
