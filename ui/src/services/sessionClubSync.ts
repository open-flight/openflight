import { useSystemStore } from '../stores/useSystemStore';

/**
 * Adopt the active club from a connect/reload snapshot.
 * Unlike the active profile, the UI does not echo club on connect, so restoring
 * from session_state cannot ping-pong with set_club.
 */
export function ingestSessionClub(club: string | undefined): void {
  if (!club) return;
  useSystemStore.getState().setServerClub(club);
}

export interface ClubChangedMessage {
  club?: string;
  /**
   * The club was chosen just now, on any screen, phone or simulator. The
   * snapshot the server sends a client on connect does not carry it.
   */
  selected?: boolean;
}

/**
 * Apply a `club_changed` event: adopt the club and, for a choice made just
 * now, count it. Every screen closes its club picker on that count (#473);
 * a connect snapshot leaves the opening picker alone, also when it names the
 * club that is chosen a moment later.
 */
export function ingestClubChange(data: ClubChangedMessage | undefined): void {
  ingestSessionClub(data?.club);
  if (data?.club && data.selected) {
    useSystemStore.getState().noteClubSelected();
  }
}
