import { setCompanionLocked } from "../backend";

const RESUME_LOCK_GRACE_MS = 5000;
const RETRY_BASE_MS = 1000;
const MAX_RETRIES = 3;

// Steam exposes wake-lock settings that Decky's store type omits.
type SecurityStore = Window["securitystore"] & {
  m_Settings?: { bLockOnWake?: boolean; strPIN?: string };
};

// Steam's lock screen never reaches gamescope; mirror it so the bottom screen locks too.
export function registerLockWatcher(): () => void {
  let sent: boolean | undefined;
  let busy = false;
  let failedFor: boolean | undefined;
  let failures = 0;
  let retryAt = 0;
  let lockPending = false;
  let resumedAt: number | undefined;
  let timer: number | undefined;
  let stopped = false;
  const tick = () => {
    const store = window.securitystore as SecurityStore | undefined;
    if (busy || !store?.IsLockScreenActive) return;
    const active = !!store.IsLockScreenActive();
    const suspending = !!window.SuspendResumeStore?.suspending;
    // Lock before sleeping: on wake the bottom screen lights before Steam shows its lock screen.
    if (suspending && store.m_Settings?.bLockOnWake && store.m_Settings?.strPIN) {
      lockPending = true;
      resumedAt = undefined;
    }
    if (active) lockPending = false;
    if (lockPending && !suspending) {
      resumedAt ??= Date.now();
      if (Date.now() - resumedAt > RESUME_LOCK_GRACE_MS) lockPending = false;
    }
    const locked = active || lockPending;
    if (locked === sent) return;
    if (locked !== failedFor) {
      failedFor = undefined;
      failures = 0;
      retryAt = 0;
    }
    const now = Date.now();
    if (failures >= MAX_RETRIES || now < retryAt) return;
    busy = true;
    setCompanionLocked(locked)
      .then(() => {
        sent = locked;
        failedFor = undefined;
        failures = 0;
        retryAt = 0;
      })
      .catch(() => {
        failures += 1;
        failedFor = locked;
        retryAt = Date.now() + RETRY_BASE_MS * (2 ** (failures - 1));
      })
      .finally(() => { busy = false; });
  };
  // gamescope keeps the bottom screen locked until the first report; an early
  // "unlocked" would beat the lock screen Steam shows on start.
  Promise.resolve((window as any).App?.WaitForServicesInitialized?.())
    .catch(() => {})
    .then(() => {
      if (!stopped) timer = window.setInterval(tick, 250);
    });
  return () => {
    stopped = true;
    window.clearInterval(timer);
  };
}
