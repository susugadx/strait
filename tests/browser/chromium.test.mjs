import assert from 'node:assert/strict';
import test from 'node:test';
import { launchChromium } from './chromium.mjs';

const root = 'D:\\試験 用\\run';
const env = {
  STRAIT_PLAYWRIGHT: 'D:\\modules\\playwright-core', STRAIT_CHROMIUM: 'D:\\bin\\chrome.exe',
  SYSTEMROOT: 'C:\\Windows', STRAIT_BROWSER_TEMP: root, TMP: root, TEMP: root,
  USERPROFILE: 'C:\\Users\\example', LOCALAPPDATA: 'C:\\Users\\example\\AppData\\Local',
  PATH: 'D:\\bin', PGPASSWORD: 'dummy', HTTP_PROXY: 'dummy',
};

function fixture(overrides = {}) {
  const loaded = [];
  let directory = 'D:\\repository';
  const host = {
    platform: 'win32', env, tempDir: () => root, realPath: path => path,
    cwd: () => directory, chdir: path => { directory = path; },
    stat: () => ({ isDirectory: () => true }),
    load(path) {
      loaded.push(path);
      return { chromium: { launch: async options => options } };
    },
    ...overrides,
  };
  return { host, loaded };
}

test('Windows は試行ごとの領域とシステムだけを渡し、通常プロファイルや資格を継承しない', async () => {
  const { host, loaded } = fixture({ env: { ...env, TMPDIR: root, TMP: root + '\\' } });
  const options = await launchChromium(undefined, host);
  assert.deepEqual(loaded, [env.STRAIT_PLAYWRIGHT]);
  assert.equal(options.executablePath, env.STRAIT_CHROMIUM);
  assert.equal(options.chromiumSandbox, true);
  assert.ok(options.args.includes('--no-proxy-server'));
  assert.ok(options.args.includes('--disable-background-networking'));
  assert.ok(!options.args.some(arg => /^(--no-sandbox|--user-data-dir)/.test(arg)));
  assert.deepEqual(options.env, {
    SYSTEMROOT: env.SYSTEMROOT, WINDIR: env.SYSTEMROOT, TMP: root, TEMP: root,
    USERPROFILE: root, APPDATA: root, LOCALAPPDATA: root,
  });
});

test('Windows は読込と起動の前に専用の作業先に移り、終了まで戻さない', async () => {
  const observed = [];
  const { host } = fixture({
    load() {
      observed.push(host.cwd());
      return { chromium: { launch() { observed.push(host.cwd()); } } };
    },
  });
  await launchChromium(undefined, host);
  assert.deepEqual(observed, [root, root]);
  assert.equal(host.cwd(), root);
});

test('作業先の変更失敗と移動後のパス・実体の不一致は読込前に拒否する', async () => {
  await refuses({ chdir() { throw new Error('dummy'); } });
  await refuses({ chdir() {} });
  let moved = false;
  await refuses({
    chdir() { moved = true; },
    cwd: () => root,
    realPath: path => moved ? 'D:\\other' : path,
  });
});

async function refuses(overrides) {
  const { host, loaded } = fixture(overrides);
  await assert.rejects(launchChromium(['--no-proxy-server'], host), /隔離したブラウザー/);
  assert.deepEqual(loaded, []);
}

test('必要な設定の欠落や一時領域の食い違いは Playwright 読込前に止める', async () => {
  for (const key of ['TMP', 'TEMP', 'STRAIT_BROWSER_TEMP', 'SYSTEMROOT', 'STRAIT_CHROMIUM', 'STRAIT_PLAYWRIGHT'])
    await refuses({ env: { ...env, [key]: undefined } });
  for (const key of ['TMP', 'TEMP', 'TMPDIR'])
    await refuses({ env: { ...env, [key]: 'C:\\other' } });
  await refuses({ tempDir: () => 'C:\\other' });
  await refuses({ realPath: () => 'D:\\other' });
  await refuses({ stat: path => ({ isDirectory: () => path === root }) });
});

test('相対パス・親への移動・共有先を試行用に使わない', async () => {
  for (const path of ['dir', 'D:relative', 'D:\\tmp\\..\\other', '\\\\server\\share', 'D:\\'])
    await refuses({ env: { ...env, STRAIT_BROWSER_TEMP: path, TMP: path, TEMP: path }, tempDir: () => path });
  await refuses({ env: { ...env, STRAIT_PLAYWRIGHT: 'playwright-core' } });
  await refuses({ env: { ...env, STRAIT_CHROMIUM: 'chrome.exe' } });
});

test('外部接続・診断の環境設定を Playwright に読ませない', async () => {
  for (const name of ['SELENIUM_REMOTE_URL', 'DEBUG', 'DEBUG_FILE', 'PWDEBUG',
    'npm_config_pwdebug', 'npm_package_config_pwdebug'])
    await refuses({ env: { ...env, [name]: 'dummy' } });
});

test('起動失敗の詳細を呼出元へ漏らさず、設定を変えて再試行しない', async () => {
  let attempts = 0;
  const { host } = fixture({ load: () => ({ chromium: { launch: async () => {
    attempts++;
    throw new Error('dummy');
  } } }) });
  await assert.rejects(launchChromium(undefined, host), error => {
    assert.doesNotMatch(error.stack, /dummy/);
    return true;
  });
  assert.equal(attempts, 1);
  assert.equal(host.cwd(), root);
});

test('Linux は指定した実行ファイルと引数、指定なしのパッケージ解決を維持する', async () => {
  const linux = { STRAIT_PLAYWRIGHT: '/local/playwright-core', STRAIT_CHROMIUM: '/local/chrome' };
  const { host, loaded } = fixture({ platform: 'linux', env: linux });
  for (const args of [['--no-proxy-server'], ['--disable-background-networking'],
    ['--no-proxy-server', '--disable-background-networking'],
    ['--disable-background-networking', '--no-proxy-server']]) {
    assert.deepEqual(await launchChromium(args, host), { executablePath: linux.STRAIT_CHROMIUM, args });
  }
  assert.equal(host.cwd(), 'D:\\repository');
  assert.deepEqual(loaded, Array(4).fill(linux.STRAIT_PLAYWRIGHT));
  const fallback = fixture({ platform: 'linux', env: {} });
  assert.deepEqual(await launchChromium(undefined, fallback.host), { executablePath: undefined });
  assert.deepEqual(fallback.loaded, ['playwright-core']);
});
