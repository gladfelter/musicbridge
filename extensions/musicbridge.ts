/**
 * musicbridge — pi extension.
 *
 * A thin, well-behaved wrapper around the `musicbridge` Python CLI. The CLI does the
 * real work (providers, matching, discovery, SQLite); this extension:
 *
 *   1. bootstraps the Python runtime in the package's own `.venv` (once),
 *   2. exposes a `musicbridge` tool so the agent can query the library natively,
 *   3. provides guided `/mb-connect` OAuth commands that surface the confirmation URL
 *      in the TUI instead of dumping it into a wall of terminal text.
 *
 * No processes, sockets or timers start at load time: everything is lazy, so the
 * extension stays cheap in sessions that never touch music.
 */

import { type ExtensionAPI, type ExtensionCommandContext, type ExtensionContext } from "@earendil-works/pi-coding-agent";
import { StringEnum } from "@earendil-works/pi-ai";
import { Type } from "typebox";
import { existsSync, readFileSync, rmSync } from "node:fs";
import { homedir } from "node:os";
import path from "node:path";
import { fileURLToPath } from "node:url";

const ROOT = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "..");
const VENV_PYTHON = path.join(ROOT, ".venv", "bin", "python");
const AUTH_TIMEOUT_MS = 330_000;

type ExecLike = { stdout: string; stderr: string; code: number; killed?: boolean };

let cachedPython: string | null = null;

const sleep = (ms: number) => new Promise((resolve) => setTimeout(resolve, ms));

function tail(text: string, lines = 40): string {
  const all = text.trimEnd().split("\n");
  return all.slice(Math.max(0, all.length - lines)).join("\n");
}

/** Ask the chosen interpreter whether `musicbridge` is importable. */
async function canImport(pi: ExtensionAPI, python: string): Promise<boolean> {
  // Bare interpreter names are resolved by PATH; paths must actually exist.
  if (python.includes("/") && !existsSync(python)) return false;
  try {
    const result = await pi.exec(python, ["-c", "import musicbridge"], { cwd: ROOT, timeout: 20_000 });
    return result.code === 0;
  } catch {
    return false;
  }
}

/**
 * Resolve (and if needed create) the Python environment.
 * Order: MUSICBRIDGE_PYTHON → package `.venv` → system python → create `.venv`.
 */
async function ensureRuntime(pi: ExtensionAPI, ctx: ExtensionContext): Promise<string | null> {
  if (cachedPython) return cachedPython;

  const override = process.env.MUSICBRIDGE_PYTHON;
  if (override && (await canImport(pi, override))) {
    cachedPython = override;
    return override;
  }
  if (await canImport(pi, VENV_PYTHON)) {
    cachedPython = VENV_PYTHON;
    return VENV_PYTHON;
  }
  for (const candidate of ["python3", "python"]) {
    if (await canImport(pi, candidate)) {
      cachedPython = candidate;
      return candidate;
    }
  }

  // First run: build a local venv so we never touch the user's global environment.
  ctx.ui.notify("musicbridge: creating the package virtualenv (one time, ~20s)…", "info");
  const venv = await pi.exec("python3", ["-m", "venv", path.join(ROOT, ".venv")], { cwd: ROOT, timeout: 120_000 });
  if (venv.code !== 0) {
    ctx.ui.notify(`musicbridge: could not create a virtualenv.\n${tail(venv.stderr, 12)}`, "error");
    return null;
  }
  const install = await pi.exec(VENV_PYTHON, ["-m", "pip", "install", "-q", "-e", "."], {
    cwd: ROOT,
    timeout: 600_000,
  });
  if (install.code !== 0) {
    ctx.ui.notify(`musicbridge: pip install failed.\n${tail(install.stderr, 12)}`, "error");
    return null;
  }
  cachedPython = VENV_PYTHON;
  return cachedPython;
}

async function mb(
  pi: ExtensionAPI,
  ctx: ExtensionContext,
  args: string[],
  options: { timeout?: number } = {},
): Promise<ExecLike> {
  const python = await ensureRuntime(pi, ctx);
  if (!python) throw new Error("musicbridge runtime is unavailable");
  return pi.exec(python, ["-m", "musicbridge", ...args], {
    cwd: ROOT,
    timeout: options.timeout ?? 180_000,
  });
}

function resultText(result: ExecLike): string {
  const out = [result.stdout.trim(), result.stderr.trim()].filter(Boolean).join("\n");
  return out || `(exit ${result.code})`;
}

function providerFromArg(raw: string | undefined): "spotify" | "ytmusic" | null {
  const value = (raw || "").trim().toLowerCase();
  if (!value) return null;
  if (value.startsWith("spot")) return "spotify";
  if (value.startsWith("yt") || value.startsWith("you")) return "ytmusic";
  return null;
}

/** Run an auth flow, surfacing the confirmation URL as soon as the CLI publishes it. */
async function runAuth(pi: ExtensionAPI, ctx: ExtensionCommandContext, provider: "spotify" | "ytmusic") {
  const urlFile = path.join(ROOT, ".pi", `auth-url-${provider}.txt`);
  rmSync(urlFile, { force: true });

  const extra: string[] = [];
  if (provider === "spotify") {
    const clientId = await ctx.ui.input("Spotify Client ID (from developer.spotify.com/dashboard):");
    if (!clientId) {
      ctx.ui.notify("cancelled — create the app first, then run /mb-connect spotify again", "warning");
      return;
    }
    extra.push("--client-id", clientId.trim());
  } else {
    const clientId = await ctx.ui.input("Google OAuth Client ID (type: TVs and Limited Input devices):");
    const clientSecret = clientId ? await ctx.ui.input("Google OAuth Client secret:") : undefined;
    if (!clientId || !clientSecret) {
      ctx.ui.notify("cancelled — run `musicbridge setup ytmusic` for the step-by-step walkthrough", "warning");
      return;
    }
    extra.push("--client-id", clientId.trim(), "--client-secret", clientSecret.trim());
  }

  ctx.ui.notify(`musicbridge: waiting for ${provider} confirmation…`, "info");
  const running = mb(
    pi,
    ctx,
    ["auth", provider, ...extra, "--url-file", urlFile],
    { timeout: AUTH_TIMEOUT_MS },
  );

  // Publish the URL while the CLI is still waiting on the callback.
  let announced = false;
  for (let attempt = 0; attempt < 80; attempt++) {
    await sleep(250);
    if (existsSync(urlFile)) {
      const url = readFileSync(urlFile, "utf8").trim();
      if (url) {
        ctx.ui.notify(`Open this to confirm the connection:\n${url}`, "info");
        announced = true;
        break;
      }
    }
  }
  if (!announced) ctx.ui.notify("musicbridge: no confirmation URL appeared yet — check the CLI output", "warning");

  const result = await running;
  rmSync(urlFile, { force: true });
  if (result.code === 0) {
    ctx.ui.notify(`musicbridge: ${provider} connected.\n${tail(result.stdout, 6)}`, "info");
  } else {
    ctx.ui.notify(`musicbridge: ${provider} connection failed.\n${tail(resultText(result), 20)}`, "error");
  }
}

export default function (pi: ExtensionAPI) {
  pi.registerTool({
    name: "musicbridge",
    label: "Music Library",
    description:
      "Query and manage the user's music library across Spotify and YouTube Music: status, local search (FTS5), read-only SQL over playlists and listening history, playlist transfer, similar-track discovery, and sync.",
    promptSnippet:
      "musicbridge: search the local playlist/listening-history library, run read-only SQL, transfer or discover playlists",
    promptGuidelines: [
      "Use musicbridge with action=search or action=sql instead of grepping the SQLite file by hand when the user asks about their music, listening history, or playlists.",
      "Use musicbridge with action=transfer or action=discover when moving or building playlists; pass args like [\"--from\",\"ytmusic\",\"--playlist\",\"Name\",\"--to\",\"spotify\",\"--dry-run\"] and show the user the plan before writing.",
    ],
    parameters: Type.Object({
      action: StringEnum([
        "status",
        "search",
        "sql",
        "playlists",
        "show",
        "stats",
        "sync",
        "import",
        "transfer",
        "discover",
        "doctor",
        "demo",
        "export",
      ] as const),
      args: Type.Optional(
        Type.Array(Type.String(), {
          description:
            "CLI arguments for the action, e.g. [\"glass corridor\"] for search or [\"--from\",\"ytmusic\",\"--playlist\",\"Mix\",\"--to\",\"spotify\",\"--dry-run\"] for transfer.",
        }),
      ),
    }),
    async execute(_toolCallId, params, signal, onUpdate, ctx) {
      const argList = params.args ?? [];
      const jsonActions = new Set(["status", "search", "sql", "stats", "playlists", "show", "transfer", "discover"]);
      const finalArgs = [params.action, ...argList];
      if (jsonActions.has(params.action) && !finalArgs.includes("--json")) finalArgs.push("--json");

      onUpdate?.({ content: [{ type: "text", text: `musicbridge ${params.action}…` }], details: { pending: true } });
      try {
        const result = await mb(pi, ctx, finalArgs, { timeout: 300_000 });
        const text = resultText(result);
        if (signal?.aborted) return { content: [{ type: "text", text: "aborted" }], details: { code: 130 } };
        return {
          content: [{ type: "text", text: result.code === 0 ? text : `musicbridge exited ${result.code}\n${text}` }],
          details: { action: params.action, code: result.code, args: finalArgs },
          isError: result.code !== 0,
        };
      } catch (error) {
        const message = error instanceof Error ? error.message : String(error);
        return { content: [{ type: "text", text: `musicbridge failed: ${message}` }], details: {}, isError: true };
      }
    },
  });

  pi.registerCommand("mb", {
    description: "musicbridge status + next steps",
    handler: async (_args, ctx) => {
      const result = await mb(pi, ctx, ["status"]);
      ctx.ui.notify(resultText(result), result.code === 0 ? "info" : "error");
    },
  });

  pi.registerCommand("mb-connect", {
    description: "Connect Spotify or YouTube Music (/mb-connect spotify|ytmusic)",
    getArgumentCompletions: (prefix: string) =>
      ["spotify", "ytmusic"]
        .filter((name) => name.startsWith(prefix.trim().toLowerCase()))
        .map((name) => ({ value: name, label: name })),
    handler: async (args, ctx) => {
      let provider = providerFromArg(args);
      if (!provider) {
        const choice = await ctx.ui.select("Connect which account?", ["Spotify", "YouTube Music"]);
        if (!choice) return;
        provider = providerFromArg(choice);
      }
      if (!provider) return;
      await runAuth(pi, ctx, provider);
    },
  });

  pi.registerCommand("mb-sync", {
    description: "Sync playlists, liked songs and recent history into the local library",
    handler: async (args, ctx) => {
      const provider = providerFromArg(args) ?? "all";
      ctx.ui.notify(`musicbridge: syncing ${provider}…`, "info");
      const result = await mb(pi, ctx, ["sync", "--provider", provider], { timeout: 600_000 });
      ctx.ui.notify(resultText(result), result.code === 0 ? "info" : "error");
    },
  });

  pi.registerCommand("mb-search", {
    description: "Search the local library (/mb-search <words>)",
    handler: async (args, ctx) => {
      const query = (args || "").trim();
      if (!query) {
        ctx.ui.notify("usage: /mb-search <words>", "warning");
        return;
      }
      const result = await mb(pi, ctx, ["search", query]);
      ctx.ui.notify(resultText(result), result.code === 0 ? "info" : "error");
    },
  });

  pi.registerCommand("mb-import", {
    description: "Import a full-history export (/mb-import spotify-history|google-takeout <path>)",
    handler: async (args, ctx) => {
      const [kind, ...paths] = (args || "").trim().split(/\s+/);
      if (!kind || paths.length === 0) {
        ctx.ui.notify(
          "usage: /mb-import spotify-history <dir>  |  /mb-import google-takeout <watch-history.json>",
          "warning",
        );
        return;
      }
      const expanded = paths.map((p) => (p.startsWith("~") ? path.join(homedir(), p.slice(1)) : p));
      const result = await mb(pi, ctx, ["import", kind, ...expanded], { timeout: 900_000 });
      ctx.ui.notify(resultText(result), result.code === 0 ? "info" : "error");
    },
  });

}
