#!/usr/bin/env bash
# Hermetic tests for tests/live/pictures.py: which frames a failed check gets
# and where in the recording they are. No phone and no ffmpeg: the plan is what
# is tested, from the files a run leaves — a clock mapping, the failures it
# wrote, and the actions and captures it stamped.
set -u

ROOT=$(cd "$(dirname "$0")/.." && pwd)
TMP=$(mktemp -d)
trap 'rm -rf "$TMP"' EXIT
PICTURES="$ROOT/tests/live/pictures.py"
RUN=$TMP/run
mkdir -p "$RUN"

pass=0
fail=0
ok() {
  pass=$((pass + 1))
  printf 'ok   %s\n' "$*"
}
bad() {
  fail=$((fail + 1))
  printf 'FAIL %s%s\n' "$*" "${2:+ ($2)}"
}

# One second of video per 1e9 device nanoseconds, starting at 3 s in: the
# arithmetic is then a subtraction, and a frame named at 12.000 s is a claim a
# person can check against the recording.
cat >"$RUN/clock.txt" <<'EOF'
# the phone's clock in the recording
ref_ns 1000000000
offset_s 3.000000000
drift 1.0
EOF

# One failed check in a step from 10 s to 20 s (device seconds since boot), the
# check decided at 15 s: 12.000 s, 17.000 s and 22.000 s in the video.
cat >"$RUN/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
1,plain Save,10000000000,15000000000,20000000000
EOF

cat >"$RUN/actions.csv" <<'EOF'
start_ns,end_ns,kind,detail
500000000,510000000,tap,1 2
11000000000,11100000000,tap,720 1600
14000000000,14100000000,swipe,1300,1200 1300,2200
25000000000,25100000000,tap,1 2
EOF

cat >"$RUN/input.csv" <<'EOF'
start_ns,end_ns,kind,what
16000000000,16100000000,input,text 18099
EOF

cat >"$RUN/ui-index.csv" <<'EOF'
n,device_ns,wall_ms,trigger
1,13000000000,1794795270752,change
2,18000000000,1794795275752,change
3,25000000000,1794795282752,change
EOF

plan=$(python3 "$PICTURES" --plan "$RUN" 2>"$TMP/err")
status=$?
if [ "$status" -eq 0 ]; then
  ok 'the plan is made from the files a run leaves'
else
  bad 'the plan is made from the files a run leaves' "$(cat "$TMP/err")"
fi

name() { # name FRAME -> the second it is taken at
  printf '%s\n' "$plan" | awk -F, -v want="$1" '$1 == want { print $2 }'
}

same() { # same GOT WANT CLAIM
  if [ "$1" = "$2" ]; then ok "$3"; else bad "$3" "got '$1', wanted '$2'"; fi
}

same "$(name frame-1-step-start.png)" 12.000 'the frame at the start of the step'
same "$(name frame-1-check.png)" 17.000 'the frame at the moment the check was decided'
same "$(name frame-1-step-end.png)" 22.000 'and the frame at the end of the step'
same "$(name frame-1-action-2-before.png)" 15.800 'the last action at or before the check'
same "$(name frame-1-input-1-before.png)" 17.800 'the first action after it, typing included'
same "$(name frame-1-capture-1-after.png)" 15.200 'the first capture before it, the screen the check looked at'
same "$(name frame-1-capture-2-after.png)" 20.200 'and the first capture after it'
same "$(name frame-1-action-1-before.png)" '' 'an earlier action in the step is not pictured'
same "$(name frame-1-capture-3-after.png)" '' 'and neither is a capture outside the step'
same "$(printf '%s\n' "$plan" | grep -c .)" 7 'only the bounded handful of frames'

# The gaps are a setting, because a tap stamped when the phone took it and a
# capture stamped after the screen changed are both a moment past the screen.
plan=$(python3 "$PICTURES" --plan "$RUN" --before 0.5 --after 0.1 2>/dev/null)
same "$(name frame-1-action-2-before.png)" 15.500 'how far before an action is a setting'
same "$(name frame-1-capture-1-after.png)" 15.100 'and how far after a capture'

# A long step is the case the bound is for: twenty actions and ten captures in
# one step used to plan a before/after frame for every one of them. The check
# gets the handful that brackets its decision, and the names are still the
# whole-step ranks, so a person can see the decision was the eleventh action.
{
  printf 'start_ns,end_ns,kind,detail\n'
  printf '500000000,510000000,tap,1 2\n'
  for i in $(seq 1 20); do
    ns=$(((30 + i) * 1000000000))
    printf '%s,%s,tap,720 1600\n' "$ns" "$ns"
  done
} >"$RUN/actions.csv"
{
  printf 'n,device_ns,wall_ms,trigger\n'
  for i in $(seq 1 10); do
    ns=$(((30 + 2 * i) * 1000000000))
    printf '%s,%s,1794795270752,change\n' "$i" "$ns"
  done
} >"$RUN/ui-index.csv"
cat >"$RUN/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
9,bounded,30000000000,41500000000,50000000000
EOF
plan=$(python3 "$PICTURES" --plan "$RUN" 2>/dev/null)
same "$(printf '%s\n' "$plan" | grep -c .)" 7 'a step of 20 actions and 10 captures plans the handful, not 30'
same "$(name frame-9-action-11-before.png)" 42.800 'the last action at or before the decision keeps its rank'
same "$(name frame-9-action-12-before.png)" 43.800 'the first action after it'
same "$(name frame-9-capture-1-after.png)" 34.200 'the first capture before it'
same "$(name frame-9-capture-6-after.png)" 44.200 'and the first capture after it'
same "$(name frame-9-action-1-before.png)" '' 'the actions from the middle of the step are left out'
same "$(name frame-9-capture-2-after.png)" '' 'and so are the middle captures'

# A frame is never asked for before the recording begins, nor past its end.
cat >"$RUN/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
2,early,500000000,1000000000,1100000000
EOF
plan=$(python3 "$PICTURES" --plan "$RUN" --before 5 2>/dev/null)
same "$(name frame-2-step-start.png)" 2.500 'a step at the beginning of the run is found'
same "$(name frame-2-action-1-before.png)" 0.000 'and a frame before it is clamped to the first one'
cat >"$RUN/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
2,late,10000000000,15000000000,20000000000
EOF
plan=$(python3 "$PICTURES" --plan "$RUN" --duration 5 2>/dev/null)
same "$(name frame-2-step-end.png)" 4.950 'a frame past the end of a recording is clamped inside its length'

# A failure at the last instant of the recording: the capture is stamped where
# `ffprobe` reports the duration (43.860511 s), just after the decision, and the
# step ends far past it. `-ss <duration>` has no frame to decode, so every
# planned instant stays just inside the file, including the capture's "after"
# offset and the step's end.
cat >"$RUN/clock.txt" <<'EOF'
# the recording's own seconds: a device instant is the instant in the video
ref_ns 0
offset_s 0.000000000
drift 1.0
EOF
cat >"$RUN/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
3,last instant,43000000000,43860000000,60000000000
EOF
cat >"$RUN/actions.csv" <<'EOF'
start_ns,end_ns,kind,detail
EOF
cat >"$RUN/input.csv" <<'EOF'
start_ns,end_ns,kind,what
EOF
cat >"$RUN/ui-index.csv" <<'EOF'
n,device_ns,wall_ms,trigger
1,43861000000,1794795270752,change
EOF
plan=$(python3 "$PICTURES" --plan "$RUN" --duration 43.860511 2>/dev/null)
same "$(name frame-3-capture-1-after.png)" 43.811 'a capture at the recording end is taken just inside the file'
same "$(name frame-3-step-end.png)" 43.811 'and so is an instant well past the end'
if printf '%s\n' "$plan" | awk -F, '$2 + 0 >= 43.860511 || $2 + 0 < 0 { bad = 1 } END { exit bad }'; then
  ok 'every planned instant of a failure at the end is inside the recording'
else
  bad 'every planned instant of a failure at the end is inside the recording' "$plan"
fi

# A sidecar makes every instant exact: `nearest_frame` picks the row, and the
# frame is taken at that row's pts. The run is separate so the old clock-mapped
# plan above stays exactly as it was.
SIDE=$TMP/side
mkdir -p "$SIDE"
cat >"$SIDE/clock.txt" <<'EOF'
# the phone's clock in the recording
ref_ns 1000000000
offset_s 3.000000000
drift 1.0
EOF
cat >"$SIDE/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
1,plain Save,10000000000,15000000000,30000000000
EOF
cat >"$SIDE/actions.csv" <<'EOF'
start_ns,end_ns,kind,detail
11000000000,11100000000,tap,720 1600
14000000000,14100000000,swipe,1300,1200 1300,2200
25000000000,25100000000,tap,1 2
EOF
cat >"$SIDE/input.csv" <<'EOF'
start_ns,end_ns,kind,what
16000000000,16100000000,input,text 18099
EOF
cat >"$SIDE/ui-index.csv" <<'EOF'
n,device_ns,wall_ms,trigger
1,13000000000,1794795270752,change
2,18000000000,1794795275752,change
3,25000000000,1794795282752,change
EOF
cat >"$SIDE/screen.frames.csv" <<'EOF'
# screenstream frame timeline
# recording_from_ns=11800000000
# timescale=90000
number,pts_ms,device_ns
1,11000,12000000000
2,12900,13200000000
3,13300,13800000000
4,14500,15000000000
5,14700,15200000000
6,15300,15800000000
7,17500,18200000000
8,19000,20000000000
EOF

nearest=$(python3 - "$SIDE" "$ROOT/tests/live" <<'PY'
import sys
from pathlib import Path

sys.path.insert(0, sys.argv[2])
import pictures

rows = pictures.read_sidecar(Path(sys.argv[1]))
cases = [
    (12_000_000_000, 11000),   # on a row
    (13_500_000_000, 12900),   # a tie takes the earlier row
    (13_900_000_000, 13300),   # the row after the instant
    (0, 11000),                # before the first row
    (25_000_000_000, 19000),   # past the last row takes the last frame
]
print(",".join(str(pictures.nearest_frame(rows, ns)) for ns, _ in cases))
PY
)
same "$nearest" "11000,12900,13300,11000,19000" \
  'the nearest frame is the row at or beside each instant, clamped at the ends'

plan=$(python3 "$PICTURES" --plan "$SIDE" 2>"$TMP/err")
same "$(printf '%s\n' "$plan" | grep -c .)" 7 'a sidecar run keeps the bounded handful'
same "$(printf '%s\n' "$plan" | cut -d, -f1 | sort | tr '\n' ' ')" \
  'frame-1-action-2-before.png frame-1-capture-1-after.png frame-1-capture-2-after.png frame-1-check.png frame-1-input-1-before.png frame-1-step-end.png frame-1-step-start.png ' \
  'and the #119 names do not change'
same "$(name frame-1-step-start.png)" 11.000 'the frame is the sidecar row, not a clock estimate'
same "$(name frame-1-action-2-before.png)" 13.300 'an action before the check uses the row nearest its offset instant'
same "$(name frame-1-check.png)" 14.500 'the decision instant is the row nearest it'
same "$(name frame-1-capture-1-after.png)" 12.900 'a capture after it is its own row'
same "$(name frame-1-input-1-before.png)" 15.300 'typing included'
same "$(name frame-1-capture-2-after.png)" 17.500 'the first capture after the decision'
same "$(name frame-1-step-end.png)" 19.000 'an instant past the last row is the last frame'

mv "$SIDE/screen.frames.csv" "$TMP/sidecar"
plan=$(python3 "$PICTURES" --plan "$SIDE" 2>"$TMP/err")
same "$(name frame-1-step-start.png)" 12.000 'without a sidecar an older run still maps through clock.txt'
same "$(name frame-1-check.png)" 17.000 'and keeps the old planning'
same "$(printf '%s\n' "$plan" | grep -c .)" 7 'still bounded'

# A green run leaves no failures, and that is nothing to pull, not an error.
cat >"$RUN/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
EOF
out=$(python3 "$PICTURES" --plan "$RUN" 2>"$TMP/err")
if [ "$?" -eq 0 ] && ! printf '%s\n' "$out" | grep -q '^frame-'; then
  ok 'a run with no failures plans no frames'
else
  bad 'a run with no failures plans no frames' "$out $(cat "$TMP/err")"
fi

# Without a clock mapping there is nowhere to look, and it says so.
rm -f "$RUN/clock.txt"
cat >"$RUN/failures.csv" <<'EOF'
check,step,start_ns,fail_ns,end_ns
1,plain Save,10000000000,15000000000,20000000000
EOF
if python3 "$PICTURES" --plan "$RUN" >/dev/null 2>"$TMP/err"; then
  bad 'a run with no clock mapping is refused'
else
  ok 'a run with no clock mapping is refused'
fi
case $(cat "$TMP/err") in
  *'cannot read the clock mapping'*) ok 'and says why' ;;
  *) bad 'and says why' "$(cat "$TMP/err")" ;;
esac

printf '\n%d passed, %d failed\n' "$pass" "$fail"
[ "$fail" -eq 0 ]
