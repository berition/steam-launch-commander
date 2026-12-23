export function quoteWrapperPath(wrapperPath: string): string {
  if (/\s/.test(wrapperPath) && !(wrapperPath.startsWith('"') && wrapperPath.endsWith('"'))) {
    return `"${wrapperPath}"`;
  }
  return wrapperPath;
}

export function isAlreadyWrapped(existing: string, wrapperPath: string): boolean {
  if (!existing) return false;
  if (wrapperPath && existing.includes(wrapperPath)) return true;
  return /(?:^|[\s/"'])steam-launch-commander(?:[\s"']|$)/.test(existing);
}

/**
 * Build Steam launch options that invoke steam-launch-commander by full path
 * while preserving any existing per-game Steam launch options.
 */
export function buildWrappedLaunchOptions(existing: string, wrapperPath: string): string {
  const trimmed = (existing || "").trim();
  if (isAlreadyWrapped(trimmed, wrapperPath)) {
    return trimmed;
  }
  const quoted = quoteWrapperPath(wrapperPath);
  if (!trimmed) {
    return `${quoted} %command%`;
  }
  if (trimmed.includes("%command%")) {
    return trimmed.replace("%command%", `${quoted} %command%`);
  }
  return `${quoted} %command% ${trimmed}`;
}

function escapeRegExp(value: string): string {
  return value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
}

/**
 * Strip a steam-launch-commander wrapper invocation from a Steam launch options
 * string while preserving the game's original options.
 */
export function stripWrappedLaunchOptions(existing: string, wrapperPath = ""): string {
  const trimmed = (existing || "").trim();
  if (!trimmed || !isAlreadyWrapped(trimmed, wrapperPath)) {
    return trimmed;
  }

  const patterns: RegExp[] = [];
  if (wrapperPath) {
    const escaped = escapeRegExp(wrapperPath);
    patterns.push(new RegExp(`(?:"${escaped}"|'${escaped}'|${escaped})\\s+(?=%command%)`, "g"));
    patterns.push(new RegExp(`(?:"${escaped}"|'${escaped}'|${escaped})`, "g"));
  }
  // Match any quoted or unquoted path ending in steam-launch-commander, or bare command
  patterns.push(/(?:"[^"]*steam-launch-commander"|'[^']*steam-launch-commander'|\S*steam-launch-commander)\s+(?=%command%)/g);
  patterns.push(/(?:^|\s)(?:"[^"]*steam-launch-commander"|'[^']*steam-launch-commander'|\S*steam-launch-commander)(?=\s|$)/g);

  let stripped = trimmed;
  for (const re of patterns) {
    const next = stripped.replace(re, " ").replace(/\s+/g, " ").trim();
    if (next !== stripped) {
      stripped = next;
      if (!isAlreadyWrapped(stripped, wrapperPath)) {
        break;
      }
    }
  }

  // If the original options had no %command%, wrapping turned "args" into "<wrapper> %command% args"
  // or "" into "<wrapper> %command%". Removing the wrapper leaves "%command%" or "%command% args".
  if (stripped === "%command%") {
    return "";
  }
  if (stripped.startsWith("%command% ")) {
    return stripped.slice("%command% ".length).trim();
  }
  return stripped;
}

export interface HookBackupRecord {
  app_id: number;
  original_options: string;
  is_shortcut: boolean;
}

export interface LaunchHookHost {
  wrapperPath: string;
  restoreTimeoutMs?: number;
  getCachedLaunchOptions(appId: number): string | null;
  requestAppDetails(appId: number, onDetails: (launchOptions: string) => void): () => void;
  isShortcut(appId: number): boolean;
  setLaunchOptions(appId: number, launchOptions: string, isShortcut: boolean): void;
  saveBackup(appId: number, originalOptions: string, isShortcut: boolean): void | Promise<unknown>;
  clearBackup(appId: number): void | Promise<unknown>;
  listBackups(): Promise<HookBackupRecord[]>;
  setTimeoutFn?: (cb: () => void, ms: number) => unknown;
  clearTimeoutFn?: (handle: unknown) => void;
}

interface ActiveHook {
  appId: number;
  originalOptions: string;
  wrappedOptions: string;
  isShortcut: boolean;
  actionIds: Set<number>;
  timer: unknown;
}

const TERMINAL_TASKS = new Set(["Completed", "Failed", "Cancelled"]);

/**
 * Per-launch wrap-and-restore controller.
 *
 * Applies steam-launch-commander %command% only when a game launches, and
 * restores the game's original launch options as soon as the launch action
 * finishes, fails, cancels, spawns the game process, times out, or unmounts.
 */
export class LaunchHookController {
  private readonly host: LaunchHookHost;
  private readonly activeHooks = new Map<number, ActiveHook>();
  private readonly actionToApp = new Map<number, number>();
  private readonly pendingDetails = new Map<number, { appId: number; unregister: () => void }>();
  private readonly setTimer: (cb: () => void, ms: number) => unknown;
  private readonly clearTimer: (handle: unknown) => void;
  private readonly restoreTimeoutMs: number;

  constructor(host: LaunchHookHost) {
    this.host = host;
    this.restoreTimeoutMs = host.restoreTimeoutMs ?? 60_000;
    this.setTimer = host.setTimeoutFn ?? ((cb, ms) => setTimeout(cb, ms));
    this.clearTimer = host.clearTimeoutFn ?? ((handle) => clearTimeout(handle as ReturnType<typeof setTimeout>));
  }

  getActiveCount(): number {
    return this.activeHooks.size;
  }

  hasActiveHook(appId: number): boolean {
    return this.activeHooks.has(appId);
  }

  async restoreCrashBackups(): Promise<number> {
    let restored = 0;
    let backups: unknown;
    try {
      backups = await this.host.listBackups();
    } catch {
      return 0;
    }
    // Millennium's Lua host serializes an empty Lua table as a JSON object {},
    // so a start with no leftover backups arrives as a non-array. Treat that as none.
    if (!Array.isArray(backups)) {
      return 0;
    }
    for (const record of backups as HookBackupRecord[]) {
      const appId = Number(record?.app_id);
      if (!Number.isFinite(appId) || appId <= 0) continue;
      if (this.activeHooks.has(appId)) continue;
      try {
        this.host.setLaunchOptions(appId, record.original_options || "", Boolean(record.is_shortcut));
        restored += 1;
      } catch {
        // continue restoring other backups
      }
      void Promise.resolve(this.host.clearBackup(appId)).catch(() => undefined);
    }
    return restored;
  }

  onGameActionStart(actionId: number, appId: number, action?: string): void {
    if (action && action !== "LaunchApp") return;
    if (!Number.isFinite(appId) || appId <= 0) return;

    this.actionToApp.set(actionId, appId);

    const existingHook = this.activeHooks.get(appId);
    if (existingHook) {
      existingHook.actionIds.add(actionId);
      return;
    }

    const cached = this.host.getCachedLaunchOptions(appId);
    if (cached !== null) {
      this.applyForLaunch(actionId, appId, cached);
      return;
    }

    const unregister = this.host.requestAppDetails(appId, (launchOptions: string) => {
      const pending = this.pendingDetails.get(actionId);
      if (!pending) return;
      this.pendingDetails.delete(actionId);
      try {
        pending.unregister();
      } catch {
        // ignore unregister errors
      }
      if (!this.actionToApp.has(actionId)) {
        return;
      }
      this.applyForLaunch(actionId, appId, launchOptions);
    });
    this.pendingDetails.set(actionId, { appId, unregister });
  }

  private applyForLaunch(actionId: number, appId: number, existingOptions: string): void {
    const existingHook = this.activeHooks.get(appId);
    if (existingHook) {
      existingHook.actionIds.add(actionId);
      return;
    }

    if (isAlreadyWrapped(existingOptions, this.host.wrapperPath)) {
      return;
    }

    const wrapped = buildWrappedLaunchOptions(existingOptions, this.host.wrapperPath);
    if (wrapped === (existingOptions || "").trim()) {
      return;
    }

    const shortcut = this.host.isShortcut(appId);
    const timer = this.setTimer(() => {
      this.restoreApp(appId);
    }, this.restoreTimeoutMs);

    this.activeHooks.set(appId, {
      appId,
      originalOptions: existingOptions,
      wrappedOptions: wrapped,
      isShortcut: shortcut,
      actionIds: new Set([actionId]),
      timer,
    });

    void Promise.resolve(this.host.saveBackup(appId, existingOptions, shortcut)).catch(() => undefined);

    try {
      this.host.setLaunchOptions(appId, wrapped, shortcut);
    } catch {
      this.clearTimer(timer);
      this.activeHooks.delete(appId);
      void Promise.resolve(this.host.clearBackup(appId)).catch(() => undefined);
    }
  }

  onGameActionTaskChange(actionId: number, taskName: string): void {
    if (TERMINAL_TASKS.has(taskName)) {
      this.finishAction(actionId);
    }
  }

  onGameActionShowError(actionId: number): void {
    this.finishAction(actionId);
  }

  onGameActionEnd(actionId: number): void {
    this.finishAction(actionId);
  }

  onAppRunning(appId: number): void {
    if (!Number.isFinite(appId) || appId <= 0) return;
    if (this.activeHooks.has(appId)) {
      this.restoreApp(appId);
    }
  }

  private finishAction(actionId: number): void {
    const pending = this.pendingDetails.get(actionId);
    if (pending) {
      this.pendingDetails.delete(actionId);
      try {
        pending.unregister();
      } catch {
        // ignore unregister errors
      }
    }

    const appId = this.actionToApp.get(actionId);
    this.actionToApp.delete(actionId);
    if (appId === undefined) return;

    const hook = this.activeHooks.get(appId);
    if (!hook) return;
    hook.actionIds.delete(actionId);
    if (hook.actionIds.size === 0) {
      this.restoreApp(appId);
    }
  }

  restoreApp(appId: number): boolean {
    const hook = this.activeHooks.get(appId);
    if (!hook) return false;

    this.clearTimer(hook.timer);
    this.activeHooks.delete(appId);
    for (const actionId of hook.actionIds) {
      this.actionToApp.delete(actionId);
    }

    try {
      this.host.setLaunchOptions(appId, hook.originalOptions, hook.isShortcut);
    } finally {
      void Promise.resolve(this.host.clearBackup(appId)).catch(() => undefined);
    }
    return true;
  }

  restoreAllActive(): number {
    for (const pending of this.pendingDetails.values()) {
      try {
        pending.unregister();
      } catch {
        // ignore unregister errors
      }
    }
    this.pendingDetails.clear();
    this.actionToApp.clear();

    let restored = 0;
    for (const appId of Array.from(this.activeHooks.keys())) {
      if (this.restoreApp(appId)) {
        restored += 1;
      }
    }
    return restored;
  }

  cleanupGames(apps: Array<{ appId: number; launchOptions: string; isShortcut?: boolean }>): number {
    let cleaned = this.restoreAllActive();
    for (const app of apps) {
      if (!isAlreadyWrapped(app.launchOptions, this.host.wrapperPath)) continue;
      const stripped = stripWrappedLaunchOptions(app.launchOptions, this.host.wrapperPath);
      if (stripped !== (app.launchOptions || "").trim()) {
        this.host.setLaunchOptions(app.appId, stripped, Boolean(app.isShortcut));
        cleaned += 1;
      }
    }
    return cleaned;
  }
}
