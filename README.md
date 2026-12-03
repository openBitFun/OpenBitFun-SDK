# OpenBitFun-SDK

This repository contains the OpenBitFun Rust agent runtime, its in-process Rust SDK, and the TypeScript SDK. Rust applications and native hosts consume the same versioned SDK packages.

| Entry point | What runs |
| --- | --- |
| [Rust](sdk/rust/README.md) | `obf-agent-runtime` runs agents in the caller's process. Applications can supply a streaming model, register typed tools, approve calls and reopen saved sessions. |
| [TypeScript](sdk/typescript/README.md) | `@openbitfun/agent-sdk` uses a managed native SDK Host. Its Rust protocol, generated wire bindings and shared TypeScript transport build in this repository. The executable with the full product tool catalog currently comes from OpenBitFun. |

## Rust packages

| Package | Purpose |
| --- | --- |
| [`obf-agent-runtime`](src/crates/runtime/README.md) | Application API, execution loop, tools, approvals, durable local sessions and the native Host interface. |
| [`obf-agent-core`](src/crates/core/README.md) | Shared model, stream, event and permission contracts. The `host` feature adds the native service ports. |
| [`obf-agent-providers`](src/crates/providers/README.md) | Built-in model transports, protocol conversion, proxy and TLS support. Enabled by default by the runtime. |

Package the release with `cargo package --locked --workspace --exclude openbitfun-sdk-host`. The Rust publication order is core, providers, runtime. The TypeScript wire generator uses the private workspace member `openbitfun-sdk-host`.

## Build and verify

Use Cargo, Node.js 22.12+ and pnpm 10.15.0. The Rust packaging rehearsal uses Python 3.11+ or Python 3.9+ with `tomli`. On a machine with the older system Python, run the following once, then activate the environment in each shell.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install tomli
```

From this repository's root:

```sh
cargo check --locked -p obf-agent-runtime
python3 sdk/rust/verify.py "$(mktemp -d)/rehearsal" --registry
pnpm install --frozen-lockfile
pnpm --dir sdk/typescript test
```

The Rust rehearsal installs the SDK by version from a temporary registry and tests custom tool approvals, cancellation, typed turn outcomes and cross-process restore. The TypeScript test command regenerates its bindings from `openbitfun-sdk-host` and exercises the client and transport. Both work with this checkout alone.

To exercise or package TypeScript with a real Host, supply a compatible native executable. With sibling checkouts on macOS or Linux, build the product at the [recorded revision](tools/product-revision) and stage its executable as follows. On Windows the executable is `openbitfun-sdk-host.exe`.

```sh
product="$(cd ../OpenBitFun && pwd)"
cargo build --locked --manifest-path "$product/Cargo.toml" -p openbitfun-sdk-host-app --bin openbitfun-sdk-host
pnpm --dir sdk/typescript stage:host "$product/target/debug/openbitfun-sdk-host"
pnpm --dir sdk/typescript smoke:node
pnpm --dir sdk/typescript smoke:consumer
```

The staged executable stays in the ignored local build output. The packaged-consumer test installs the tarball into a temporary application and starts its bundled Host. The TypeScript package remains private.
