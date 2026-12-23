export function quoteWrapperPath(wrapperPath: string): string {
  if (/\s/.test(wrapperPath) && !(wrapperPath.startsWith('"') && wrapperPath.endsWith('"'))) {
    return `"${wrapperPath}"`;
  }
  return wrapperPath;
}

export function isAlreadyWrapped(existing: string, wrapperPath: string): boolean {
  if (!existing) return false;
  if (existing.includes(wrapperPath)) return true;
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
