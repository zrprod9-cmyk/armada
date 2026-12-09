import { useEffect, useState } from "react";
import type { Dispatch, RefObject, SetStateAction } from "react";
import { getAboutConfig, getControllerConfig, getDeviceConfig, getExperimentalConfig, getFansState, getProfilesConfig, getRgb, getSleepLogsStatus, getStartupInstalledGames } from "../backend";
import { aboutConfigFields, controllerConfigFields, deviceConfigFields, experimentalConfigFields, profilesConfigFields } from "../lib/configSections";
import type { Config } from "../types";
import { useBackendState } from "./useBackendState";
import { useConfigSection } from "./useConfigSection";
import { waitForPendingApplies } from "./useDebouncedApply";
import { useGameSettingsState } from "./useGameSettingsState";

const LIBRARY_SYNC_INTERVAL_MS = 2000;

const readRgb = async () => { await waitForPendingApplies(); return getRgb(); };
const readLogs = async () => { await waitForPendingApplies(); return getSleepLogsStatus(); };

export function useTabData(config: Config | null, setConfig: Dispatch<SetStateAction<Config | null>>, active: string, host: RefObject<HTMLDivElement | null>, visible = true) {
  const [savingLogs, setSavingLogs] = useState(false);
  const device = useConfigSection(config, setConfig, getDeviceConfig, deviceConfigFields, visible && active === "Settings");
  const controller = useConfigSection(config, setConfig, getControllerConfig, controllerConfigFields, visible && active === "Controller");
  const profiles = useConfigSection(config, setConfig, getProfilesConfig, profilesConfigFields, visible && active === "Profiles");
  const experimental = useConfigSection(config, setConfig, getExperimentalConfig, experimentalConfigFields, visible && active === "Settings");
  const about = useConfigSection(config, setConfig, getAboutConfig, aboutConfigFields, visible && (active === "About" || active === "Settings"));
  const rgb = useBackendState(readRgb, 0, !config?.rgbSupported, host, visible && active === "RGB");
  const fans = useBackendState(getFansState, 10000, !config, host, visible && active === "Profiles");
  const logs = useBackendState(readLogs, 10000, !config || savingLogs, host, visible && active === "Settings");
  const game = useGameSettingsState(config, host, visible && active === "Compatibility");
  const library = useBackendState(getStartupInstalledGames, 0, !config, host, visible && active === "Compatibility", { retain: false });
  const viewed = config?.viewedGame;
  const { value: installedGames, refresh: refreshLibrary } = library;
  const unlistedInstall = visible && active === "Compatibility" && viewed?.installed && !viewed.nonSteam
    && installedGames && !installedGames.some((game) => game.appid === viewed.appid) ? viewed.appid : null;
  useEffect(() => {
    if (!unlistedInstall) return;
    const view = host.current?.ownerDocument.defaultView || window;
    let timer: number | undefined;
    let stopped = false;
    const retry = async () => {
      if (!view.document.hidden) await refreshLibrary();
      if (!stopped) timer = view.setTimeout(retry, LIBRARY_SYNC_INTERVAL_MS);
    };
    void retry();
    return () => {
      stopped = true;
      view.clearTimeout(timer);
    };
  }, [unlistedInstall, host, refreshLibrary]);
  return { library, device, controller, profiles, experimental, about, rgb, fans, logs, game, savingLogs, setSavingLogs };
}
