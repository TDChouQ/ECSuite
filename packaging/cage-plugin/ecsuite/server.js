#!/usr/bin/env node
// Hands this connection to the MCP server of the ECSuite in ECSUITE_DIR: the packaged program
// (ecsuite-cli.exe) or a source folder with its .venv. The plugin therefore always runs the ECSuite
// that is in that folder. If none is there, it still lists the tools and explains what to fix.
const fs = require("node:fs");
const path = require("node:path");
const readline = require("node:readline");
const { spawn } = require("node:child_process");

function findServer(dir) {
  if (!dir) return null;
  if (/\.exe$/i.test(dir) && fs.existsSync(dir)) return { command: dir, args: ["mcp"] };
  const exe = path.join(dir, "ecsuite-cli.exe");
  if (fs.existsSync(exe)) return { command: exe, args: ["mcp"] };
  if (!fs.existsSync(path.join(dir, "ecsuite", "mcp_server.py"))) return null;
  for (const py of [path.join(dir, ".venv", "Scripts", "python.exe"), path.join(dir, ".venv", "bin", "python")]) {
    if (fs.existsSync(py)) return { command: py, args: ["-m", "ecsuite", "mcp"], cwd: dir };
  }
  return null;
}

const dir = (process.env.ECSUITE_DIR || "").trim().replace(/^"(.*)"$/, "$1");
const found = findServer(dir);

if (found) {
  const child = spawn(found.command, found.args, { cwd: found.cwd, stdio: "inherit", windowsHide: true });
  child.on("error", (err) => { process.stderr.write(`${err.message}\n`); process.exit(1); });
  child.on("exit", (code) => process.exit(code ?? 1));
} else {
  const tools = JSON.parse(fs.readFileSync(path.join(__dirname, "tools.json"), "utf8"));
  const text = `找不到可用的 ECSuite：${dir || "未设置文件夹"}。请在插件设置里填写 ECSuite 文件夹的完整路径：` +
    "下载版是 ecsuite-cli.exe 所在的文件夹，源码版是含 ecsuite 和 .venv 的文件夹。需要 1.13.0 或更新的版本。";
  const answer = (msg) => {
    switch (msg.method) {
      case "initialize":
        return {
          protocolVersion: msg.params?.protocolVersion || "2025-11-25",
          capabilities: { tools: {} },
          serverInfo: { name: "ecsuite", version: require("./extension.json").version },
        };
      case "tools/list": return { tools };
      case "tools/call": return { isError: true, content: [{ type: "text", text }] };
      case "ping": return {};
      default: return null;
    }
  };
  const send = (msg) => process.stdout.write(`${JSON.stringify({ jsonrpc: "2.0", ...msg })}\n`);
  readline.createInterface({ input: process.stdin, crlfDelay: Infinity }).on("line", (line) => {
    if (!line.trim()) return;
    let msg;
    try { msg = JSON.parse(line); } catch { send({ id: null, error: { code: -32700, message: "Parse error" } }); return; }
    if (msg === null || typeof msg !== "object" || !("id" in msg)) return;
    const result = answer(msg);
    send(result === null ? { id: msg.id, error: { code: -32601, message: "Method not found" } } : { id: msg.id, result });
  });
}
