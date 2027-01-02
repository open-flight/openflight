import { PANEL_VIEWS } from '../components/panel/views';
import { useSystemStore } from '../stores/useSystemStore';

/** What every open screen shows, as the server holds and broadcasts it. */
export interface ScreenStateMessage {
  view?: string;
  picker_open?: boolean;
}

/**
 * Show what the server says every screen shows. Only adopts, never sends: a
 * screen sends `set_screen` for a tap and nothing else, so two screens cannot
 * keep changing each other.
 */
export function ingestScreenState(data: ScreenStateMessage | undefined): void {
  const { setCurrentView, setPickerOpen } = useSystemStore.getState();
  const view = PANEL_VIEWS.find(({ id }) => id === data?.view);
  if (view) setCurrentView(view.id);
  if (typeof data?.picker_open === 'boolean') setPickerOpen(data.picker_open);
}
