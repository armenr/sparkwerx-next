# Codex CLI on ARM64 Linux

Run these commands from the repository root on an ARM64 Linux Nix builder.

```sh
nix build --no-update-lock-file .#codex
./result/bin/codex --version
nix build --no-update-lock-file --no-link .#checks.aarch64-linux.codex
```

The check runs the CLI with a fresh home, enables Code Mode for one invocation, verifies that the CLI and both helpers are AArch64 executables, and evaluates JavaScript in the packaged V8 isolate. The inherited voice-runtime check initializes the bundled GStreamer runtime. These tests run without an account, microphone or model request. To start an interactive session, run `./result/bin/codex` and follow its sign-in instructions. [OpenAI CLI guide](https://developers.openai.com/codex/cli/)

## Source and update policy

On November 29, 2026, the native ARM64 Linux build produced Codex CLI 0.172.0. The installed application reported that version. The three executables passed the AArch64 format checks, the Code Mode host returned 42 for `6 * 7` in an isolated JavaScript session, and the voice host initialized its runtime. A clean ARM64 builder restored the complete 144-path package closure from a local cache with networking disabled. Its manifest matched the original build's hashes, sizes and references. The build used the flake's pinned V8 inputs described below. [Native package check](../nix/assistants/check-codex.nix)

On November 29, 2026, OpenAI's stable release was `rust-v0.172.0` at `3d86e43b075adeba2193ec5c22ac92f55afd82e6`. The project's Nixpkgs lock packaged 0.171.0. SparkWerx compiles the CLI, Code Mode host and voice host from the pinned Rust workspace. The override reuses the locked Nixpkgs recipe, its package-layout and voice patches, and its daemon startup policy. The source and Cargo vendor hashes match the Nixpkgs update for this release. [OpenAI release](https://github.com/openai/codex/releases/tag/rust-v0.172.0) · [Nixpkgs update](https://github.com/NixOS/nixpkgs/commit/21db73905ef2c6d6932dea315ba4f6ba390ad43c) · [SparkWerx pins](../nix/assistants/codex-release.json)

The Rust hosts link OpenAI's precompiled `rusty_v8` 152.2.0 ARM64 GNU/Linux archive and use its matching generated bindings. OpenAI's build selects the `ptrcomp_sandbox_release` pair. Its hashes are in the pinned Codex source. The locked Nixpkgs recipe selects Deno's ordinary V8 archive and bindings. The SparkWerx override selects both OpenAI inputs together. The helper test checks the sandbox handshake and the result of evaluating `6 * 7` in a fresh isolate. [Upstream workflow](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/.github/actions/setup-rusty-v8/action.yml) · [Upstream checksums](https://github.com/openai/codex/blob/3d86e43b075adeba2193ec5c22ac92f55afd82e6/third_party/v8/rusty_v8_152_2_0.sha256) · [Override](../nix/assistants/codex.nix)

For an update, resolve the latest stable Rust tag to its commit. Compare the locked Nixpkgs recipe, verify the Cargo lock and V8 release checksums at the new commit, then update the pins and run the ARM64 check. Retire the version override once the locked recipe packages the selected Codex source. Retire the V8 override once the locked recipe supplies the matching sandbox-enabled archive and bindings and passes the same isolate check. [Project dependency and patch policy](dependencies.md)
