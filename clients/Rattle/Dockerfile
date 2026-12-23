# Not one of the official 2020 clients: ours, for Rattle, Anthropic's Rust-like language (github.com/anthropics/rattle).
# Its compiler takes hours to bootstrap, so it comes built, in an image named after its commit: toolchains/rattle.
FROM ghcr.io/format37/codecraft-rattle:3237c1496bb7
COPY . /project
WORKDIR /project
RUN rattle-build src/main.rt /tmp/aicup2020 && rm /tmp/aicup2020
