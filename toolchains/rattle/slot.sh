#!/bin/bash
# RUN_UNDER of bootstrap/steps.sh: at most $SLOTS compiler processes at once (its `compile` starts one per crate).
while :; do
  for ((i = 0; i < ${SLOTS:-4}; i++)); do
    exec {fd}> "/work/slots/$i"
    if flock -n "$fd"; then "$@"; exit $?; fi
    exec {fd}>&-
  done
  sleep 0.2
done
