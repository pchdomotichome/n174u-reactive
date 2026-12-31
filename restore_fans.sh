#!/bin/sh
# Devuelve los canales PWM configurados al modo automatico del chip NCT6799.
# Lee fans.case_pwm / fans.cpu_pwm de config.json (fallback 6 / 2).
CFG="${N174U_CONFIG:-/opt/n174u-reactive/config.json}"
CASE=6
CPU=2
if [ -r "$CFG" ]; then
    vals=$(python3 -c 'import json,sys
try:
    f=json.load(open(sys.argv[1])).get("fans", {})
    print(int(f.get("case_pwm", 6)), int(f.get("cpu_pwm", 2)))
except Exception:
    pass' "$CFG" 2>/dev/null)
    if [ -n "$vals" ]; then
        set -- $vals
        CASE="$1"
        CPU="$2"
    fi
fi
for h in /sys/class/hwmon/hwmon*; do
    [ "$(cat "$h/name" 2>/dev/null)" = "nct6799" ] || continue
    echo 5 > "$h/pwm${CASE}_enable" 2>/dev/null || true
    echo 5 > "$h/pwm${CPU}_enable" 2>/dev/null || true
done
