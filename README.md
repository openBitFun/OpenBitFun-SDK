# OpenBitFun-SDK

This repository contains the OpenBitFun Rust agent runtime, its in-process Rust SDK, and the TypeScript SDK. During the transition the OpenBitFun product repository builds its own copy of the shared sources. The two checkouts can be built and versioned independently.

| Entry point | What runs |
| --- | --- |
| [Rust](src/crates/assembly/agent/src/lib.rs) | `openbitfun-agent` with the `in-process` feature runs agents in the caller's process. Applications can supply a streaming model, register typed tools, approve calls and reopen saved sessions. |
| [TypeScript](sdk/typescript/README.md) | `@openbitfun/agent-sdk` uses a managed native SDK Host. Its Rust protocol, generated wire bindings and shared TypeScript transport build in this repository. The executable with the full product tool catalog currently comes from OpenBitFun. |

## Build and verify

Use Cargo, Node.js 22.12+ and pnpm 10.15.0. The export and sync scripts use Python 3.11+ or Python 3.9+ with `tomli`. On a machine with the older system Python, run the following once, then activate the environment in each shell.

```sh
python3 -m venv .venv
. .venv/bin/activate
python -m pip install tomli
```

From this repository's root:

```sh
cargo check --locked -p openbitfun-agent --features in-process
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

## Synchronize the two checkouts

Run [tools/sync.py](tools/sync.py) in the SDK repository. It defaults to the sibling `../OpenBitFun`; use `--product /path/to/OpenBitFun` for another checkout. For offline work, add `--offline` with the locked Cargo dependencies cached.

| Command | Effect |
| --- | --- |
| `python3 tools/sync.py status` | Compare the recorded product commit, the current product HEAD and the SDK working tree. Show product changes, SDK changes and edits on both sides. |
| `python3 tools/sync.py from-product --dry-run` | Preview committed product changes and any conflicts. Omit `--dry-run` to apply and advance the recorded revision. |
| `python3 tools/sync.py to-product --dry-run` | Preview shared SDK working-tree edits going to the product, including new nonignored files and deletions. Omit `--dry-run` to apply them to the product working tree. |

**For a product change**, commit it in OpenBitFun, run `from-product`, review the SDK diff, and commit the imported files together with `tools/product-revision`. **For an SDK change**, run `to-product`, review and commit the product diff, then run `from-product` to record that commit. Commit the SDK change and baseline together if they are still pending. Both commands leave staging, commits, branch selection and remote pushes to the developer. Product edits unrelated to the shared code can remain in the working tree.

The scope comes from the product's [Rust exporter](sdk/rust/export.py), plus the SDK Host interface, TypeScript transport, `sdk/rust`, `sdk/typescript` and the shared Cargo configuration. Paths match in both checkouts. The SDK root README, pnpm workspace, JavaScript lockfile and sync tools belong to this repository. Each repository maintains its own JavaScript lockfile when the TypeScript dependencies change. The SDK root Cargo manifest and lockfile are derived from the product workspace. For workspace-wide Rust dependency or member changes, update the product and its export definition first, then import the result.

Inbound sync merges independent text edits against the recorded commit. Overlapping edits, incompatible additions/deletions and binary conflicts stop the whole operation before writing files. To resolve an overlap, compare the SDK file with the base and incoming versions (example below), edit the SDK copy to the agreed result, and run `from-product --resolved <path>` for each resolved file. The flag also accepts an intentional deletion. Outbound sync protects staged and uncommitted product edits on destination paths. If the product has newer shared changes, import them first.

```sh
path=sdk/typescript/src/session.ts
git -C ../OpenBitFun diff "$(cat tools/product-revision)" HEAD -- "$path"
python3 tools/sync.py from-product --resolved "$path" --dry-run
```

Keep the recorded product commit reachable in the product repository. After a rebase, fetch the base if necessary, inspect `status`, then preview `from-product --allow-rebased --dry-run` before applying. To rerun the two-repository sync regression, use `python3 tools/test_sync.py`.
