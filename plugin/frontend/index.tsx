import { definePlugin, Field } from 'millennium';
import { useEffect, useState } from 'react';
import { buildWrappedLaunchOptions } from './launch_options';

declare const backend: {
  get_wrapper_info: () => Promise<{ path: string; exists: boolean }>;
};

interface WrapperInfo {
  path: string;
  exists: boolean;
}

const pendingDetails = new Set<number>();

function applyToAppWithDetails(appId: number, existingOptions: string, wrapperPath: string): void {
  const next = buildWrappedLaunchOptions(existingOptions, wrapperPath);
  if (next !== (existingOptions || '').trim()) {
    try {
      const overview = (window as any).appStore?.GetAppOverviewByAppID?.(appId);
      if (overview?.BIsShortcut?.() && typeof SteamClient.Apps.SetShortcutLaunchOptions === 'function') {
        SteamClient.Apps.SetShortcutLaunchOptions(appId, next);
      } else {
        SteamClient.Apps.SetAppLaunchOptions(appId, next);
      }
    } catch (err) {
      console.error('[steam-launch-commander] SetAppLaunchOptions failed for', appId, err);
    }
  }
}

function ensureAppWrapped(appId: number, wrapperPath: string): void {
  if (!Number.isFinite(appId) || appId <= 0) return;

  const win = window as any;
  const cached = win.appDetailsStore?.GetAppDetails?.(appId);
  if (cached && typeof cached.strLaunchOptions === 'string') {
    applyToAppWithDetails(appId, cached.strLaunchOptions, wrapperPath);
    return;
  }

  if (pendingDetails.has(appId)) return;
  pendingDetails.add(appId);

  try {
    let sub: { unregister?: () => void } | undefined;
    sub = SteamClient.Apps.RegisterForAppDetails(appId, (details: any) => {
      pendingDetails.delete(appId);
      try {
        sub?.unregister?.();
      } catch {
        // ignore unregister errors
      }
      const existing = typeof details?.strLaunchOptions === 'string' ? details.strLaunchOptions : '';
      applyToAppWithDetails(appId, existing, wrapperPath);
    });
  } catch (err) {
    pendingDetails.delete(appId);
    console.warn('[steam-launch-commander] RegisterForAppDetails failed for', appId, err);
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

function wrapInstalledApps(wrapperPath: string): void {
  for (const appId of collectInstalledAppIds()) {
    ensureAppWrapped(appId, wrapperPath);
  }
}

async function initializeHook(): Promise<WrapperInfo> {
  const info = await backend.get_wrapper_info();
  if (!info?.exists || !info.path) {
    console.warn('[steam-launch-commander] Wrapper missing at', info?.path);
    return info || { path: '', exists: false };
  }

  const wrapperPath = info.path;

  // Apply at launch time without requiring Steam to be closed.
  try {
    SteamClient.Apps.RegisterForGameActionStart((_actionId: number, appIdStr: string, action: string) => {
      if (action && action !== 'LaunchApp') return;
      const appId = Number(appIdStr);
      if (Number.isFinite(appId) && appId > 0) {
        ensureAppWrapped(appId, wrapperPath);
      }
    });
  } catch (err) {
    console.error('[steam-launch-commander] RegisterForGameActionStart failed:', err);
  }

  // Proactively ensure installed apps already carry the wrapper so the first
  // launch after Steam starts does not race with launch-option reads.
  wrapInstalledApps(wrapperPath);

  let rescanTimer: ReturnType<typeof setTimeout> | null = null;
  try {
    SteamClient.Apps.RegisterForAppOverviewChanges(() => {
      if (rescanTimer) clearTimeout(rescanTimer);
      rescanTimer = setTimeout(() => wrapInstalledApps(wrapperPath), 1500);
    });
  } catch (err) {
    console.warn('[steam-launch-commander] RegisterForAppOverviewChanges unavailable:', err);
  }

  return info;
}

const PluginStatus = () => {
  const [info, setInfo] = useState<WrapperInfo | null>(null);

  useEffect(() => {
    backend.get_wrapper_info().then(setInfo).catch(() => setInfo({ path: '', exists: false }));
  }, []);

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
        label="Settings location"
        description="Managed in ~/.config/steam-commander/ via the CLI or optional settings panel."
      />
    </div>
  );
};

export default definePlugin(() => {
  initializeHook().catch((err) => {
    console.error('[steam-launch-commander] Init failed:', err);
  });

  return {
    title: 'Steam Launch Commander',
    content: <PluginStatus />,
  };
});
