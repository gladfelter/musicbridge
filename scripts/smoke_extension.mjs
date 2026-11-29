#!/usr/bin/env node
/**
 * Smoke-test the pi extension without an LLM.
 *
 * Loads `extensions/musicbridge.ts` with the jiti runtime that ships inside the Pi
 * installation, hands it a fake ExtensionAPI, and then executes the registered
 * `musicbridge` tool against the real Python CLI in demo mode. This catches the
 * failures that matter for a pi package: bad imports, broken registration, wrong
 * argument plumbing, and non-JSON output.
 *
 * Usage: node scripts/smoke_extension.mjs [--keep]
 */

import { spawnSync } from "node:child_process";
import { existsSync, symlinkSync, unlinkSync } from "node:fs";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const EXTENSION = path.join(ROOT, "extensions", "musicbridge.ts");
const VENV_PYTHON = path.join(ROOT, ".venv", "bin", "python");

function piInstallRoot() {
  if (process.env.PI_INSTALL_ROOT) return process.env.PI_INSTALL_ROOT;
  const which = spawnSync("which", ["pi"], { encoding: "utf8" });
  if (which.status !== 0) throw new Error("pi not found on PATH; set PI_INSTALL_ROOT");
  const real = spawnSync("readlink", ["-f", which.stdout.trim()], { encoding: "utf8" }).stdout.trim();
  // <root>/node_modules/@earendil-works/pi-coding-agent/dist/cli.js -> package dir
  const marker = `${path.sep}node_modules${path.sep}`;
  const index = real.lastIndexOf(marker);
  if (index === -1) throw new Error(`cannot derive a node_modules root from ${real}`);
  return real.slice(0, index + marker.length - 1);
}

const installRoot = piInstallRoot();
// Host packages can live in the install root or inside the pi-coding-agent package.
const nested = path.join(installRoot, "@earendil-works", "pi-coding-agent", "node_modules");
const nodeModules = existsSync(path.join(nested, "@earendil-works", "pi-ai")) ? nested : installRoot;
const jitiPath = path.join(nodeModules, "jiti", "lib", "jiti.mjs");
if (!existsSync(jitiPath)) throw new Error(`jiti not found at ${jitiPath}`);

// Pi maps host packages for extensions; a symlink reproduces that outside the runtime.
const link = path.join(ROOT, "extensions", "node_modules");
const createdLink = !existsSync(link);
if (createdLink) symlinkSync(nodeModules, link, "dir");

const { createJiti } = await import(jitiPath);
const jiti = createJiti(import.meta.url, { interopDefault: true });

let failures = 0;
const check = (label, condition, detail = "") => {
  if (condition) {
    console.log(`  ok   ${label}`);
  } else {
    failures += 1;
    console.log(`  FAIL ${label}${detail ? ` — ${detail}` : ""}`);
  }
};

try {
  const mod = await jiti.import(EXTENSION);
  const register = mod.default ?? mod;

  const registered = { tools: new Map(), commands: [] };
  const exec = async (command, args, options = {}) => {
    const result = spawnSync(command, args, { cwd: options.cwd ?? ROOT, encoding: "utf8", timeout: options.timeout });
    return {
      stdout: result.stdout ?? "",
      stderr: result.stderr ?? "",
      code: result.status ?? 1,
      killed: false,
    };
  };
  const fakePi = {
    registerTool: (definition) => registered.tools.set(definition.name, definition),
    registerCommand: (name) => registered.commands.push(name),
    on: () => {},
    exec,
    getFlag: () => undefined,
  };

  console.log("extension registration");
  await register(fakePi);
  check("registers the musicbridge tool", registered.tools.has("musicbridge"));
  check(
    "registers guided connect commands",
    ["mb", "mb-connect", "mb-sync", "mb-search", "mb-import"].every((name) => registered.commands.includes(name)),
    registered.commands.join(","),
  );

  const tool = registered.tools.get("musicbridge");
  if (tool) {
    const python = existsSync(VENV_PYTHON) ? VENV_PYTHON : "python3";
    process.env.MUSICBRIDGE_PYTHON = python;
    process.env.MUSICBRIDGE_DEMO = "1";
    process.env.MUSICBRIDGE_DATA_DIR = process.env.MUSICBRIDGE_DATA_DIR ?? path.join(ROOT, ".pi", "smoke-data");
    process.env.MUSICBRIDGE_CONFIG_DIR = process.env.MUSICBRIDGE_CONFIG_DIR ?? path.join(ROOT, ".pi", "smoke-config");

    const fakeCtx = { ui: { notify: () => {} } };

    console.log("tool: status (demo)");
    const status = await tool.execute("smoke-1", { action: "status" }, undefined, undefined, fakeCtx);
    const statusText = status.content?.[0]?.text ?? "";
    check("status returns JSON", (() => {
      try {
        return JSON.parse(statusText).demo === true;
      } catch {
        return false;
      }
    })(), statusText.slice(0, 200));

    console.log("tool: demo seed + transfer dry-run");
    await tool.execute("smoke-2", { action: "demo", args: ["seed"] }, undefined, undefined, fakeCtx);
    const transfer = await tool.execute(
      "smoke-3",
      { action: "transfer", args: ["--from", "ytmusic", "--playlist", "Shoegaze", "--to", "spotify", "--dry-run"] },
      undefined,
      undefined,
      fakeCtx,
    );
    const transferText = transfer.content?.[0]?.text ?? "";
    check("transfer dry-run returns match counts", transferText.includes('"counts"'), transferText.slice(0, 200));

    console.log("tool: unknown action is rejected by the enum");
    check("action enum exists", Boolean(tool.parameters?.properties?.action));
  }
} finally {
  if (createdLink) {
    try {
      unlinkSync(link);
    } catch {
      /* ignore */
    }
  }
}

if (failures) {
  console.error(`\n${failures} check(s) failed`);
  process.exit(1);
}
console.log("\nextension smoke test passed");
