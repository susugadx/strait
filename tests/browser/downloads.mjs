import assert from 'node:assert/strict';
import { createHash } from 'node:crypto';

export async function download(page, button, filename) {
  const arrived = page.waitForEvent('download');
  await button.click();
  const file = await arrived;
  assert.equal(file.suggestedFilename(), filename);
  const stream = await file.createReadStream();
  const chunks = [];
  for await (const chunk of stream) chunks.push(chunk);
  return Buffer.concat(chunks);
}

export async function comparePng(canvas, png) {
  assert.ok(png.length > 24 && png.subarray(0, 8).equals(Buffer.from('89504e470d0a1a0a', 'hex')));
  assert.equal(png.toString('ascii', 12, 16), 'IHDR');
  const actual = await canvas.evaluate(async (visible, encoded) => {
    const { width, height } = visible;
    const bytes = Uint8Array.from(atob(encoded), char => char.charCodeAt(0));
    const image = await createImageBitmap(new Blob([bytes], { type: 'image/png' }));
    try {
      if (image.width !== width || image.height !== height) return { width, height, equal: false };
      const copy = new OffscreenCanvas(width, height).getContext('2d');
      copy.drawImage(image, 0, 0);
      const before = visible.getContext('2d').getImageData(0, 0, width, height).data;
      const after = copy.getImageData(0, 0, width, height).data;
      const nonblank = before.some((value, index) => value !== before[index % 4]);
      return { width, height, equal: nonblank && before.every((value, index) => value === after[index]) };
    } finally {
      image.close();
    }
  }, png.toString('base64'));
  assert.equal(actual.width, png.readUInt32BE(16));
  assert.equal(actual.height, png.readUInt32BE(20));
  assert.equal(actual.equal, true, 'PNGの表示とプレビューの画素が一致しません');
  return { ...actual, fingerprint: createHash('sha256').update(png).digest('hex') };
}
