# Anthropic's Rattle compiler, built from https://github.com/anthropics/rattle by drive.sh and packed by pack.sh.
# Rattle is under the Apache License 2.0; /opt/rattle/licenses has it and the notices of all it is made from.
FROM debian:trixie-slim
ARG COMMIT
LABEL org.opencontainers.image.source=https://github.com/format37/codecraft \
      org.opencontainers.image.description="The Rattle compiler (github.com/anthropics/rattle), unofficial build" \
      org.opencontainers.image.licenses=Apache-2.0 \
      day.codecraft.rattle.commit=$COMMIT
COPY library /opt/rattle/library
COPY licenses /opt/rattle/licenses
COPY rattle rattle-build /usr/local/bin/
WORKDIR /project
