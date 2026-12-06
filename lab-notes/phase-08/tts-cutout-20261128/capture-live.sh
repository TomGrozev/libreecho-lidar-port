# Read-only poller for the HA reply cutout / no-duck report.
# Run from the host as:
#   A=private/lab/phase-03/session-state/20261114/tmp/lidar-android-tools/usr
#   LD_LIBRARY_PATH=$A/lib $A/bin/adb -s <device> shell 'CAPTURE_SECONDS=900 sh -s' \
#       < private/lab/phase-08/tts-cutout-20261128/capture-live.sh \
#       > private/lab/phase-08/tts-cutout-20261128/capture-$(date +%Y%m%dT%H%M%S).txt 2>&1
#
# Writes nothing on the device: reads status files, /proc, the ALSA PCM status
# and the two logs. One line per sample, plus new log/kernel lines. Every
# timestamp is /proc/uptime (centisecond, boot-relative; the wall clock is
# wrong on this unit).
#
# Fields: u=|esph=<esphomed status json>|eng=<engine status json>|pcm=<alsa
# status, one line>|d=<dmesg line count>|a=<airplayd.log line count>|sm=<system.pcm
# mtime, sub-second>|ep=<esphomed pid state utime stime wchan>|rx=<tcp
# non-listen endpoints with tx_queue:rx_queue>|load=<loadavg>

CAPTURE_SECONDS=${CAPTURE_SECONDS:-900}
end=$(( $(cut -d. -f1 /proc/uptime) + CAPTURE_SECONDS ))
echo "# start u=$(cut -d' ' -f1 /proc/uptime) epoch=$(date +%s) nproc=$(nproc 2>/dev/null) $(uname -r)"
echo "# pcm status/hw_params at start:"
cat /proc/asound/card0/pcm0p/sub0/hw_params 2>&1 | tr '\n' ' '; echo
epid=$(cat /var/run/libreecho-esphomed.pid 2>/dev/null)
lastd=$(dmesg 2>/dev/null | wc -l)
lasta=$(wc -l < /var/log/libreecho-airplayd.log 2>/dev/null)
n=0
while [ "$(cut -d. -f1 /proc/uptime)" -lt "$end" ]; do
  u=$(cut -d' ' -f1 /proc/uptime)
  es=$(cat /run/libreecho/esphome-status.json 2>/dev/null)
  en=$(cat /run/libreecho-audio/status.json 2>/dev/null)
  pcm=$(tr '\n' ' ' < /proc/asound/card0/pcm0p/sub0/status 2>/dev/null)
  m=$(stat -c %y /run/libreecho-audio/system.pcm 2>/dev/null | cut -d' ' -f2)
  ep=$(awk '{print $3, $14, $15}' /proc/$epid/stat 2>/dev/null)
  w=$(cat /proc/$epid/wchan 2>/dev/null)
  rx=$(awk 'NR>1 && $4!="0A" {print $2"<"$3" st="$4" txrx="$5}' /proc/net/tcp | tr '\n' ' ')
  ld=$(cat /proc/loadavg)
  echo "$u|esph=$es|eng=$en|pcm=$pcm|sm=$m|ep=$ep w=$w|rx=$rx|l=$ld"
  n=$((n+1))
  # dmesg has no printk timestamps on this kernel; sample it at ~100 ms and
  # keep only the audio lines, stamped with our own uptime.
  if [ $((n % 4)) -eq 0 ]; then
    nd=$(dmesg 2>/dev/null | wc -l)
    [ "$nd" -lt "$lastd" ] && lastd=0
    if [ "$nd" -gt "$lastd" ]; then
      dmesg 2>/dev/null | tail -n +$((lastd+1)) | grep -E 'tlv320|aic32|audio|snd|asoc|pcm' | sed "s/^/$u|DMESG|/"
      lastd=$nd
    fi
  fi
  na=$(wc -l < /var/log/libreecho-airplayd.log 2>/dev/null)
  if [ "$na" -gt "$lasta" ]; then
    tail -n +$((lasta+1)) /var/log/libreecho-airplayd.log | sed "s/^/$u|AIR|/"
    lasta=$na
  fi
  usleep 50000
done
echo "# end u=$(cut -d' ' -f1 /proc/uptime)"
