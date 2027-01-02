import { create } from 'zustand';
import type { PanelView } from '../components/panel/views';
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
  trainingImplement: string;
  /**
   * The open tab and whether the club picker is over it. Shared by every screen
   * through the server: change them with socketService.setScreen. The picker
   * starts open so the club is confirmed before the first shot.
   */
  currentView: PanelView;
  pickerOpen: boolean;
  powerStatus: PowerStatus | null;
  iwrSetup: IWRSetupStatus | null;
  setConnected: (connected: boolean) => void;
  setMockMode: (mockMode: boolean) => void;
  setDebugMode: (debugMode: boolean) => void;
  setCloudUploadStatus: (state: SystemState['cloudUploadState'], message: string) => void;
  setSimStatus: (status: SimStatus) => void;
  setLatestSimShot: (shot: SimShotInfo) => void;
  setServerClub: (club: string | null) => void;
  setTrainingImplement: (implement: string) => void;
  setCurrentView: (view: PanelView) => void;
  setPickerOpen: (open: boolean) => void;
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
  trainingImplement: 'driver',
  currentView: 'live',
  pickerOpen: true,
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
  setTrainingImplement: (trainingImplement) => set({ trainingImplement }),
  setCurrentView: (currentView) => set({ currentView }),
  setPickerOpen: (pickerOpen) => set({ pickerOpen }),
  setPowerStatus: (status) => set({ powerStatus: status }),
  setIwrSetup: (iwrSetup) => set({ iwrSetup }),
}));
