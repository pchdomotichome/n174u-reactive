#!/bin/sh
# Devuelve los fans gestionados al modo automatico del chip NCT6799.
for h in /sys/class/hwmon/hwmon*; do
    [ "$(cat "$h/name" 2>/dev/null)" = "nct6799" ] || continue
    echo 5 > "$h/pwm6_enable" 2>/dev/null || true
    echo 5 > "$h/pwm2_enable" 2>/dev/null || true
done
