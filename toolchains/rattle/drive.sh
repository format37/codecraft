#!/bin/bash
# bootstrap.sh of Rattle, stage by stage, except that a finished stage is not done again after a restart.
set -euo pipefail
cd /work/rattle/rattle
source bootstrap/steps.sh
mkdir -p /work/slots /work/done build/stage{1..5}
export ANTT_CACHE_DIR=$PWD/build/stage1/antt-cache RUN_UNDER=/work/slot.sh
say() { echo "[$(date -u '+%F %T')] $*"; }
stage() {                 # stage NAME COMMAND...
  if [ -e "/work/done/$1" ]; then say "$1: done before"; return; fi
  say "$1: start"; local from=$SECONDS
  "${@:2}"
  touch "/work/done/$1"; say "$1: finished in $(((SECONDS - from) / 60)) min"
}
zero() { build_antt; generate_sources; bootstrap/mounts/generate.sh; }
one() { compile_with_antt build/stage1/bootstrap; }
two() {
  compile_with_prover build/stage1/bootstrap build/stage2
  build_image
  link build/stage1/bootstrap build/stage2 rattle --image $image
}
three() { optimize build/stage2/rattle build/stage3; link build/stage2/rattle build/stage3 rattle --image $image; }
later() {
  optimize build/stage$(($1 - 1))/rattle build/stage$1 -O3 --profile compiler/cli/rattle/profile.txt
  link build/stage$(($1 - 1))/rattle build/stage$1 rattle --image $image
}
last() {
  diff --recursive --brief build/stage4 build/stage5
  install build/stage5/rattle build/rattle
  sha256sum build/rattle
}
stage stage0 zero
stage stage1 one
stage stage2 two
stage stage3 three
stage stage4 later 4
stage stage5 later 5
stage compare last
say "ALL DONE"
