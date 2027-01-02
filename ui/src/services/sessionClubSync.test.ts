import { beforeEach, describe, expect, it } from 'vitest';
import { useSystemStore } from '../stores/useSystemStore';
import { ingestClubChange, ingestSessionClub } from './sessionClubSync';

describe('session club sync', () => {
  beforeEach(() => {
    useSystemStore.setState({ serverClub: null, clubSelections: 0 });
  });

  it('adopts club from a session_state snapshot so reload restores it', () => {
    ingestSessionClub('7-iron');

    expect(useSystemStore.getState().serverClub).toBe('7-iron');
  });

  it('ignores a snapshot that omits club', () => {
    useSystemStore.setState({ serverClub: 'driver' });

    ingestSessionClub(undefined);

    expect(useSystemStore.getState().serverClub).toBe('driver');
  });

  // #473: the club picker stayed open on the kiosk when the club was chosen
  // on a laptop. Every screen closes its picker when this count moves.
  it('counts a club chosen on any screen, also when it is the club already shown', () => {
    useSystemStore.setState({ serverClub: 'driver' });

    ingestClubChange({ club: 'driver', selected: true });

    expect(useSystemStore.getState().serverClub).toBe('driver');
    expect(useSystemStore.getState().clubSelections).toBe(1);

    ingestClubChange({ club: '7-iron', selected: true });

    expect(useSystemStore.getState().serverClub).toBe('7-iron');
    expect(useSystemStore.getState().clubSelections).toBe(2);
  });

  it('adopts the club from a connect snapshot without counting it as a choice', () => {
    ingestClubChange({ club: '7-iron' });

    expect(useSystemStore.getState().serverClub).toBe('7-iron');
    expect(useSystemStore.getState().clubSelections).toBe(0);
  });

  it('ignores a club_changed event without a club', () => {
    useSystemStore.setState({ serverClub: 'driver' });

    ingestClubChange({ selected: true });
    ingestClubChange(undefined);

    expect(useSystemStore.getState().serverClub).toBe('driver');
    expect(useSystemStore.getState().clubSelections).toBe(0);
  });
});
