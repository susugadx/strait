import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const { lockfileVersion, packages } = JSON.parse(readFileSync(new URL('package-lock.json', import.meta.url)));
assert.equal(lockfileVersion, 3);
assert.ok(packages[''] && Object.keys(packages).length > 1);
const buildOnly = new Set(['0BSD', 'Apache-2.0', 'BlueOak-1.0.0', 'BSD-3-Clause', 'ISC', 'MPL-2.0']);

for (const [path, pkg] of Object.entries(packages)) {
  if (!path) continue;
  assert.ok(pkg.license === 'MIT' || (pkg.dev === true && buildOnly.has(pkg.license)), path);
  if (pkg.inBundle) {
    // 同梱分は親の配布アーカイブで検証する。
    const i = path.lastIndexOf('/node_modules/');
    const parent = packages[path.slice(0, i)];
    assert.ok(i > 0 && !pkg.resolved && !parent?.inBundle
      && parent?.bundleDependencies?.includes(path.slice(i + '/node_modules/'.length)), path);
  } else {
    assert.ok(pkg.resolved?.startsWith('https://registry.npmjs.org/'), path);
    assert.match(pkg.integrity, /^sha512-[A-Za-z0-9+/]{86}==$/, path);
  }
}
console.log(`ロック済み依存 ${Object.keys(packages).length - 1} 件の取得元とライセンスを確認しました。`);
