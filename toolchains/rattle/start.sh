#!/bin/bash
# On the node: fetch the pinned source, build the tool image, start the bootstrap in a capped container.
set -euo pipefail
cd ~/rattle-build
commit=3237c1496bb7566637d2bacf51c67d8c984d4e56
if [ ! -d rattle/.git ]; then git init -q rattle; git -C rattle remote add origin https://github.com/anthropics/rattle.git; fi
git -C rattle fetch -q --depth 1 origin $commit
git -C rattle checkout -q --force $commit
[ "$(git -C rattle rev-parse HEAD)" = $commit ]
docker build -q -t rattle-bootstrap-tools - < Dockerfile
docker rm -f rattle-bootstrap 2>/dev/null || true
# ladder games come first: 1/8 of their CPU weight, two cores never touched, and first in line for the OOM killer
docker run -d --name rattle-bootstrap --user "$(id -u):$(id -g)" -v "$PWD":/work -e HOME=/work/home \
  -e JOBS="${JOBS:-4}" -e JOB_MEMORY="${JOB_MEMORY:-3}" -e SLOTS="${SLOTS:-3}" \
  --cpuset-cpus=0-5 --cpu-shares=128 --memory="${MEMORY:-11g}" --memory-swap=-1 --oom-score-adj=800 \
  --security-opt no-new-privileges --cap-drop ALL \
  rattle-bootstrap-tools bash -c 'mkdir -p /work/home && exec bash /work/drive.sh'
