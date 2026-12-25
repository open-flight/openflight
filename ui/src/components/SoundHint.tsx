import { useI18n } from '../i18n/useI18n';
import { unlockAudioCue } from '../utils/audioCue';
import './SoundHint.css';

interface SoundHintProps {
  /** The sounds are on and the browser holds audio back (`selectSoundHintVisible`). */
  visible: boolean;
}

/**
 * Says the shot and ready tones cannot play yet: a browser holds audio back
 * until the page is tapped or clicked. Any tap unlocks it (App listens on the
 * window); the hint is a button so there is something obvious to press. The
 * Electron kiosk plays without a tap and never shows it.
 */
export function SoundHint({ visible }: SoundHintProps) {
  const { t } = useI18n();

  if (!visible) {
    return null;
  }
  return (
    <button type="button" className="sound-hint" onClick={unlockAudioCue}>
      <span className="sound-hint__icon" aria-hidden="true">
        🔇
      </span>
      {t('sound.locked')}
    </button>
  );
}
