// Runs the real inline script of the "PR description completeness" job against mocked GitHub data.
import { readFileSync } from 'node:fs';
import { join } from 'node:path';
import { describe, expect, it } from 'vitest';

const REPO = join(__dirname, '..', '..');
const TEMPLATE = readFileSync(join(REPO, '.github', 'pull_request_template.md'), 'utf8');

function descriptionScript(): string {
  const lines = readFileSync(join(REPO, '.github', 'workflows', 'pr-checks.yml'), 'utf8').split('\n');
  const step = lines.findIndex((l) => l.includes('name: Validate required PR sections are filled in'));
  const start = lines.findIndex((l, i) => i > step && /^\s*script: \|\s*$/.test(l)) + 1;
  const indent = lines[start].match(/^\s*/)![0].length;
  const body: string[] = [];
  for (const line of lines.slice(start)) {
    if (line.trim() !== '' && line.match(/^\s*/)![0].length < indent) break;
    body.push(line.slice(indent));
  }
  return body.join('\n');
}

const SCRIPT = descriptionScript();
const missingSection = (heading: string) =>
  new RegExp(`must be filled in:[^]*?  - "${heading.replace(/[()?]/g, '\\$&')}"`);
const AsyncFunction = Object.getPrototypeOf(async () => {}).constructor;

async function runCheck({
  body,
  labels = [],
  files = ['ui/src/App.tsx'],
}: {
  body: string;
  labels?: string[];
  files?: string[];
}) {
  const failures: string[] = [];
  const context = {
    repo: { owner: 'o', repo: 'r' },
    payload: {
      pull_request: { number: 1, body, user: { login: 'contributor' }, labels: labels.map((name) => ({ name })) },
    },
  };
  const core = { info: () => {}, setFailed: (message: string) => failures.push(message) };
  const github = {
    rest: { pulls: { listFiles: {} } },
    paginate: async () => files.map((filename) => ({ filename, status: 'modified' })),
  };
  await new AsyncFunction('context', 'core', 'github', SCRIPT)(context, core, github);
  return failures.join('\n');
}

function filledTemplate({ ticked = false, manual = 'Dragged the chip row on the Pi.' } = {}): string {
  return TEMPLATE.replace('## Why was this required?\n', '## Why was this required?\n\nThe row clipped.\n')
    .replace('## Automated tests\n', '## Automated tests\n\nAdded a drag test.\n')
    .replace('## Manual (human) testing\n', `## Manual (human) testing\n\n${manual}\n`)
    .replace('- [ ] No visible UI change', ticked ? '- [x] No visible UI change' : '- [ ] No visible UI change');
}

describe('PR description completeness check', () => {
  it('fails an untouched template, even though it contains the unticked box', async () => {
    const failure = await runCheck({ body: TEMPLATE });
    expect(failure).toMatch(missingSection('Manual (human) testing'));
    expect(failure).toMatch(missingSection('Why was this required?'));
  });

  it('treats a section holding only the unticked box as empty', async () => {
    const failure = await runCheck({ body: filledTemplate({ manual: '' }) });
    expect(failure).toMatch(missingSection('Manual (human) testing'));
    expect(failure).not.toMatch(missingSection('Automated tests'));
  });

  it('treats a section holding only the ticked box as empty', async () => {
    const failure = await runCheck({ body: filledTemplate({ ticked: true, manual: '' }) });
    expect(failure).toMatch(missingSection('Manual (human) testing'));
    expect(failure).not.toContain('contains no images');
  });

  it('requires images for UI changes when nothing opts out', async () => {
    expect(await runCheck({ body: filledTemplate() })).toContain('contains no images');
  });

  it('accepts the ticked "No visible UI change" box without a label', async () => {
    expect(await runCheck({ body: filledTemplate({ ticked: true }) })).toBe('');
  });

  it('still accepts the no-screenshots-needed label', async () => {
    expect(await runCheck({ body: filledTemplate(), labels: ['no-screenshots-needed'] })).toBe('');
  });

  it('does not count a ticked box hidden in an HTML comment', async () => {
    const body = filledTemplate().replace('## Checklist', '<!-- - [x] No visible UI change -->\n\n## Checklist');
    expect(await runCheck({ body })).toContain('contains no images');
  });

  it('accepts a screenshot', async () => {
    const body = filledTemplate({ manual: '![chips](https://github.com/user-attachments/assets/abc-123)' });
    expect(await runCheck({ body })).toBe('');
  });

  it('skips the screenshot rule when no UI source changed', async () => {
    expect(await runCheck({ body: filledTemplate(), files: ['src/openflight/server.py'] })).toBe('');
  });
});
