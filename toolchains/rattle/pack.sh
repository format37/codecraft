#!/bin/bash
# After drive.sh: builds the image with the compiler, the compiled standard library and every licence they carry.
# The library's files get the names that `rattle build` looks for beside a crate's .rti (bazel/rules.bzl).
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd) work=${WORK:-$HOME/rattle-build} image=${IMAGE:-ghcr.io/format37/codecraft-rattle}
src=$work/rattle/rattle stage=$work/rattle/rattle/build/stage5 out=$work/image
[ -e "$work/done/compare" ] || { echo "the bootstrap has not finished: $work/done" >&2; exit 1; }
commit=$(git -C "$work/rattle" rev-parse HEAD)

tools() { docker run --rm --user "$(id -u):$(id -g)" -v "$work":/work -e HOME=/work/home -w /work/rattle/rattle rattle-bootstrap-tools "$@"; }
if [ ! -d "$src/build/notices" ]; then
  git -C "$work/rattle" apply --reverse --check "$here/notices.patch" 2>/dev/null || git -C "$work/rattle" apply "$here/notices.patch"
  tools bootstrap/notices.sh
fi

rm -rf "$out"; mkdir -p "$out/library" "$out/licenses"
install -m 755 "$src/build/rattle" "$out/rattle"
for crate in core os access heap global alloc std; do
  cp "$stage/$crate.interface" "$out/library/$crate.rti"
  cp "$stage/$crate.codegen-interface" "$out/library/$crate.rtc"
  cp "$stage/$crate.bodies" "$out/library/$crate.rtb"
  cp "$stage/$crate.object" "$out/library/$crate.rts"
  tools build/rattle export --library-crates core,os,access,heap,global,alloc,std --crate-name $crate \
    --output /work/image/library/$crate.rtg /work/image/library/$crate.rtb
done
cp "$work/rattle/LICENSE" "$work/rattle/NOTICE" "$out/licenses/"
cp -r "$src/build/notices" "$out/licenses/notices"
echo "$commit" > "$out/commit"
tar czf "$work/codecraft-rattle.tar.gz" -C "$out" rattle library licenses commit     # for .github/workflows/rattle.yml
cp "$here/Dockerfile" "$here/rattle-build" "$out/"
docker build -t "$image:${commit:0:12}" --build-arg COMMIT="$commit" "$out"
