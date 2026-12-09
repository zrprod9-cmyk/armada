import assert from "node:assert/strict";
import test from "node:test";
import { loadModule } from "./helpers/loadModule.ts";
import * as protonPolicy from "../src/lib/protonPolicy.ts";
import * as settingsQueue from "../src/lib/gameSettingsQueue.ts";

const settle = () => new Promise((resolve) => setImmediate(resolve));

test("index only registers lockWatcher when bottomScreenSupported is true", async () => {
  for (const supported of [false, true]) {
    let lockWatcherCalls = 0;
    let unregistered = false;
    const plugin = loadModule("index.tsx", (id: string) => {
      if (id === "@decky/api") return { definePlugin: (create: () => any) => create() };
      if (id === "./Content") return { Content: "Content" };
      if (id === "./backend") return {
        getStartupConfig: async () => ({
          tweaks: { global: {}, games: {} },
          protonDefaults: [],
          bottomScreenSupported: supported,
        }),
        getStartupInstalledGames: async () => [],
        getCompatApplied: async () => ({ appids: [], protonDefault: "" }),
        saveCompatApplied: async () => {},
      };
      if (id === "./lib/steamCompat") return {
        initializeHandledGames: () => {},
        configureCompatPolicy: () => {},
        getCompatPolicyRevision: () => 0,
        persistHandledGames: () => {},
        registerDownloadWatcher: () => () => {},
        sweepInstalledGames: async () => {},
        getProtonTools: async () => [],
        defaultWindowsCompatTool: () => undefined,
        factoryDefaultTransition: () => null,
        migrateWindowsCompatTool: async () => {},
        persistCompatHandledGames: async () => {},
      };
      if (id === "./lib/steamProfileLocalization") return { registerSteamProfileLocalization: () => () => {} };
      if (id === "./lib/lockWatcher") return {
        registerLockWatcher: () => {
          lockWatcherCalls += 1;
          return () => { unregistered = true; };
        },
      };
      if (id === "./lib/lowPowerDownloads") return { registerLowPowerDownloadEntry: () => () => {} };
      if (id === "./lib/gameSettingsShortcut") return { registerGameSettingsShortcut: () => () => {} };
      if (id === "./lib/protonPolicy") return protonPolicy;
      if (id === "./lib/gameSettingsQueue") return settingsQueue;
    }, {
      window: {
        App: { WaitForServicesInitialized: async () => {} },
        setTimeout: () => {},
      },
    });
    await settle();
    await settle();
    assert.equal(lockWatcherCalls, supported ? 1 : 0);
    plugin.default.onDismount();
    assert.equal(unregistered, supported);
  }
});

test("lockWatcher backs off on errors, stops after 3 failures, and resets on state change", async () => {
  let lockedActive = false;
  let calls: boolean[] = [];
  let failNext = true;
  let now = 10_000;
  let tick!: () => void;
  const { registerLockWatcher } = loadModule("lib/lockWatcher.ts", {
    "../backend": {
      setCompanionLocked: async (locked: boolean) => {
        calls.push(locked);
        if (failNext) throw new Error("desktop mode");
      },
    },
  }, {
    Date: { now: () => now },
    window: {
      App: { WaitForServicesInitialized: async () => {} },
      securitystore: { IsLockScreenActive: () => lockedActive },
      setInterval: (fn: () => void) => { tick = fn; return 1; },
      clearInterval: () => {},
    },
  });
  const stop = registerLockWatcher();
  await settle();

  // Attempt 1 fails -> backoff 1000ms.
  tick();
  await settle();
  assert.deepEqual(calls, [false]);

  // Ticks within 1000ms do not retry.
  now += 500;
  tick();
  await settle();
  assert.deepEqual(calls, [false]);

  // Attempt 2 at +1000ms fails -> backoff 2000ms.
  now += 500;
  tick();
  await settle();
  assert.deepEqual(calls, [false, false]);

  now += 1500;
  tick();
  await settle();
  assert.deepEqual(calls, [false, false]);

  // Attempt 3 at +2000ms fails -> reaches MAX_RETRIES, no further retries for same state.
  now += 500;
  tick();
  await settle();
  assert.deepEqual(calls, [false, false, false]);

  now += 60_000;
  tick();
  await settle();
  assert.deepEqual(calls, [false, false, false]);

  // State transition resets failure tracking and succeeds.
  lockedActive = true;
  failNext = false;
  tick();
  await settle();
  assert.deepEqual(calls, [false, false, false, true]);
  stop();
});
