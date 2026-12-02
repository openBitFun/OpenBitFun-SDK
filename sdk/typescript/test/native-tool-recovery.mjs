// Run against a built product Host. Each restart owns a fresh stdio connection.
import assert from "node:assert/strict";
import { spawn } from "node:child_process";
import { once } from "node:events";
import { createServer } from "node:http";
import { mkdir, mkdtemp, readFile, readdir, rename, rm, stat, utimes, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { setTimeout as delay } from "node:timers/promises";
import { resolveHostPath } from "../dist/sdk/typescript/src/internal/host-path.js";
import { createAgentClient } from "../dist/sdk/typescript/src/internal/client.js";

const executable = process.argv[2] ? resolve(process.argv[2]) : resolveHostPath();
for (const cut of ["awaiting", "approved", "after-effect", "saved", "prefix", "prefix-effect", "twice", "legacy", "mismatch"]) await exercise(cut);

async function exercise(cut) {
  const ambiguous = cut === "after-effect" || cut === "prefix-effect";
  const root = await mkdtemp(join(tmpdir(), "native-recovery-"));
  const workspace = join(root, "workspace");
  const proof = join(workspace, "proof.txt");
  const tickets = join(workspace, "tickets");
  const config = join(workspace, ".openbitfun", "config");
  await mkdir(config, { recursive: true });
  await writeFile(join(config, "tool_permissions.json"), JSON.stringify({
    rules: [{ action: "read", resource: "*", effect: "ask" }],
  }));
  await writeFile(proof, "unique proof");
  await utimes(proof, new Date(2000, 0), new Date());
  const before = (await stat(proof)).atimeMs;
  let requests = 0, results = 0, approvals = 0, fault, child, exited;
  // Obstruct only the atomic dispatch write while delivering the approval.
  // This makes the approved-before-dispatch cut deterministic on every scheduler.
  let journal;
  async function journalPath(id) {
    const projects = join(root, "home", "projects");
    for (const project of await readdir(projects)) {
      const path = join(projects, project, "sessions", id, "native-tool-round.json");
      if (await stat(path).catch(() => undefined)) return path;
    }
    throw new Error("missing native journal for " + id);
  }
  let stopAtCheckpoint;
  const checkpoint = new Promise(resolve => { stopAtCheckpoint = resolve; });
  const server = createServer(async (req, res) => {
    try {
      let wire = "";
      for await (const part of req) wire += part;
      const body = JSON.parse(wire);
      let delta = { role: "assistant", content: "fixture reply" }, finish = "stop";
      if (body.tools?.some(t => t.function.name === "Read")) {
        requests++;
        const result = body.messages.find(m => m.tool_call_id === "native-call");
        if (result) {
          results++;
          if (cut === "saved" && results === 1) { stopAtCheckpoint(); return; }
          if (cut === "prefix") {
            const tools = body.messages.filter(m => m.role === "tool");
            assert.deepEqual(tools.map(m => m.tool_call_id), ["native-call", "read-proof"]);
            assert.match(JSON.stringify(tools[1].content), /unique proof/);
          } else if (cut === "prefix-effect") {
            const tools = body.messages.filter(m => m.role === "tool");
            assert.deepEqual(tools.map(m => m.tool_call_id), ["read-first", "native-call"]);
            assert.match(JSON.stringify(tools[0].content), /unique proof/);
            assert.match(JSON.stringify(tools[1].content), /confirmed ticket/);
          } else assert.match(JSON.stringify(result.content), /unique proof|confirmed ticket/);
        } else {
          assert.equal(requests, 1, "model regenerated a recorded invocation");
          const effect = ambiguous;
          delta = { role: "assistant", tool_calls: [{
            index: 0, id: "native-call", type: "function", function: {
              name: effect ? "ExecCommand" : "Read",
              arguments: JSON.stringify(effect
                ? { cmd: "node -e \"require('node:fs').appendFileSync('tickets', 'ticket'); setTimeout(() => {}, 8000)\"", yield_time_ms: 10000 }
                : { file_path: "proof.txt" }),
            },
          }] };
          if (cut === "prefix") {
            delta.tool_calls[0].function = { name: "ExecCommand",
              arguments: JSON.stringify({ cmd: "node -e \"require('node:fs').appendFileSync('tickets', 'ticket')\"" }) };
            delta.tool_calls.push({ index: 1, id: "read-proof", type: "function",
              function: { name: "Read", arguments: JSON.stringify({file_path: "proof.txt"}) } });
          }
          if (cut === "prefix-effect") {
            delta.tool_calls[0].index = 1;
            delta.tool_calls.unshift({ index: 0, id: "read-first", type: "function",
              function: { name: "Read", arguments: JSON.stringify({file_path: "proof.txt"}) } });
          }
          finish = "tool_calls";
        }
      }
      res.writeHead(200, { "content-type": "text/event-stream" });
      for (const [part, reason] of [[delta, null], [{}, finish]]) {
        res.write("data: " + JSON.stringify({ id: "fixture", object: "chat.completion.chunk",
          model: "fixture", choices: [{ index: 0, delta: part, finish_reason: reason }] }) + "\n\n");
      }
      res.end("data: [DONE]\n\n");
    } catch (error) { fault = error; res.destroy(); }
  });
  server.listen(0, "127.0.0.1");
  await once(server, "listening");
  const model = { provider: "openai", model: "fixture", apiKey: "fixture",
    baseUrl: "http://127.0.0.1:" + server.address().port + "/v1" };

  async function start() {
    const home = join(root, "home"), user = join(root, "user");
    child = spawn(executable, [], { cwd: workspace, windowsHide: true, stdio: ["pipe", "pipe", "pipe"],
      env: { PATH: process.env.PATH, SystemRoot: process.env.SystemRoot, HOME: home,
        USERPROFILE: home, APPDATA: user, XDG_CONFIG_HOME: user, OPENBITFUN_E2E_STORAGE_GUARD: "1",
        OPENBITFUN_E2E_USER_ROOT: user, OPENBITFUN_E2E_HOME: home } });
    child.stderr.resume();
    exited = once(child, "exit");
    return createAgentClient({ readable: child.stdout, writable: child.stdin,
      close: async () => { child.stdin.end(); await exited; } }, { cwd: workspace, model });
  }

  let client, timer;
  const deadline = new Promise((_, reject) => {
    timer = setTimeout(() => reject(fault ?? new Error("timed out at " + cut)), 30000);
  });
  async function check() {
    client = await start();
    assert.equal(await client.supportsNativeToolBatchRecovery(), true);
    const original = await client.sessions.create({ sessionName: "native recovery" });
    const query = await original.startTurn({ prompt: "Exercise the recovery fixture" });
    const consume = async (query, interrupt) => {
      // Query's iterator.return() cancels the turn. Leave it attached until the
      // process is killed so this exercises a crash rather than a cancellation.
      const events = query[Symbol.asyncIterator]();
      for (;;) {
        const { done, value: item } = await events.next();
        if (done) return;
        if (item.type !== "permission_request") continue;
        approvals++;
        if (cut === "prefix" && item.toolCallId === "read-proof" && interrupt) {
          stopAtCheckpoint();
          return;
        }
        if (interrupt && ["awaiting","twice","legacy","mismatch"].includes(cut)) { stopAtCheckpoint(); return; }
        if (interrupt && cut === "approved") {
          journal = await journalPath(original.id);
          await rename(journal, journal + ".saved");
          await mkdir(journal);
          await writeFile(join(journal, "obstruction"), "");
        }
        await query.respondPermission(item.requestId, { decision: "allow_once" });
        if (interrupt && cut === "approved") { stopAtCheckpoint(); return; }
      }
    };
    const finished = query.result().catch(() => undefined);
    const draining = consume(query, true).catch(() => undefined);
    if (ambiguous) {
      while (!(await stat(tickets).catch(() => undefined))?.size) await delay(10);
    } else await checkpoint;
    child.kill("SIGKILL");
    await Promise.all([exited, draining, finished]);
    await client.close().catch(() => {});
    if (cut === "approved") {
      await rm(journal, { recursive: true });
      await rename(journal + ".saved", journal);
    }
    if (cut === "legacy") await rm(await journalPath(original.id));
    if (cut === "mismatch") {
      const path = await journalPath(original.id);
      const evidence = JSON.parse(await readFile(path, "utf8"));
      evidence.calls[0].arguments.file_path = "different.txt";
      await writeFile(path, JSON.stringify(evidence));
    }
    const interruptedApprovals = approvals;
    if (["awaiting","approved","twice","legacy","mismatch"].includes(cut)) assert.equal((await stat(proof)).atimeMs, before);
    if (cut === "saved" || cut === "prefix-effect") {
      assert.notEqual((await stat(proof)).atimeMs, before);
      await utimes(proof, new Date(2000, 0), new Date());
    }
    if (cut === "approved") {
      // An intervening allow rule cannot consume the previous process's approval.
      await writeFile(join(config, "tool_permissions.json"), JSON.stringify({
        rules: [{ action: "read", resource: "*", effect: "allow" }],
      }));
    }
    const previousRequests = requests;
    client = await start();
    let session = await client.sessions.resume(original.id);
    if (cut === "legacy" || cut === "mismatch") {
      await assert.rejects(session.toolRecovery(), cut === "legacy" ? /no durable tool dispatch evidence/ : /arguments do not match/);
      assert.equal(previousRequests, requests);
      assert.equal((await stat(proof)).atimeMs, before);
      await client.close();
      console.log("native crash recovery (" + cut + "): PASS");
      return;
    }
    let status = await session.toolRecovery();
    if (cut === "prefix") {
      assert.equal(await readFile(tickets, "utf8"), "ticket");
      assert.equal((await stat(proof)).atimeMs, before);
      assert.deepEqual(status.awaitingApproval.map(call => call.toolCallId), ["read-proof"]);
      assert.equal(status.reconciliationRequired, null);
    }
    await assert.rejects(session.startTurn({ prompt: "Do not replace the unfinished turn" }), /requires recovery/);
    if (cut === "twice") {
      const old = status;
      const first = await session.recoverToolTurn(status);
      const interrupted = first.result().catch(() => undefined);
      const events = first[Symbol.asyncIterator]();
      for (;;) {
        const next = await events.next();
        assert.equal(next.done, false);
        if (next.value.type === "permission_request") break;
      }
      approvals++;
      child.kill("SIGKILL");
      await Promise.all([exited, interrupted]);
      await client.close().catch(() => {});
      client = await start();
      session = await client.sessions.resume(original.id);
      status = await session.toolRecovery();
      assert.equal(status.executionGeneration, old.executionGeneration + 1);
      await assert.rejects(session.recoverToolTurn(old), /stale/i);
    }
    await assert.rejects(session.recoverToolTurn({ ...status, roundId: "stale" }), /stale/i);
    assert.equal(status.turnId, query.turn.id);
    if (ambiguous) {
      assert.equal((await readFile(tickets, "utf8")).trim(), "ticket");
      assert.equal(status.reconciliationRequired.toolCallId, "native-call");
      await assert.rejects(session.recoverToolTurn(status), /reconcil/i);
      const wrong = { ...status.reconciliationRequired, toolCallId: "wrong" };
      await assert.rejects(session.reconcileToolResult(wrong, "confirmed ticket", false), /does not match/);
      await session.reconcileToolResult(status.reconciliationRequired, "confirmed ticket", false);
      await session.reconcileToolResult(status.reconciliationRequired, "confirmed ticket", false);
    }
    assert.equal(requests, previousRequests);
    const recovered = await session.recoverToolTurn(status);
    await consume(recovered, false);
    const result = await recovered.result();
    assert.equal(result.status, "completed");
    assert.equal(result.turnId, query.turn.id);
    assert.equal(requests, previousRequests + 1);
    assert.equal(approvals - interruptedApprovals, cut === "twice" ? 2 : ["awaiting","approved","prefix"].includes(cut) ? 1 : 0);
    if (ambiguous) assert.equal((await readFile(tickets, "utf8")).trim(), "ticket");
    else if (cut === "saved") assert.equal((await stat(proof)).atimeMs, before);
    else assert.notEqual((await stat(proof)).atimeMs, before);
    if (cut === "prefix-effect") assert.equal((await stat(proof)).atimeMs, before);
    if (cut === "prefix") assert.equal(await readFile(tickets, "utf8"), "ticket");
    assert.equal(await session.toolRecovery(), null);
    await client.close();
    if (fault) throw fault;
    console.log("native crash recovery (" + cut + "): PASS");
  }
  try {
    await Promise.race([check(), deadline]);
  } finally {
    clearTimeout(timer);
    if (child && child.exitCode === null && child.signalCode === null) child.kill("SIGKILL");
    await exited;
    server.closeAllConnections();
    server.close();
    await rm(root, {recursive: true, force: true});
  }
}
