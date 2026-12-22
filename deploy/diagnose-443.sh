#!/bin/bash
set -eu
umask 077
export LC_ALL=C
pin="$HOME/.ssh/vzriv_host.pub"
key="$HOME/.ssh/vzriv_ed25519"
# Адрес и ключ сервера находятся только на Mac в отдельном файле известных узлов.
[[ -r "$key" && -r "$pin" ]] || { echo "Не найдены локальные файлы доступа."; exit 1; }
host=$(awk 'NR == 1 && $2 == "ssh-ed25519" && NF >= 3 {print $1} END {if (NR != 1) exit 1}' "$pin")
[[ "$host" =~ ^[0-9]+([.][0-9]+){3}$ ]] || { echo "Проверьте локальный адрес сервера."; exit 1; }
opts=(-F /dev/null -4 -T -v -p 443 -o "HostKeyAlias=$host" -o UpdateHostKeys=no -o IdentityAgent=none -o BatchMode=yes -o IPQoS=none -o "UserKnownHostsFile=$pin" -o GlobalKnownHostsFile=/dev/null -o StrictHostKeyChecking=yes -o HostKeyAlgorithms=ssh-ed25519 -o PreferredAuthentications=publickey -o IdentitiesOnly=yes -o ConnectTimeout=12 -o ConnectionAttempts=1 -o ServerAliveInterval=8 -o ServerAliveCountMax=2 -i "$key")
err=$(/usr/bin/mktemp "${TMPDIR:-/tmp}/vzriv-errors.XXXXXXXX")
trap 'rm -f -- "$err"' EXIT
# shellcheck disable=SC2016
remote='echo KEY_OK; test "$(id -u)" = 0 && test -f /opt/vzriv/app/gateway.py && echo APP_OK; systemctl is-active --quiet vzriv443.service && echo SERVICE_OK; systemctl is-enabled --quiet vzriv443.service && echo START_OK; test "$(systemctl show -p RuntimeMaxUSec --value vzriv443.service)" = infinity && echo NO_TIMER; systemctl is-active --quiet ssh.service && echo SSH_OK; true'
for n in 1 2; do
    echo "Проверка 443, попытка $n. Настройки сети не меняются. Пароль не нужен."
    rc=0
    # shellcheck disable=SC2029
    result=$(/usr/bin/ssh "${opts[@]}" "root@$host" "$remote" 2>"$err") || rc=$?
    log=$(cat "$err")
    flags=$(printf '%s\n' "$result" | tr -d '\r' | grep -Ex 'KEY_OK|APP_OK|SERVICE_OK|START_OK|NO_TIMER|SSH_OK' | tr '\n' ' ')
    if [[ "$rc" == 0 && "$flags" == 'KEY_OK APP_OK SERVICE_OK START_OK NO_TIMER SSH_OK ' ]]; then
        echo 'Вход с Mac подтверждён. Постоянная служба на 443 работает, автозапуск включён.'
        exit 0
    fi
    echo "Код выхода $rc. Подтверждено: ${flags:-нет}"
    retry=no
    case "$log $flags" in
      *"HOST IDENTIFICATION HAS CHANGED"*|*"Host key verification failed"*|*"No ED25519 host key"*) echo "Сервер не прошёл проверку ключа. Остановлено.";;
      *"Authenticated to "*|*"KEY_OK"*) echo "Ключ принят. Не все проверки службы завершились.";;
      *"Permission denied"*|*"Offering public key"*|*"Server accepts key"*) echo "Ответ получен. Авторизация не завершена.";;
      *"Remote protocol version"*) echo "Служба ответила, обмен ключами не завершён.";;
      *"Connection established"*) echo "Подключение установлено, нет приветствия SSH."; retry=yes;;
      *) echo "Подключение не подтверждено."; retry=yes;;
    esac
    printf '%s\n' "$log" | tr -d '\r' | LC_ALL=C tr -cd '\11\12\40-\176' | grep -Ev '^debug[123]: (Reading configuration data|identity file|Local version string|Sending command:|pledge:|Entering interactive session)' | sed -E 's@/Users/[^/ ]+@~@g' | cut -c1-160 | tail -5
    [[ "$retry" == yes && "$n" == 1 ]] || break
    sleep 3
done
exit 1
