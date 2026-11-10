import { expect, test } from '@playwright/test';
import { gotoApp, KIOSK_VIEWPORTS } from './helpers';

for (const viewport of [{ width: 640, height: 400 }, ...KIOSK_VIEWPORTS]) {
  test.describe(`normal startup ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, hasTouch: true });
    test('confirms only the current physical phase and opens measured setup', async ({ page }) => {
      await page.route('**/api/**', (route) => route.fulfill({ status: 404, json: {} }));
      let phase = 'switches';
      let token = 'switch-token';
      const requests: object[] = [];
      await page.route('**/api/normal-native/startup', async (route) => {
        if (route.request().method() === 'POST') {
          requests.push(route.request().postDataJSON());
          if (phase === 'switches') {
            phase = 'reset';
            token = 'reset-token';
          } else if (phase === 'reset') {
            phase = 'reassemble';
            token = 'reassemble-token';
          } else {
            phase = 'setup';
            token = 'setup-token';
          }
        }
        await route.fulfill({
          json: {
            enabled: true,
            phase,
            phase_token: token,
            message:
              phase === 'switches'
                ? 'Set the switches for loading, then confirm.'
                : 'Follow the sensor instructions before continuing.',
            setup_required: true,
            can_accept_setup: false,
          },
        });
      });
      await gotoApp(page);
      const dialog = page.getByRole('dialog', { name: 'Start your session' });
      await expect(dialog).toBeVisible();
      await expect(dialog.getByRole('button', { name: 'Open setup', exact: true })).toHaveCount(0);
      const switches = dialog.getByRole('button', { name: 'Switches set', exact: true });
      const box = (await switches.boundingBox())!;
      expect(box.height).toBeGreaterThanOrEqual(44);
      expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
      await page.screenshot({ path: test.info().outputPath('normal-startup-switches.png') });
      await switches.tap();
      await dialog.getByRole('button', { name: 'Reset pressed', exact: true }).tap();
      await dialog.getByRole('button', { name: 'Unit reassembled and positioned', exact: true }).tap();
      await expect(dialog.getByRole('button', { name: 'Use measured setup and start session' })).toHaveCount(0);
      await dialog.getByRole('button', { name: 'Open setup', exact: true }).tap();
      await expect(dialog).toHaveCount(0);
      await expect(page.getByRole('button', { name: 'Setup', exact: true })).toHaveAttribute('aria-pressed', 'true');
      expect(requests).toEqual([
        { action: 'switches_set', phase_token: 'switch-token' },
        { action: 'reset_pressed', phase_token: 'reset-token' },
        { action: 'reassembled', phase_token: 'reassemble-token' },
      ]);
    });
  });
}

test('retries a refused reassembly after fresh status and accepts measured setup into Live', async ({ page }) => {
  await page.route('**/api/**', (route) => route.fulfill({ status: 404, json: {} }));
  let phase = 'reassemble';
  let attempts = 0;
  let prepared = false;
  await page.route('**/api/normal-native/startup', async (route) => {
    if (route.request().method() === 'POST') {
      const body = route.request().postDataJSON();
      if (body.action === 'reassembled') {
        attempts += 1;
        if (attempts === 1) {
          await route.fulfill({ status: 409, json: { error: 'Hardware initialization is still finishing' } });
          return;
        }
        phase = 'setup';
      } else {
        expect(body).toEqual({ action: 'accept_setup', phase_token: 'setup-token' });
        phase = 'ready';
      }
    }
    await route.fulfill({
      json: {
        enabled: phase !== 'ready',
        phase,
        phase_token: `${phase}-token`,
        setup_required: phase !== 'ready',
        can_accept_setup: phase === 'setup',
      },
    });
  });
  await page.route('**/api/free-play', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        phase: 'recording',
        session_mode: 'normal_native',
        native_sync_enabled: true,
      },
    })
  );
  await page.route('**/api/native-sync', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        phase: prepared ? 'armed' : 'next',
        phase_token: 'attempt-token',
        message: prepared ? 'Make one swing.' : 'Prepare a new attempt.',
      },
    })
  );
  await page.route('**/api/native-sync/next', async (route) => {
    expect(route.request().postDataJSON()).toEqual({ phase_token: 'attempt-token' });
    prepared = true;
    await route.fulfill({ json: { accepted: true } });
  });
  await gotoApp(page);
  const dialog = page.getByRole('dialog', { name: 'Start your session' });
  const reassembled = dialog.getByRole('button', { name: 'Unit reassembled and positioned' });
  await reassembled.click();
  await expect(dialog.getByRole('alert')).toContainText('Hardware initialization');
  await expect(reassembled).toBeEnabled();
  await reassembled.click();
  await dialog.getByRole('button', { name: 'Use measured setup and start session' }).click();
  await expect(dialog).toHaveCount(0);
  await page.getByRole('button', { name: 'Close Select club' }).click();
  const prepare = page.getByRole('button', { name: 'Area empty; prepare next attempt' });
  await expect(prepare).toBeEnabled();
  expect(prepared).toBe(false);
  await prepare.click();
  await expect.poll(() => prepared).toBe(true);
  expect(attempts).toBe(2);
});
