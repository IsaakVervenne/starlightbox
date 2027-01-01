// Decodes cells for the photo quads, so neither the decoding nor the mipmaps cost the main
// thread a frame. A Worker of its own: the cloud Worker can be busy with a layout for hundreds of milliseconds.
// { id, bytes } → { id, cell: { w, h, data } }, or { id, cell: null } for bytes that are not a picture.
import { CELL_SIZE, fitCell, mipChain } from './cellImage.js';

let ctx = null;

async function decode(bytes) {
  // The file's own orientation and its colours as sRGB, both the defaults: what an <img> shows.
  const bitmap = await createImageBitmap(new Blob([bytes]));
  ctx ??= new OffscreenCanvas(CELL_SIZE, CELL_SIZE).getContext('2d', { willReadFrequently: true });
  const { w, h } = fitCell(bitmap.width, bitmap.height);
  // Black under a picture with transparency; a quad is always opaque.
  ctx.fillStyle = '#000';
  ctx.fillRect(0, 0, CELL_SIZE, CELL_SIZE);
  ctx.drawImage(bitmap, 0, 0, w, h);
  bitmap.close();
  return { w, h, data: mipChain(ctx.getImageData(0, 0, CELL_SIZE, CELL_SIZE).data, w, h) };
}

self.onmessage = async ({ data: { id, bytes } }) => {
  try {
    const cell = await decode(bytes);
    self.postMessage({ id, cell }, [cell.data.buffer]);
  } catch {
    self.postMessage({ id, cell: null });
  }
};
