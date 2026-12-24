#!/bin/sh
# Модельные проверки программы (Telegram поддельный, сеть не нужна).
# Запуск из корня репозитория: sh tests/run.sh [python]   (по умолчанию python3; нужен telethon==1.44.0)
PY=${1:-python3}
ROOT=$(cd "$(dirname "$0")/.." && pwd)
fail=0
check() {
  name=$1; shift
  out=$($PY -B "$ROOT/tests/$name.py" "$@" 2>&1 | grep -E '^(FAIL|ВСЕ)')
  echo "$name: ${out:-нет результата}"
  case "$out" in *'ВСЕ ПРОВЕРКИ ПРОЙДЕНЫ'*) ;; *) fail=1 ;; esac
}
for t in test_server test_multi test_resolve test_watch test_warm test_monthly test_stats test_scan test_sessions test_hide test_chats test_channels; do check $t "$ROOT/app"; done
check test_candidates "$ROOT/app" "$ROOT/tools"
check test_export_groups "$ROOT/tools"
check test_export_handoff "$ROOT/tools"
[ $fail = 0 ] && echo 'ИТОГ: все проверки пройдены' || echo 'ИТОГ: есть ошибки'
exit $fail
