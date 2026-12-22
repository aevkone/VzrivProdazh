#!/bin/bash
set -eu
pin="$HOME/.ssh/vzriv_host.pub"
key="$HOME/.ssh/vzriv_ed25519"
# Адрес и ключ сервера находятся только на Mac в отдельном файле известных узлов.
[[ -r "$key" && -r "$pin" ]] || { echo "Не найдены локальные файлы доступа."; exit 1; }
host=$(awk 'NR == 1 && $2 == "ssh-ed25519" && NF >= 3 {print $1} END {if (NR != 1) exit 1}' "$pin")
[[ "$host" =~ ^[0-9]+([.][0-9]+){3}$ ]] || { echo "Проверьте локальный адрес сервера."; exit 1; }
# Локальная панель должна слушать только петлевой интерфейс Mac.
loopback=$(/sbin/ifconfig lo0 | awk '$1 == "inet" && $2 ~ /^127[.]/ {print $2; exit}')
[[ "$loopback" =~ ^127([.][0-9]+){3}$ ]] || { echo "Не найден локальный адрес панели."; exit 1; }
url="http://$loopback:18765/"
echo "Оставьте окно открытым на время работы с панелью. Чтобы отключиться, нажмите Ctrl+C."
/usr/bin/ssh -p 443 -o "HostKeyAlias=$host" -o UpdateHostKeys=no -o IdentityAgent=none -o BatchMode=yes -o IPQoS=none -F /dev/null -o "UserKnownHostsFile=$pin" -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o PreferredAuthentications=publickey -o IdentitiesOnly=yes -o ExitOnForwardFailure=yes -o ConnectTimeout=10 -o ServerAliveInterval=30 -o ServerAliveCountMax=3 -i "$key" -N -L "$loopback:18765:$loopback:18764" "root@$host" &
pid=$!
trap 'kill "$pid" 2>/dev/null || true' EXIT
trap 'exit 0' INT TERM HUP
for ((i=0;i<15;i++)); do
    sleep 1
    kill -0 "$pid" 2>/dev/null || { echo "Нет соединения с сервером."; exit 1; }
    if /usr/sbin/lsof -nP -a -p "$pid" -iTCP:18765 -sTCP:LISTEN >/dev/null && /usr/bin/curl --noproxy '*' -fs --max-time 2 "$url" >/dev/null; then
        /usr/bin/open "$url"
        wait "$pid"
        exit 0
    fi
done
echo "Панель пока не запущена на сервере."
