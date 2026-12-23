import { definePlugin, DialogButton, Field } from 'millennium';
import { useEffect, useState } from 'react';
import {
  HookBackupRecord,
  isAlreadyWrapped,
  LaunchHookController,
  stripWrappedLaunchOptions,
} from './launch_options';

declare const backend: {
  get_wrapper_info: () => Promise<{ path: string; exists: boolean }>;
  save_hook_backup: (app_id: number, original_options: string, is_shortcut: boolean) => Promise<boolean>;
  clear_hook_backup: (app_id: number) => Promise<boolean>;
  list_hook_backups: () => Promise<HookBackupRecord[]>;
};

interface WrapperInfo {
  path: string;
  exists: boolean;
}

interface Unregisterable {
  unregister?: () => void;
}

let activeController: LaunchHookController | null = null;
let activeWrapperPath = '';
const registrations: Unregisterable[] = [];

function isShortcutApp(appId: number): boolean {
  const overview = (window as any).appStore?.GetAppOverviewByAppID?.(appId);
  return Boolean(overview?.BIsShortcut?.());
}

function setSteamLaunchOptions(appId: number, launchOptions: string, shortcut: boolean): void {
  try {
    if (shortcut && typeof SteamClient.Apps.SetShortcutLaunchOptions === 'function') {
      SteamClient.Apps.SetShortcutLaunchOptions(appId, launchOptions);
    } else {
      SteamClient.Apps.SetAppLaunchOptions(appId, launchOptions);
    }
  } catch (err) {
    console.error('[steam-launch-commander] SetAppLaunchOptions failed for', appId, err);
  }
}

function collectInstalledAppIds(): number[] {
  const win = window as any;
  const ids = new Set<number>();
  const sources = [
    win.collectionStore?.localGamesCollection?.allApps,
    win.appStore?.allApps,
  ];
  for (const list of sources) {
    if (!Array.isArray(list)) continue;
    for (const app of list) {
      const id = Number(app?.appid);
      if (Number.isFinite(id) && id > 0 && app?.installed !== false) {
        ids.add(id);
      }
    }
  }
  return Array.from(ids);
}

function readAppLaunchOptionsOnce(appId: number): Promise<string> {
  const win = window as any;
  const cached = win.appDetailsStore?.GetAppDetails?.(appId);
  if (cached && typeof cached.strLaunchOptions === 'string') {
    return Promise.resolve(cached.strLaunchOptions);
  }
  return new Promise((resolve) => {
    let settled = false;
    let sub: Unregisterable | undefined;
    const finish = (value: string) => {
      if (settled) return;
      settled = true;
      try {
        sub?.unregister?.();
      } catch {
        // ignore unregister errors
      }
      resolve(value);
    };
    const timer = setTimeout(() => finish(''), 2000);
    try {
      sub = SteamClient.Apps.RegisterForAppDetails(appId, (details: any) => {
        clearTimeout(timer);
        finish(typeof details?.strLaunchOptions === 'string' ? details.strLaunchOptions : '');
      });
    } catch {
      clearTimeout(timer);
      finish('');
    }
  });
}

async function cleanupAllInstalledGames(): Promise<number> {
  let cleaned = activeController ? activeController.restoreAllActive() : 0;
  const wrapperPath = activeWrapperPath;
  for (const appId of collectInstalledAppIds()) {
    const existing = await readAppLaunchOptionsOnce(appId);
    if (!isAlreadyWrapped(existing, wrapperPath)) continue;
    const stripped = stripWrappedLaunchOptions(existing, wrapperPath);
    if (stripped !== (existing || '').trim()) {
      setSteamLaunchOptions(appId, stripped, isShortcutApp(appId));
      cleaned += 1;
    }
  }
  return cleaned;
}

function teardownHook(): void {
  while (registrations.length > 0) {
    const reg = registrations.pop();
    try {
      reg?.unregister?.();
    } catch {
      // ignore unregister errors
    }
  }
  if (activeController) {
    activeController.restoreAllActive();
    activeController = null;
  }
}

async function initializeHook(): Promise<WrapperInfo> {
  const info = await backend.get_wrapper_info();
  activeWrapperPath = info?.path || '';
  if (!info?.exists || !info.path) {
    console.warn('[steam-launch-commander] Wrapper missing at', info?.path);
    return info || { path: '', exists: false };
  }

  const controller = new LaunchHookController({
    wrapperPath: info.path,
    getCachedLaunchOptions: (appId) => {
      const cached = (window as any).appDetailsStore?.GetAppDetails?.(appId);
      return cached && typeof cached.strLaunchOptions === 'string' ? cached.strLaunchOptions : null;
    },
    requestAppDetails: (appId, onDetails) => {
      let sub: Unregisterable | undefined;
      try {
        sub = SteamClient.Apps.RegisterForAppDetails(appId, (details: any) => {
          onDetails(typeof details?.strLaunchOptions === 'string' ? details.strLaunchOptions : '');
        });
      } catch (err) {
        console.warn('[steam-launch-commander] RegisterForAppDetails failed for', appId, err);
      }
      return () => {
        try {
          sub?.unregister?.();
        } catch {
          // ignore unregister errors
        }
      };
    },
    isShortcut: isShortcutApp,
    setLaunchOptions: setSteamLaunchOptions,
    saveBackup: (appId, originalOptions, shortcut) =>
      backend.save_hook_backup(appId, originalOptions, shortcut),
    clearBackup: (appId) => backend.clear_hook_backup(appId),
    listBackups: () => backend.list_hook_backups(),
  });

  activeController = controller;

  // Recover any launch options left behind by an interrupted previous session.
  await controller.restoreCrashBackups();

  try {
    registrations.push(
      SteamClient.Apps.RegisterForGameActionStart((actionId: number, appIdStr: string, action: string) => {
        controller.onGameActionStart(actionId, Number(appIdStr), action);
      }),
    );
  } catch (err) {
    console.error('[steam-launch-commander] RegisterForGameActionStart failed:', err);
  }

  try {
    registrations.push(
      SteamClient.Apps.RegisterForGameActionTaskChange(
        (actionId: number, _appIdStr: string, _action: string, taskName: string) => {
          controller.onGameActionTaskChange(actionId, taskName);
        },
      ),
    );
  } catch (err) {
    console.warn('[steam-launch-commander] RegisterForGameActionTaskChange unavailable:', err);
  }

  try {
    registrations.push(
      SteamClient.Apps.RegisterForGameActionShowError((actionId: number) => {
        controller.onGameActionShowError(actionId);
      }),
    );
  } catch (err) {
    console.warn('[steam-launch-commander] RegisterForGameActionShowError unavailable:', err);
  }

  try {
    registrations.push(
      SteamClient.Apps.RegisterForGameActionEnd((actionId: number) => {
        controller.onGameActionEnd(actionId);
      }),
    );
  } catch (err) {
    console.warn('[steam-launch-commander] RegisterForGameActionEnd unavailable:', err);
  }

  try {
    const gameSessions = (SteamClient as any).GameSessions;
    if (typeof gameSessions?.RegisterForAppLifetimeNotifications === 'function') {
      registrations.push(
        gameSessions.RegisterForAppLifetimeNotifications((notification: { unAppID?: number; bRunning?: boolean }) => {
          if (notification?.bRunning && notification.unAppID) {
            controller.onAppRunning(Number(notification.unAppID));
          }
        }),
      );
    }
  } catch (err) {
    console.warn('[steam-launch-commander] RegisterForAppLifetimeNotifications unavailable:', err);
  }

  return info;
}

const PluginStatus = () => {
  const [info, setInfo] = useState<WrapperInfo | null>(null);
  const [cleanupMsg, setCleanupMsg] = useState<string>('');

  useEffect(() => {
    backend.get_wrapper_info().then(setInfo).catch(() => setInfo({ path: '', exists: false }));
  }, []);

  const handleCleanup = async () => {
    setCleanupMsg('Cleaning up...');
    try {
      const count = await cleanupAllInstalledGames();
      setCleanupMsg(count > 0 ? `Cleaned ${count} game(s).` : 'No games had a leftover wrapper.');
    } catch {
      setCleanupMsg('Cleanup failed.');
    }
  };

  return (
    <div>
      <Field
        label="Wrapper path"
        description={
          info
            ? info.exists
              ? info.path
              : `Not found: ${info.path}`
            : 'Checking...'
        }
      />
      <Field
        label="Launch hook"
        description="Applies the wrapper per launch and restores each game's original launch options afterward."
      />
      <Field
        label="Settings location"
        description="Managed in ~/.config/steam-commander/ via the CLI or optional settings panel."
      />
      <Field
        label="Cleanup"
        description={cleanupMsg || 'Strip any leftover wrapper from installed games.'}
      >
        <DialogButton onClick={handleCleanup}>Clean up launch options</DialogButton>
      </Field>
    </div>
  );
};

export default definePlugin(() => {
  initializeHook().catch((err) => {
    console.error('[steam-launch-commander] Init failed:', err);
  });

  return {
    title: 'Steam Launch Commander',
    icon: null,
    content: <PluginStatus />,
    onDismount() {
      teardownHook();
    },
  };
});
