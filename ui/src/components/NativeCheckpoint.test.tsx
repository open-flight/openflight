// @vitest-environment jsdom
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { beforeEach, afterEach, expect, it, vi } from 'vitest';
import { FreePlayActionsView, FreePlayStatus } from './FreePlayControls';
import { NativeCheckpoint } from './NativeCheckpoint';
import { useCheckpointStore, beginSessionOperation, endSessionOperation } from '../stores/useCheckpointStore';
let root: Root;
let container: HTMLDivElement;
const identity = { tester_id: 'tester', run_id: 'run', owner_id: 'owner', phase_token: 'idle' };
beforeEach(() => {
  (globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;
  vi.useFakeTimers();
  useCheckpointStore.setState({ enabled: false, status: null, received: 0, fresh: false, operation: null });
  container = document.createElement('div');
  document.body.append(container);
  root = createRoot(container);
});
afterEach(() => {
  act(() => root.unmount());
  container.remove();
  vi.useRealTimers();
  vi.unstubAllGlobals();
  useCheckpointStore.setState({ enabled: false, status: null, received: 0, fresh: false, operation: null });
});
const mount = () => act(async () => root.render(<NativeCheckpoint testerId="tester" runId="run" />));
const poll = () =>
  act(async () => {
    vi.advanceTimersByTime(1000);
  });
it('uses current owner identity once, freezes other controls, and resumes without preparing', async () => {
  let status = {
    ...identity,
    phase: 'idle',
    paused: false,
    checkpoint_available: true,
    controls_locked: false,
    resume_available: false,
  };
  const posts: { url: string; body: Record<string, unknown> }[] = [];
  vi.stubGlobal(
    'fetch',
    vi.fn(async (url: string, options?: RequestInit) => {
      if (options?.method) {
        posts.push({ url, body: JSON.parse(options.body as string) });
        status = {
          ...status,
          phase_token: posts.length === 1 ? 'paused' : 'resumed',
          phase: 'paused',
          paused: posts.length === 1,
          checkpoint_available: posts.length !== 1,
          resume_available: posts.length === 1,
          controls_locked: posts.length === 1,
        };
      }
      return { ok: true, json: async () => ({ ...status }) };
    })
  );
  await act(async () =>
    root.render(
      <>
        <NativeCheckpoint testerId="tester" runId="run" />
        <FreePlayActionsView
          state={{ enabled: true, phase: 'recording', native_sync_enabled: true }}
          onPhoto={() => {}}
          onResume={() => {}}
        />
      </>
    )
  );
  await act(async () => {
    container.querySelector('button')!.click();
    container.querySelector('button')!.click();
  });
  expect(posts).toHaveLength(1);
  expect((container.querySelector('[aria-label="Photograph the face"]') as HTMLButtonElement).disabled).toBe(true);
  expect(posts[0].body).toMatchObject({ ...identity, action: 'create' });
  expect(posts[0].body.request_id).toMatch(/^[\da-f-]{36}$/);
  expect(beginSessionOperation('photo')).toBe(false);
  await poll();
  const resume = [...container.querySelectorAll('button')].find((button) => button.textContent === 'Resume session')!;
  expect(resume.disabled).toBe(false);
  await act(async () => resume.click());
  await poll();
  expect(posts.map((item) => item.url)).toEqual(['/api/free-play/checkpoint', '/api/free-play/checkpoint/resume']);
  expect(posts[1].body).toEqual({ ...identity, phase_token: 'paused' });
  expect(container.textContent).toContain('Prepare a fresh capture');
  await act(async () => {
    expect(beginSessionOperation('photo')).toBe(true);
    endSessionOperation('photo');
  });
  await poll();
  const next = [...container.querySelectorAll('button')].find(
    (button) => button.textContent === 'Save new checkpoint'
  )!;
  await act(async () => next.click());
  expect(posts).toHaveLength(3);
  expect(posts[2].body).toMatchObject({ ...identity, phase_token: 'resumed', action: 'create' });
  expect(posts[2].body.request_id).not.toBe(posts[0].body.request_id);
});
it.each(['wrong-run', 'wrong-owner', 'wrong-report', 'outage', 'expired'])(
  'fails closed on %s status',
  async (mode) => {
    const status = {
      ...identity,
      phase: 'paused',
      controls_locked: true,
      resume_available: true,
      checkpoint_id: 'snapshot',
    };
    const fetcher = vi.fn().mockResolvedValueOnce({ ok: true, json: async () => status });
    if (mode === 'expired') fetcher.mockImplementation(() => new Promise(() => {}));
    else if (mode === 'outage') fetcher.mockRejectedValue(new Error('offline'));
    else
      fetcher.mockResolvedValue({
        ok: true,
        json: async () => ({
          ...status,
          ...(mode === 'wrong-run'
            ? { run_id: 'other' }
            : mode === 'wrong-owner'
              ? { owner_id: 'other' }
              : { report: { run_id: 'other', owner_id: 'owner', checkpoint_id: 'snapshot' } }),
        }),
      });
    vi.stubGlobal('fetch', fetcher);
    await mount();
    await act(async () => container.querySelector('button')!.click());
    await poll();
    if (mode === 'expired')
      await act(async () => {
        vi.advanceTimersByTime(3000);
      });
    expect(
      [...container.querySelectorAll('button')].find((button) => button.textContent === 'Resume session')!.disabled
    ).toBe(true);
    expect(beginSessionOperation('photo')).toBe(false);
    expect(fetcher.mock.calls.some(([, options]) => options?.method)).toBe(false);
  }
);
it('retains worker failure and explicit unknowns without presenting a successful report', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ...identity,
        phase: 'failed',
        controls_locked: true,
        resume_available: false,
        error: 'Replay worker failed; snapshot remains sealed',
        snapshot_sealed: true,
      }),
    })
  );
  await mount();
  await act(async () => container.querySelector('button')!.click());
  expect(container.textContent).toContain('Replay worker failed');
  expect(container.textContent).toContain('Missing inputs and failed replay do not qualify');
  expect(
    [...container.querySelectorAll('button')].find((button) => button.textContent === 'Resume session')!.disabled
  ).toBe(true);
});

it('shows unknown counts when a timing-only producer report supplies no detection counters', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ...identity,
        phase: 'paused',
        controls_locked: true,
        checkpoint_id: 'saved',
        report: {
          run_id: 'run',
          owner_id: 'owner',
          checkpoint_id: 'saved',
          sections: [{ label: 'Contact support', status: 'unknown', detail: 'No bound contact observations' }],
          needed_actions: ['Capture/self-trigger/accepted counts were not reconstructed by this timing-only report.'],
        },
      }),
    })
  );
  await mount();
  await act(async () => container.querySelector('button')!.click());
  expect(container.textContent).toContain('Captures: unknown | Self-triggered: unknown | Accepted shots: unknown');
  expect(container.textContent).toContain('No bound contact observations');
  expect(container.textContent).toContain('Structural support is not physical synchronization');
});

it('rejects a status request started before another capture mutation', async () => {
  const state = { ...identity, phase: 'idle', checkpoint_available: true, controls_locked: false };
  let reply: (value: unknown) => void = () => {};
  const fetcher = vi
    .fn()
    .mockResolvedValueOnce({ ok: true, json: async () => state })
    .mockImplementationOnce(
      () =>
        new Promise((resolve) => {
          reply = resolve;
        })
    )
    .mockResolvedValue({ ok: true, json: async () => ({ ...state, phase_token: 'new-attempt' }) });
  vi.stubGlobal('fetch', fetcher);
  await mount();
  await poll();
  await act(async () => {
    expect(beginSessionOperation('native-capture')).toBe(true);
    endSessionOperation('native-capture');
    reply({ ok: true, json: async () => state });
  });
  expect(useCheckpointStore.getState().fresh).toBe(false);
  await poll();
  expect(useCheckpointStore.getState().status?.phase_token).toBe('new-attempt');
  expect(useCheckpointStore.getState().fresh).toBe(true);
});

it('permits an explicit existing Stop after failed checkpoint while capture and resume remain locked', async () => {
  const stop = vi.fn();
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({
        ...identity,
        phase: 'failed',
        controls_locked: true,
        stop_available: true,
        resume_available: false,
        error: 'Writer did not drain; stop is available',
      }),
    })
  );
  await act(async () =>
    root.render(
      <>
        <NativeCheckpoint testerId="tester" runId="run" />
        <FreePlayStatus state={{ enabled: true, phase: 'recording', native_sync_enabled: true }} onAction={stop} />
      </>
    )
  );
  const button = [...container.querySelectorAll('button')].find((item) => item.textContent === 'Stop & package')!;
  expect(button.disabled).toBe(false);
  expect(stop).not.toHaveBeenCalled();
  await act(async () => button.click());
  expect(stop).toHaveBeenCalledExactlyOnceWith('stop');
  expect(beginSessionOperation('photo')).toBe(false);
  await act(async () => {
    expect(beginSessionOperation('stop')).toBe(true);
    endSessionOperation('stop');
  });
});

it('honors an explicit Stop refusal even if the other controls are reported unlocked', async () => {
  vi.stubGlobal(
    'fetch',
    vi.fn().mockResolvedValue({
      ok: true,
      json: async () => ({ ...identity, phase: 'snapshotting', controls_locked: false, stop_available: false }),
    })
  );
  await act(async () =>
    root.render(
      <>
        <NativeCheckpoint testerId="tester" runId="run" />
        <FreePlayStatus state={{ enabled: true, phase: 'recording', native_sync_enabled: true }} onAction={() => {}} />
      </>
    )
  );
  expect(
    [...container.querySelectorAll('button')].find((button) => button.textContent === 'Stop & package')!.disabled
  ).toBe(true);
  expect(beginSessionOperation('stop')).toBe(false);
});

it('reports an unsealed failed copy without showing ongoing freezing progress', async () => {
  vi.stubGlobal(
    'fetch',
    vi
      .fn()
      .mockResolvedValue({
        ok: true,
        json: async () => ({
          ...identity,
          phase: 'failed',
          controls_locked: true,
          stop_available: true,
          resume_available: false,
          snapshot_sealed: false,
          error: 'Snapshot copy failed',
        }),
      })
  );
  await mount();
  await act(async () => container.querySelector('button')!.click());
  expect(container.textContent).toContain('Snapshot could not be sealed. Saved captures remain in this session.');
  expect(container.textContent).not.toContain('Freezing writers');
});
