/**
 * How the debug panel names the two radars, so every setting and status says
 * which one it belongs to. The OPS243-A measures ball and club speed and spin;
 * the IWR6843 (the "TI radar" elsewhere in the UI) measures launch angle and
 * club path and can fire the OPS243-A's buffer.
 */
export const OPS243_SHORT_NAME = 'OPS243-A';
export const IWR6843_SHORT_NAME = 'IWR6843';
export const OPS243_NAME = `${OPS243_SHORT_NAME} (speed radar)`;
export const IWR6843_NAME = `${IWR6843_SHORT_NAME} (TI angle radar)`;

/** What fires the OPS243-A's rolling buffer (rolling_buffer SOURCE_LABELS). */
export const TRIGGER_SOURCE_LABELS: Record<string, string> = {
  sound: 'Sound trigger',
  iwr6843: `${IWR6843_SHORT_NAME} self-trigger`,
};
