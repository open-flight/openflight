import { expect, test } from '@playwright/test';
import { gotoApp, KIOSK_VIEWPORTS } from './helpers';

for (const viewport of [{ width: 640, height: 400 }, ...KIOSK_VIEWPORTS]) {
  test.describe(`normal session ${viewport.width}x${viewport.height}`, () => {
    test.use({ viewport, hasTouch: true });
    test('photos stay in Live, reject stale targets, and finish the current session locally', async ({ page }) => {
      let phase = 'recording';
      let enabled = true;
      let paused: object | null = null;
      const target = { run_id: 'current-run', shot_number: 7, raw_capture: 'capture-7' };
      let latestTarget = target;
      const photos: object[] = [];
      const actions: string[] = [];
      await page.route('**/api/**', (route) => route.fulfill({ status: 404, json: {} }));
      const state = () => ({
        enabled,
        phase,
        session_mode: 'normal_native',
        paused,
        bundle: phase === 'ready' ? { name: 'current-session.zip', download_url: '/api/current-session.zip' } : null,
      });
      await page.route('**/api/free-play', async (route) => {
        if (route.request().method() === 'POST') {
          const { action } = route.request().postDataJSON();
          actions.push(action);
          if (action === 'stop') phase = 'packaging';
          if (action === 'close') enabled = false;
        }
        await route.fulfill({ json: state() });
      });
      await page.route('**/api/free-play/pause', async (route) => {
        paused = { cause: 'photo', photo_target: target };
        await route.fulfill({ json: state() });
      });
      await page.route('**/api/free-play/view.jpg*', (route) =>
        route.fulfill({
          contentType: 'image/svg+xml',
          body: '<svg xmlns="http://www.w3.org/2000/svg" width="320" height="180"><rect width="320" height="180" fill="gray"/></svg>',
        })
      );
      await page.route('**/api/free-play/photo', async (route) => {
        const body = route.request().postDataJSON();
        photos.push(body);
        expect(body.photo_target).toEqual(target);
        if (body.action === 'capture' && JSON.stringify(body.photo_target) !== JSON.stringify(latestTarget)) {
          await route.fulfill({ status: 409, json: { error: 'Photo target changed; pause again for a fresh target' } });
        } else {
          paused = null;
          await route.fulfill({ json: state() });
        }
      });
      await gotoApp(page);
      await page.getByRole('button', { name: 'Close Select club' }).tap();
      await page.getByRole('button', { name: 'Photograph the face' }).tap();
      const dialog = page.getByRole('dialog', { name: 'Photograph the face' });
      await expect(dialog).toBeVisible();
      const capture = dialog.getByRole('button', { name: 'Capture photo' });
      await expect(capture).toBeEnabled();
      for (const button of await dialog.getByRole('button').all()) {
        const box = (await button.boundingBox())!;
        expect(box.height).toBeGreaterThanOrEqual(44);
        expect(box.x).toBeGreaterThanOrEqual(0);
        expect(box.x + box.width).toBeLessThanOrEqual(viewport.width);
        expect(box.y + box.height).toBeLessThanOrEqual(viewport.height);
      }
      await page.screenshot({ path: test.info().outputPath('normal-photo.png') });
      latestTarget = { ...target, shot_number: 8, raw_capture: 'capture-8' };
      await capture.tap();
      await expect(dialog.getByRole('alert')).toContainText('Photo target changed');
      await expect(dialog).toBeVisible();
      await dialog.getByRole('button', { name: 'Skip photo' }).tap();
      await expect(dialog).toHaveCount(0);
      expect(photos).toEqual([
        { action: 'capture', photo_target: target },
        { action: 'skip', photo_target: target },
      ]);
      await expect(page).toHaveURL(/\/$/);
      await page.getByRole('button', { name: 'Stop & package', exact: true }).tap();
      await expect(page.getByRole('button', { name: 'Stop & package', exact: true })).toBeDisabled();
      phase = 'ready';
      const save = page.getByRole('link', { name: 'Save session' });
      await expect(save).toHaveAttribute('href', '/api/current-session.zip');
      await expect(page.getByText(/send it from the tester page/)).toHaveCount(0);
      await page.getByRole('button', { name: 'Done', exact: true }).tap();
      await expect(save).toHaveCount(0);
      await expect(page).toHaveURL(/\/$/);
      expect(actions).toEqual(['stop', 'close']);
      await expect(page.locator('.panel-app__main')).toBeVisible();
    });
  });
}

test('a late photo response cannot resume a newer photo target', async ({ page }) => {
  await page.route('**/api/**', (route) => route.fulfill({ status: 404, json: {} }));
  let target = { shot_number: 1 };
  let releasePhoto: (() => void) | undefined;
  let photoStarted = false;
  await page.route('**/api/free-play', (route) =>
    route.fulfill({
      json: {
        enabled: true,
        session_mode: 'normal_native',
        native_sync_enabled: true,
        phase: 'recording',
        run_id: 'run',
        paused: { cause: 'photo', photo_target: target },
      },
    })
  );
  await page.route('**/api/free-play/view.jpg*', (route) =>
    route.fulfill({
      contentType: 'image/svg+xml',
      body: '<svg xmlns="http://www.w3.org/2000/svg" width="10" height="10"/>',
    })
  );
  await page.route('**/api/free-play/photo', async (route) => {
    photoStarted = true;
    await new Promise<void>((resolve) => {
      releasePhoto = resolve;
    });
    await route.fulfill({ json: { paused: null } });
  });
  await gotoApp(page);
  const dialog = page.getByRole('dialog', { name: 'Photograph the face' });
  await dialog.getByRole('button', { name: 'Capture photo' }).click();
  await expect.poll(() => photoStarted).toBe(true);
  await expect(dialog.getByRole('button', { name: 'Skip photo' })).toBeDisabled();
  await expect(page.getByRole('button', { name: 'Stop & package', exact: true })).toBeDisabled();
  target = { shot_number: 2 };
  await expect(dialog.getByRole('button', { name: 'Capture photo' })).toBeEnabled();
  releasePhoto!();
  await expect(page.getByRole('button', { name: 'Stop & package', exact: true })).toBeEnabled();
  await expect(dialog).toBeVisible();
  await expect(page.getByRole('button', { name: 'Resume', exact: true })).toBeVisible();
});
