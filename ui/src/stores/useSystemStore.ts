import { create } from 'zustand';
import type { PowerStatus } from '../types/power';
import type { IWRSetupStatus } from '../types/shot';
import type { SimShotInfo, SimStatus } from '../types/socket';

interface SystemState {
  connected: boolean;
  mockMode: boolean;
  debugMode: boolean;
  cloudUploadState: 'idle' | 'running' | 'complete' | 'error';
  cloudUploadMessage: string;
  simStatuses: Record<string, SimStatus>;
  latestSimShots: Record<string, SimShotInfo>;
  serverClub: string | null;
  /**
   * Club choices heard since this page loaded, made on any screen, phone or
   * simulator. The count only matters when it changes: that is when a screen
   * closes its club picker (#473).
   */
  clubSelections: number;
  powerStatus: PowerStatus | null;
  iwrSetup: IWRSetupStatus | null;
  setConnected: (connected: boolean) => void;
  setMockMode: (mockMode: boolean) => void;
  setDebugMode: (debugMode: boolean) => void;
  setCloudUploadStatus: (state: SystemState['cloudUploadState'], message: string) => void;
  setSimStatus: (status: SimStatus) => void;
  setLatestSimShot: (shot: SimShotInfo) => void;
  setServerClub: (club: string | null) => void;
  noteClubSelected: () => void;
  setPowerStatus: (status: PowerStatus) => void;
  setIwrSetup: (status: IWRSetupStatus | null) => void;
}

export const useSystemStore = create<SystemState>((set) => ({
  connected: false,
  mockMode: false,
  debugMode: false,
  cloudUploadState: 'idle',
  cloudUploadMessage: '',
  simStatuses: {},
  latestSimShots: {},
  serverClub: null,
  clubSelections: 0,
  powerStatus: null,
  iwrSetup: null,
  setConnected: (connected) => set({ connected }),
  setMockMode: (mockMode) => set({ mockMode }),
  setDebugMode: (debugMode) => set({ debugMode }),
  setCloudUploadStatus: (cloudUploadState, cloudUploadMessage) => set({ cloudUploadState, cloudUploadMessage }),
  setSimStatus: (status) =>
    set((state) => ({
      simStatuses: { ...state.simStatuses, [status.target]: status },
    })),
  setLatestSimShot: (shot) =>
    set((state) => ({
      latestSimShots: { ...state.latestSimShots, [shot.target]: shot },
    })),
  setServerClub: (serverClub) => set({ serverClub }),
  noteClubSelected: () => set((state) => ({ clubSelections: state.clubSelections + 1 })),
  setPowerStatus: (status) => set({ powerStatus: status }),
  setIwrSetup: (iwrSetup) => set({ iwrSetup }),
}));
