// Windows の試験用ディレクトリの新規作成・所有権の確認・回収は起動元が行う。
import { lstatSync, realpathSync } from 'node:fs';
import { createRequire } from 'node:module';
import { tmpdir } from 'node:os';
import { win32 } from 'node:path';

function localPath(value) {
  if (!/^[a-z]:[\\/]/i.test(value)) throw new Error();
  const path = value.replaceAll('/', '\\').replace(/\\$/, '');
  if (path.slice(3).split('\\').some(part =>
    !part || /[. ]$|[:*?"<>|\x00-\x1f]/.test(part))) throw new Error();
  return path;
}

function prepareWindowsLaunch({ env, tempDir, stat, realPath, chdir, cwd }) {
  // Selenium は launch の子環境を設定する前に接続する。診断にも一時キーを出さない。
  if (env.SELENIUM_REMOTE_URL || env.DEBUG || env.DEBUG_FILE || env.PWDEBUG
      || env.npm_config_pwdebug || env.npm_package_config_pwdebug) throw new Error();

  // Playwright は Chromium の env ではなく Node 側の tmpdir に毎回新しい
  // プロファイルと成果物を作る。通常の一時領域への切り替えを許さない。
  const root = localPath(env.STRAIT_BROWSER_TEMP);
  const sameRoot = path => localPath(path).toLowerCase() === root.toLowerCase();
  if (![env.TMP, env.TEMP, env.TMPDIR ?? root, tempDir()].every(sameRoot)) throw new Error();
  let current = root.slice(0, 3);
  for (const part of root.slice(3).split('\\')) {
    current = win32.join(current, part);
    if (!stat(current).isDirectory()) throw new Error();
  }
  if (!sameRoot(realPath(root))) throw new Error();

  const system = localPath(env.SYSTEMROOT);
  const executablePath = localPath(env.STRAIT_CHROMIUM);

  // Chromium は Node の作業先を継承し、Windows が相対パスにキャッシュを作る場合がある。
  // 試験専用の Node 子プロセスでのみ実行し、失敗時も終了まで元の作業先に戻さない。
  chdir(root);
  const directory = cwd();
  if (!sameRoot(directory) || !sameRoot(realPath(directory))) throw new Error();

  return {
    executablePath,
    chromiumSandbox: true,
    args: ['--no-proxy-server', '--disable-background-networking'],
    env: {
      SYSTEMROOT: system, WINDIR: system, TMP: root, TEMP: root,
      USERPROFILE: root, APPDATA: root, LOCALAPPDATA: root,
    },
  };
}

const runtime = {
  platform: process.platform, env: process.env, load: createRequire(import.meta.url),
  tempDir: tmpdir, stat: lstatSync, realPath: realpathSync.native,
  chdir: path => process.chdir(path), cwd: () => process.cwd(),
};

export async function launchChromium(args, host = runtime) {
  const { env, load } = host;
  if (host.platform !== 'win32') {
    const { chromium } = load(env.STRAIT_PLAYWRIGHT ?? 'playwright-core');
    const options = { executablePath: env.STRAIT_CHROMIUM };
    if (args) options.args = args;
    return chromium.launch(options);
  }
  try {
    const driver = localPath(env.STRAIT_PLAYWRIGHT);
    const options = prepareWindowsLaunch(host);
    const { chromium } = load(driver);
    return await chromium.launch(options);
  } catch {
    throw new Error('Windows の隔離したブラウザーを起動できませんでした');
  }
}
