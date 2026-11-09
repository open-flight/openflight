import { create } from 'zustand';

export interface CheckpointReport {
  run_id: string;
  owner_id: string;
  checkpoint_id: string;
  summary?: string;
  counts?: { captures?: number; self_triggered?: number; accepted?: number };
  sections?: { label: string; status: string; detail: string }[];
  needed_actions?: string[];
}
export interface CheckpointState {
  tester_id: string;
  run_id: string;
  owner_id: string;
  phase_token: string;
  phase: string;
  paused?: boolean;
  checkpoint_available?: boolean;
  resume_available?: boolean;
  controls_locked?: boolean;
  stop_available?: boolean;
  snapshot_sealed?: boolean;
  checkpoint_id?: string;
  artifacts?: { snapshot?: string; report?: string };
  report?: CheckpointReport;
  error?: string;
}

export const useCheckpointStore = create<{
  enabled: boolean;
  status: CheckpointState | null;
  received: number;
  fresh: boolean;
  operation: string | null;
  revision: number;
}>(() => ({ enabled: false, status: null, received: 0, fresh: false, operation: null, revision: 0 }));

export function beginSessionOperation(name: string, checkpointAction = false) {
  const value = useCheckpointStore.getState();
  if (
    value.operation ||
    (value.enabled &&
      (!value.fresh ||
        Date.now() - value.received > 2500 ||
        (name === 'stop' && value.status?.stop_available === false) ||
        (!checkpointAction &&
          !(name === 'stop' && value.status?.stop_available === true) &&
          value.status?.controls_locked !== false)))
  )
    return false;
  useCheckpointStore.setState({
    operation: name,
    revision: value.revision + 1,
    ...(value.enabled ? { fresh: false, received: 0 } : {}),
  });
  return true;
}

export function endSessionOperation(name: string) {
  const current = useCheckpointStore.getState();
  if (current.operation === name)
    useCheckpointStore.setState({
      operation: null,
      revision: current.revision + 1,
      ...(current.enabled ? { fresh: false, received: 0 } : {}),
    });
}

export function useCheckpointBlocked() {
  return useCheckpointStore(
    (value) => !!value.operation || (value.enabled && (!value.fresh || value.status?.controls_locked !== false))
  );
}

export function useCheckpointStopBlocked() {
  return useCheckpointStore(
    (value) =>
      !!value.operation ||
      (value.enabled &&
        (!value.fresh ||
          value.status?.stop_available === false ||
          (value.status?.controls_locked !== false && value.status?.stop_available !== true)))
  );
}
