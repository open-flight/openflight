import { beforeEach, describe, expect, it, vi } from 'vitest';
import { useSystemStore } from '../stores/useSystemStore';

const { socket, handlers } = vi.hoisted(() => {
  const handlers: Record<string, (data?: unknown) => void> = {};
  const socket = {
    connected: true,
    emit: vi.fn(),
    on: (event: string, handler: (data?: unknown) => void) => {
      handlers[event] = handler;
    },
  };
  return { socket, handlers };
});
vi.mock('socket.io-client', () => ({ io: () => socket }));

import { socketService } from './socketService';

const shown = () => {
  const { currentView, pickerOpen } = useSystemStore.getState();
  return { currentView, pickerOpen };
};

describe('screen sync', () => {
  beforeEach(() => {
    useSystemStore.setState(useSystemStore.getInitialState());
    socketService.connect();
    socket.connected = true;
    socket.emit.mockClear();
  });

  it('shows the view and picker the server sends, without sending anything back', () => {
    handlers.screen_state!({ view: 'debug', picker_open: false });
    expect(shown()).toEqual({ currentView: 'debug', pickerOpen: false });

    handlers.screen_state!({ view: 'debug', picker_open: true });
    expect(shown()).toEqual({ currentView: 'debug', pickerOpen: true });

    expect(socket.emit).not.toHaveBeenCalled();
  });

  it('keeps what it shows when the message is not valid', () => {
    handlers.screen_state!({ view: 'display', picker_open: 'no' });
    handlers.screen_state!(undefined);

    expect(shown()).toEqual({ currentView: 'live', pickerOpen: true });
  });

  it('changes this screen at once and sends the change once', () => {
    socketService.setScreen({ view: 'stats' });

    expect(shown()).toEqual({ currentView: 'stats', pickerOpen: true });
    expect(socket.emit.mock.calls).toEqual([['set_screen', { view: 'stats' }]]);
  });

  it('does not queue a change made while disconnected', () => {
    socket.connected = false;

    socketService.setScreen({ picker_open: false });

    expect(shown()).toEqual({ currentView: 'live', pickerOpen: false });
    expect(socket.emit).not.toHaveBeenCalled();
  });

  it('shows the swing-speed implement chosen on another screen', () => {
    handlers.trigger_status!({ mode: 'swing-speed' });
    handlers.training_implement_changed!({ implement: 'superspeed-heavy', label: 'SuperSpeed Heavy' });

    expect(useSystemStore.getState().trainingImplement).toBe('superspeed-heavy');
  });
});
