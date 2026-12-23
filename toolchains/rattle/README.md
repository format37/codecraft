# The Rattle toolchain image

[Rattle](https://github.com/anthropics/rattle), Anthropic's Rust-like language, has no releases: its compiler has to
be bootstrapped from source, which takes hours. We do it once and publish the result as
`ghcr.io/format37/codecraft-rattle:<commit>`. The server builds Rattle strategies in it (`clients/Rattle`), and players
compile with it (`rattle/build.sh` of the starter). It is an unofficial build, and Rattle itself is a research preview.

| File | What it does |
|---|---|
| `start.sh` | Fetches the pinned commit and starts the bootstrap in a container with limited CPU and memory |
| `Dockerfile.bootstrap` | The tools that container needs |
| `drive.sh` | Rattle's own `bootstrap.sh`, stage by stage, so that a restart goes on from the last finished stage |
| `slot.sh` | Keeps the number of compiler processes down on a machine with little memory |
| `pack.sh`, `Dockerfile` | The image: the compiler, the compiled standard library, the licences |
| `notices.patch` | Lets Rattle's script that collects the licences take a crate version withdrawn since its release |
| `rattle-build` | In the image: `rattle-build src/main.rt aicup2020` compiles a program |

Copy the folder to `~/rattle-build` on the machine that builds, run `./start.sh`, follow `docker logs -f
rattle-bootstrap`, then run `./pack.sh`. It builds the image locally and leaves `codecraft-rattle.tar.gz`, from which
`.github/workflows/rattle.yml` publishes it. Programs are compiled with `--unproved`: nothing checks their proofs, so a
strategy with a bug can crash as one in C++ can.
