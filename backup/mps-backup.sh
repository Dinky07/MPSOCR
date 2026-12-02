#!/usr/bin/env bash
# Backup of the pipeline to the DS1821+ (rsync over the backup share), with a consistent copy of state.db.
# Writes <pipeline>/backup_status.json for the dashboard and mails on failure. Config: /etc/mps-backup.conf
#   TARGET=/mnt/nas-backup/mps-frigate      MAILTO=dino@miningpressure.co.za
# Replaces /usr/local/sbin/mps-backup.sh (kept as the rollback; md5 432d4e6c153e57cc99ffa78579ab3981).
#
# 843 (Dino 2 Dec 2026): two modes, and it can no longer hang for days on a frozen share (27 Nov: an rsync sat in the
# kernel on a NAS write for days and every run after it was skipped).
#   hourly (mps-backup.timer)          state.db, /srv/ocr/pipeline, the live queues of scans/pipeline (out, failed,
#                                      sync_failed, training, regression, _src, copies, po_check, flags, top-level files),
#                                      the box's config. Skips synced, done, deleted, reports, shrink_backfill and the
#                                      training data: rsync --delete leaves excluded folders alone on the NAS.
#   --full (mps-backup-full.timer)     everything, as the old hourly run did. Waits up to 30 min for an hourly run.
#   Frozen share: a 30 s write test on the share comes first, and every step has a deadline (hourly 25 min a step,
#   50 min a run; full 4 h / 6 h). A step past its deadline is abandoned, not waited for: the run fails and mails.
set -uo pipefail
MODE=hourly; [ "${1:-}" = "--full" ] && MODE=full
CONF=${MPS_BACKUP_CONF:-/etc/mps-backup.conf}; [ -f "$CONF" ] && . "$CONF"
TARGET=${TARGET:-/mnt/nas-backup/mps-frigate}; MAILTO=${MAILTO:-}
ROOT=${ROOT:-/srv/ocr}; PIPE=$ROOT/scans/pipeline; STATUS=$PIPE/backup_status.json; LOG=${LOG:-/var/log/mps-backup.log}
LOCK=${LOCK:-/run/lock/mps-backup.lock}
T0=$(date +%s); NOW=$(date -Is)
if [ "$MODE" = full ]; then STEP_MAX=${FULL_STEP_MAX:-14400}; RUN_MAX=${FULL_RUN_MAX:-21600}
else STEP_MAX=${HOURLY_STEP_MAX:-1500}; RUN_MAX=${HOURLY_RUN_MAX:-3000}; fi

# backup_status.json: same keys as before (at, result, seconds, size_mb, target, message) plus mode and last_full.
# size_mb is measured on full runs only (du over the whole share is slow); hourly runs carry the last figure forward.
status() { python3 - "$NOW" "$1" "$2" "$MODE" "${3:-0}" "${4:-0}" "$TARGET" "$STATUS" <<'PY'
import json,sys
at,res,msg,mode,secs,size,target,path=sys.argv[1:9]
try: old=json.load(open(path))
except Exception: old={}
d={"at":at,"result":res,"mode":mode,"seconds":int(secs),"size_mb":int(size) or int(old.get("size_mb") or 0),
   "target":target,"message":msg[:300],"last_full":old.get("last_full","")}
if mode=="full" and res=="ok": d["last_full"]=at
json.dump(d,open(path,"w"))
PY
  chown dinoc:dinoc "$STATUS" 2>/dev/null; }
fail() { echo "$(date -Is) [$MODE] FAIL: $*" >> "$LOG"; status failed "$*" "$(( $(date +%s) - T0 ))"
  [ -n "$MAILTO" ] && printf 'Subject: [mps-frigate] backup FAILED (%s)\n\n%s\n%s\n' "$MODE" "$NOW" "$*" | sendmail "$MAILTO"
  [ -n "${HAVE_LOCK:-}" ] && rm -f "$LOCK.info"; exit 1; }

# one backup at a time. hourly: skip if busy. full: wait up to 30 min for the hourly run to finish.
# A holder far past its budget is stuck, not busy: fail (and mail) instead of skipping quietly.
exec 9>>"$LOCK"
if ! { [ "$MODE" = full ] && flock -w 1800 9; } && ! flock -n 9; then
  read -r held_since held_mode < <(cat "$LOCK.info" 2>/dev/null || echo "0 ?")
  age=$(( $(date +%s) - ${held_since:-0} ))
  budget=$([ "$held_mode" = full ] && echo 25200 || echo 7200)
  if [ "${held_since:-0}" -gt 0 ] && [ "$age" -gt "$budget" ]; then
    fail "the $held_mode backup started $(date -d @"$held_since" '+%d %b %H:%M') still holds the lock after $((age/60)) min: stuck (frozen share?). Check: ps -eo pid,stat,etime,cmd | grep rsync"
  fi
  echo "$NOW [$MODE] another backup ($held_mode) is running, $((age/60)) min so far; skipped" >> "$LOG"; exit 0
fi
HAVE_LOCK=1; echo "$T0 $MODE" > "$LOCK.info"
echo "$NOW [$MODE] start" >> "$LOG"

# run a command with a deadline and never wait on it past the deadline: a process stuck in the kernel on a frozen
# share ignores every signal, so the script leaves it behind (without the lock) and fails instead of hanging with it
deadline() { local secs=$1 what=$2; shift 2
  "$@" 9>&- </dev/null >>"$LOG" 2>&1 &
  local pid=$! t=0
  while kill -0 "$pid" 2>/dev/null; do
    sleep 2; t=$((t + 2))
    if [ "$t" -ge "$secs" ] || [ $(( $(date +%s) - T0 )) -ge "$RUN_MAX" ]; then
      kill -TERM "$pid" 2>/dev/null; sleep 10; kill -KILL "$pid" 2>/dev/null
      fail "$what: no end after ${t}s, abandoned (share frozen? pid $pid)"
    fi
  done
  wait "$pid"; local rc=$?
  echo "$(date -Is) [$MODE] $what: rc $rc, ${t}s" >> "$LOG"
  return $rc; }
# rsync exit 24 = files vanished while copying (the PC sync moves synced documents out of out/): not a failure
rs() { local what=$1; shift; deadline "$STEP_MAX" "$what" rsync "$@"; local rc=$?; [ "$rc" -eq 0 ] || [ "$rc" -eq 24 ]; }

# 0. is the share there and answering? (everything that touches it runs under a deadline)
deadline 30 "share check" sh -c "mkdir -p '$TARGET/pipeline' '$TARGET/scans-pipeline' '$TARGET/etc' '$TARGET/training-data' '$TARGET/models' && date -Is > '$TARGET/.write-test'" \
  || fail "backup share: cannot write to $TARGET (not mounted, or full?)"

# 1. a consistent copy of the state database (WAL mode: never copy the raw file while the worker runs)
VAC='import sqlite3, sys, os, shutil
src, dst = sys.argv[1], sys.argv[2]
tmp = "/tmp/state.db.backup"
if os.path.exists(tmp): os.remove(tmp)
s = sqlite3.connect(src, timeout=60)
s.execute("VACUUM INTO ?", (tmp,))
s.close()
shutil.copy2(tmp, dst); os.remove(tmp)'
deadline 300 "state.db copy" python3 -c "$VAC" "$ROOT/pipeline/state.db" "$TARGET/pipeline/state.db" || fail "sqlite backup of state.db"
# 2. code + config + worked examples (secrets included: the share is the backup, access-controlled on the NAS)
rs "rsync pipeline" -a --delete --exclude 'state.db*' --exclude '__pycache__' "$ROOT/pipeline/" "$TARGET/pipeline/" || fail "rsync pipeline"
# 3. the queues, results, job lists, training
EX=(--exclude 'in/**' --exclude 'work/**' --exclude '_src/live/**')
[ "$MODE" = hourly ] && EX+=(--exclude '/synced/' --exclude '/done/' --exclude '/deleted/' --exclude '/reports/' --exclude '/shrink_backfill/')
rs "rsync scans/pipeline" -a --delete "${EX[@]}" "$PIPE/" "$TARGET/scans-pipeline/" || fail "rsync scans/pipeline"
# 4. JT / PO labelled data, the LoRA adapters, datasets: these change on training runs, so nightly
if [ "$MODE" = full ]; then
  rs "rsync jt training" -a --delete "$ROOT/scans/training/" "$TARGET/training-data/jt-training/" || fail "rsync jt training"
  rs "rsync jt review" -a --delete "$ROOT/scans/review/" "$TARGET/training-data/jt-review/" || fail "rsync jt review"
  rs "rsync jt output" -a --delete "$ROOT/scans/output/" "$TARGET/training-data/jt-output/" || fail "rsync jt output"
  rs "rsync po_train" -a --delete --exclude '__pycache__' --exclude 'in/**' --exclude 'out_v2*/**' "$ROOT/scans/po_train/" "$TARGET/training-data/po_train/" || fail "rsync po_train"
  rs "rsync models" -a --delete "$ROOT/models/jt-lora-"* "$TARGET/models/" || true
  rs "rsync datasets" -a --delete "$ROOT/datasets/" "$TARGET/datasets/" || fail "rsync datasets"
fi
# 5. the box's configuration (units now include their drop-in folders)
deadline 120 "copy config" sh -c '
  for f in /etc/fstab /etc/samba/smb.conf /etc/mdadm/mdadm.conf /etc/mps-backup.conf /etc/msmtprc /etc/smartd.conf "$1/docker-compose.yml"; do
    [ -f "$f" ] && cp -p "$f" "$2/etc/"; done
  cp -p /etc/systemd/system/mps-*.service /etc/systemd/system/mps-*.timer "$2/etc/"
  for d in /etc/systemd/system/mps-*.service.d; do [ -d "$d" ] && cp -rp "$d" "$2/etc/"; done
  cat /etc/sudoers.d/* > "$2/etc/sudoers.d-all"; true' _ "$ROOT" "$TARGET" || fail "copy config"
# (the git remote itself lives on the NAS at /mnt/nas-backup/git/mps-ocr.git; the box's bare copy is the second remote)
SIZE=0
if [ "$MODE" = full ]; then
  SIZE=$(timeout -k 30 1200 du -sm "$TARGET" 2>/dev/null </dev/null | cut -f1)
fi
SECS=$(( $(date +%s) - T0 ))
status ok "" "$SECS" "${SIZE:-0}"
echo "$(date -Is) [$MODE] ok ${SECS}s ${SIZE:-0}MB" >> "$LOG"
rm -f "$LOCK.info"
