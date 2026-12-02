# OpenBitFun in-process Rust SDK

Use `openbitfun-agent` with the `in-process` feature to embed a text-model agent in a Rust application. This is the application-facing entry point for model configuration, tools, approvals, turn results, and saved local sessions. Host implementers who supply their own session and execution ports can use the preview `openbitfun_agent_runtime::sdk` facade with the `agent-runtime` feature. The other runtime modules, record projections, and lower-layer crates serve OpenBitFun assembly and evolve with the product.

Earlier source checkouts used `LocalAgent` and `LocalSession`. Change the Cargo feature from `local` to `in-process` and update Rust imports to `Agent` and `Session`. Existing sessions reopen with the same workspace, data directory, and session ID.

## Crate and feature boundaries for the first release

| Consumer | Entry point | Compatibility scope |
| --- | --- | --- |
| Embedded application | `openbitfun-agent` with `in-process` | The crate-root exports for building agents, supplying models and tools, driving sessions, handling permissions, and inspecting turn outcomes and recovery. The independent consumer exercises this surface by package version. |
| Custom runtime host | `openbitfun-agent-runtime` with `agent-runtime`, via `sdk` | Preview port-backed facade. Host authors supply the session, execution and service implementations. Pin the version while this facade evolves. |
| Product assembly | `records`, `permissions`, `recovery`, the `permissions` and `recovery-records` features, and lower-level crate modules | Shared implementation and persistence helpers. Product and SDK releases must continue to read supported session data even when these Rust helpers change. |

The runtime feature currently brings in the native Hook engine, including Tokio
process support on supported hosts. Its builder and preview facade expose the
hook registry. Embedding a model or tool does not register product hooks. Keep
this dependency explicit for the first release. A future process-free profile
would need to separate the registry contracts from command execution and build
both the embedded consumer and a hook-enabled host independently.

Application tools use `Tool::new` and `ToolContext`. Product-specific command
permission rules, deferred catalog presentation and tool-path guidance belong
to product assembly and its supporting crates. Packaging those crates as
transitive dependencies grants no API stability commitment to their policies.

### Turn control and structured results

Use `session.start_turn(prompt, token).await` for an interactive turn. The
returned `TurnHandle` has its session and turn IDs before the first event is
consumed. Turns on the same session execute serially. A handle can refer to
a turn still waiting for admission. Cancelling it there can return
`TurnOutcome::Cancelled` before a turn record is created.

```rust
use openbitfun_agent::TurnEvent;

let mut turn = session.start_turn(prompt, cancel).await;
while let Some(event) = turn.next_event().await {
    match event {
        TurnEvent::TextDelta { text, .. } => ui.append_answer(&text),
        TurnEvent::ThinkingDelta { kind, text, .. } => ui.append_thinking(kind, &text),
        TurnEvent::PermissionRequested(_) | TurnEvent::Lagged { .. } => {
            // Buffered notifications may refer to requests already answered.
            for request in turn.pending_permissions().await {
                let decision = ui.ask(&request).await?;
                turn.reply(&request.request_id, decision).await?;
            }
        }
        _ => {}
    }
}
let result = turn.wait().await;
```

The event stream orders model output, tool activity and permission decisions
within this execution. Thinking deltas and end markers retain the provider's
optional reasoning kind (summary, reasoning, or unspecified). Model events
carry their round and attempt. Tool argument chunks are display data: append
deltas and replace the buffer on `is_snapshot`. Use the registered permission
request to review the actual validated invocation.

`ToolStarted` follows the durable dispatch marker. Application callbacks can
call `ToolContext::report_progress(message)`. `ToolFinished` reports completion,
failure, rejection, cancellation, a skipped call, an unknown outcome, or a previously recorded
result. Recovery uses `session.start_tool_recovery(turn_id, token).await` with
the original turn ID and a fresh event stream. Reusing a recorded result emits
no new start. Verify an unknown external effect before reconciling it.

A bounded receiver reports missed events with `Lagged`. After refreshing
pending approvals, buffered request notifications may already be stale. If an
application also runs an Agent-wide handler, only the first valid reply wins.
The stream drains and closes on worker exit. `wait()` yields the authoritative
turn result even if the caller missed events. Directly waiting on a turn that
may need permission requires a separate approval handler.

`cancel()` requests cancellation. Dropping the handle or its pending `wait()`
does the same. The worker retains the session writer while cleaning up and
checkpointing. For callers that only need the result, `run`, `run_turn`, and
`recover_tool_turn` use the same worker without allocating an event receiver.

### Request a typed final answer

Choose the output type for each turn. Derive `schemars::JsonSchema` and
`serde::Deserialize` on the result type and its nested types.

```rust
#[derive(serde::Deserialize, schemars::JsonSchema)]
#[serde(deny_unknown_fields)]
struct ReviewReport {
    summary: String,
    findings: Vec<String>,
}

let result = session.run_typed::<ReviewReport>("Summarize your review", cancel).await;
if let TurnOutcome::Completed(report) = result.outcome {
    println!("{} ({} findings)", report.summary, report.findings.len());
}
```

Use `start_typed_turn::<ReviewReport>(prompt, cancel)` to stream text, reasoning,
tool and approval events while the turn runs. Answer pending approvals as for
`start_turn`. Its `TurnHandle<ReviewReport>::wait()` yields the authoritative
result even if the receiver lags. Each model round receives the output schema. Ordinary rounds retain their available tools. Validation uses the final answer from a complete round.
The next ordinary turn requests plain text.

Before admission the SDK compiles the schema with external retrieval disabled.
Local definitions and references are supported. Custom model transports opt in
by returning a `StructuredOutputProvider` from
`ModelProvider::structured_output_with_tools()`. Built-in transports that carry
schemas forward them through the request context. The upstream model must
accept the schema together with tools. For example, strict endpoints may
require closed objects and required properties. The SDK propagates endpoint
errors.

The SDK checks JSON syntax, JSON Schema constraints, and Serde decoding before
persisting a successful turn. By default an invalid answer settles as a failed turn and retains reported usage. Match `error.downcast_ref::<StructuredOutputError>()`
inside `TurnOutcome::Failed(error)` for schema compilation, unsupported
transport, recovery mismatch, interrupted stream, JSON, schema validation or
deserialization errors. A failed persistence operation can still yield
`OutcomeUnknown`. To allow correction, pass `TypedTurnOptions { max_output_retries: 1 }` as the
third argument to `run_typed_with_options::<T>` or
`start_typed_turn_with_options::<T>`. The default is zero. Each correction
receives the preceding answer, validation error, and existing history in the
same turn. It advertises zero tools and rejects unsolicited calls before
dispatch. Reported usage accumulates across attempts. An interrupted stream,
cancellation or storage error ends the turn. Typed tool recovery restores the
original budget from the batch journal (older journals default to zero).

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

The [runnable consumer](smoke/main.rs) includes approval handling and both model paths. Desktop and CLI supply their product tool catalogs, routing, hooks and context-management policies through their existing assembly. Stored sessions with a remote execution target require the owning host.

## Recover an interrupted tool call

After an embedded process exits, reopen the session with the original model and application tools and call `session.tool_recovery().await?`. If it returns `Some(recovery)`, keep the original turn ID. The session holds its writer lease while the application inspects and settles the interruption.

| Recovery state | Application action |
| --- | --- |
| `reconciliation_required` contains a call | Look up the operation in the external system using its session, turn, round, and tool-call IDs. Supply the confirmed result with `session.reconcile_tool_result(&call, value, is_error).await?`. Leave the turn pending if the external outcome is unknown. |
| Calls in `awaiting_approval` | Subscribe to permissions before driving recovery. Each outstanding valid call gets a new one-time approval request, even if the prior process received approval just before it exited. |
| All tool results recorded | Continue the original turn. The model receives the recorded results in call order. |

Drive `session.recover_tool_turn(&recovery.turn_id, token)` alongside the permission handler as for a new turn. It returns the original turn ID, checkpointed usage plus newly reported usage, and a typed outcome. An outstanding ambiguous call returns `TurnOutcome::OutcomeUnknown` before any callback or model request. Repeating a matching reconciliation while the round is pending is safe. Starting a fresh turn is blocked until settlement.

For a typed turn, use `session.start_typed_tool_recovery::<ReviewReport>(&recovery.turn_id, token).await`, answer any pending approvals, then call `wait()`. The SDK compares the generated schema with the original JSON Schema stored in the tool journal before continuing the batch. A different schema or a text recovery request returns `StructuredOutputError::RecoveryMismatch` and leaves the batch pending. Applications reopening a session must supply a type with the same schema and compatible deserialization behavior. Text batches retain their original journal format. Typed batches require a reader that understands journal version 2.

The SDK records dispatch before entering the callback, so an interruption in that small interval also requires reconciliation. Store the invocation identity with each external write, or pass it as the external system’s idempotency key. The originating application owns that lookup. This recovery path covers process exit during a checkpointed tool batch. Missing, inconsistent, or incompatible evidence produces a restore error. Use a product Host with the embedded recovery guard when sharing a data root. It defers opening the session until the originating application settles the turn.

## Check compatibility with the product SDK Host

After building the TypeScript SDK, run these commands in the product checkout with the consumer built above.

```sh
cargo build --locked -p openbitfun-sdk-host-app --bin openbitfun-sdk-host
node sdk/rust/smoke/run.mjs "$work/rehearsal/target/debug/export-consumer" target/debug/openbitfun-sdk-host
pnpm --dir sdk/typescript stage:host ../../target/debug/openbitfun-sdk-host
OPENBITFUN_SMOKE_RUST_CONSUMER="$work/rehearsal/target/debug/export-consumer" pnpm --dir sdk/typescript smoke:node
pnpm --dir sdk/typescript smoke:parity "$work/rehearsal/target/debug/export-consumer"
```

The crash fixtures reopen interrupted embedded sessions in a separate process, count external writes and approval requests, and check product Host access before and after settlement. The TypeScript smoke also checks a live writer conflict and transfers a completed Host session to the independent consumer for a second approved read.

The parity test runs the same scripted model against independent Rust consumer and product Host processes. It cancels a pending approval, then exercises a separate turn where the ticket write succeeds and the tool result cannot be saved. It checks the SDK outcome, persisted turn, model requests, and external ticket count before and after reopening.

The same parity test drops an SSE connection after the caller observes a text prefix. Both SDKs continue from that prefix and preserve it in the reopened transcript. Within one model round, a repeated tool-call ID yields one execution. Two distinct IDs with identical arguments yield two executions. The test checks provider-reported usage across both model requests.

Structured-output parity cases send the same JSON Schema and model responses to both SDKs. They check durable outcomes, usage, bounded correction, cancellation and truncation, and verify that a correction cannot repeat a tool side effect.
