set -ex

if [ "$1" != "base" ]; then
    if [ "$(ls -A /src/)" = my_strategy.rt ]; then
        cp -f /src/my_strategy.rt src/my_strategy.rt
    else
        rm -rf ./*
        cp -rf /src/* ./
    fi
fi

main=src/main.rt
[ -f $main ] || main=main.rt     # a zip of nothing but src/ arrives without the folder
rattle-build $main /output/aicup2020
