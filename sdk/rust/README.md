# OpenBitFun in-process Rust SDK

Use `openbitfun-agent` with the `in-process` feature to embed a text-model agent in a Rust application. This is the application-facing entry point for model configuration, tools, approvals, turn results, and saved local sessions. Host implementers who supply their own session and execution ports can use the preview `openbitfun_agent_runtime::sdk` facade with the `agent-runtime` feature. The other runtime modules, record projections, and lower-layer crates serve OpenBitFun assembly and evolve with the product.

Earlier source checkouts used `LocalAgent` and `LocalSession`. Change the Cargo feature from `local` to `in-process` and update Rust imports to `Agent` and `Session`. Existing sessions reopen with the same workspace, data directory, and session ID.

## Build the independent consumer

From the OpenBitFun checkout, run the following with Rust/Cargo, Node.js and Python 3.11+ (or Python 3.9+ with `tomli`). The temporary volume must record file access times so that the smoke test can distinguish a real read from a denied read.

```sh
work=$(mktemp -d)
python3 sdk/rust/verify.py "$work/rehearsal" --registry
```

The registry rehearsal packages the exported dependency closure with Cargo, stages the archives in a private local registry, then installs `openbitfun-agent` by exact version into a new application. It checks the resolved source of every SDK dependency. Third-party dependencies use the configured Cargo registry. Omit `--registry` to exercise the path-dependency installation.

This produces two sibling workspaces, `OpenBitFun-SDK/` and `consumer/`, and builds the consumer into a new `target/`. Each workspace has its own manifest and lockfile. Use `--offline` when the Cargo registry cache contains the locked dependencies for all target platforms. The rehearsal keeps these workspaces for inspection. The model fixture uses a local HTTP SSE endpoint and needs no API key.

On macOS the consumer build and smoke run under a sandbox that denies access to the original checkout. The smoke process has an empty executable search path and can reach only loopback addresses under that sandbox. On other systems the script checks the Cargo graph and builds in a clean target directory. To verify physical isolation there, copy both workspaces to a machine or container with the checkout unmounted, then build and run the consumer there.

The fixture checks the tool call ID and random file contents in the second model request. It reopens the session in a fresh process and checks that the model receives the saved result without reading the file again. Separate processes test rejection and cancellation before approval. The approved read serves as a positive control for the filesystem access-time checks. A second fixture registers a ticket tool, inspects its approval arguments, and counts writes to a local log. It verifies one write on approval, zero on invalid input, rejection or cancellation, and zero additional writes when a fresh process resumes the saved session. An injected model also exercises the text shortcut, model failure, and a failed session checkpoint.

## Use the crate in another project

From the product root, `python3 sdk/rust/export.py /path/to/new/OpenBitFun-SDK` exports the SDK alone. A sibling Rust project can depend on that workspace directly.

```toml
[dependencies]
openbitfun-agent = { path = "../OpenBitFun-SDK/src/crates/assembly/agent", features = ["in-process"] }
```

1. Call `Agent::open(workspace, data_root, model)` and `create_session(name)`. Persist the returned session ID.
2. Subscribe to `agent.subscribe_permissions()` before driving `session.run(prompt, cancellation_token)`. While the turn is running, match each approval to its session and tool call and use `agent.reply(request_id, reply)`. Model events are available through `session.subscribe_events()`.
3. Drop the session to release its writer. A fresh process can call `restore_session(id)` with the same workspace and data root. A second writer receives `SessionWriteLockError::InUse` while the original writer is active.

Use `AgentBuilder::new(model)` to supply instructions and register application tools alongside the workspace-bound `Read` tool. A tool takes a Serde-deserializable struct deriving `schemars::JsonSchema` (1.x) and returns a serializable value. Use `#[serde(deny_unknown_fields)]` when additional arguments should be rejected. The SDK derives the advertised schema from the input type, deserializes each call, then sends the tool name and original arguments through the permission mailbox. The callback runs after a one-time approval for that call. Its context contains the local workspace, session ID, turn ID, model-round ID, call ID, and cancellation token. Applications own authorization inside their integrations and idempotency of external writes.

```rust
#[derive(serde::Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct TicketArgs {
    ticket: String,
}

let tool = Tool::new("lookup_ticket", "Look up a support ticket",
    move |args: TicketArgs, _ctx| {
        let tickets = tickets.clone();
        async move { tickets.lookup(args.ticket).await }
    })?;
let agent = AgentBuilder::new(model)
    .instructions("Answer support questions using the ticket system.")
    .tool(tool)?
    .open(workspace, data_root)?;
```

Applications can implement `ModelProvider` and use `AgentBuilder::from_provider` to provide one streaming model attempt at a time. Recreate the builder with the desired instructions, model, and callbacks when reopening a session in a new process.

`session.run_turn(prompt, token)` returns a `TurnResult` with the session and turn IDs, the sum of reported round usage (absent when no usage was reported), and a `TurnOutcome`. A completed turn carries text. Cancellation stops further work and may follow previously completed effects. A failed turn carries its error. An unknown outcome requires checking the saved session and any external effects before retrying. `session.run` remains the text-returning shortcut.

The [runnable consumer](smoke/main.rs) includes approval handling and both model paths. Desktop and CLI supply their product tool catalogs, routing, hooks and context-management policies through their existing assembly. Stored sessions needing an interrupted-turn repair or a remote execution target require the owning host.

## Check compatibility with the product SDK Host

After building the TypeScript SDK, run these commands in the product checkout with the consumer built above.

```sh
cargo build --locked -p openbitfun-sdk-host-app --bin openbitfun-sdk-host
pnpm --dir sdk/typescript stage:host ../../target/debug/openbitfun-sdk-host
OPENBITFUN_SMOKE_RUST_CONSUMER="$work/rehearsal/target/debug/export-consumer" pnpm --dir sdk/typescript smoke:node
```

This checks a live writer conflict, then transfers a real Host session to the independent consumer and verifies a second approved read.
