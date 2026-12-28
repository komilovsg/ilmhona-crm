// A phone photo of a signature or a seal is made small in the browser before it is sent: the
// hosting caps a request body at about 4.5 MB, and a camera picture is often bigger.

export const MAX_SIDE = 2000;
export const MAX_UPLOAD_BYTES = 2 * 1024 * 1024;

/** The size with the longest side at most `max`, proportions kept; never enlarged. */
export function fitSize(width: number, height: number, max = MAX_SIDE): { width: number; height: number } {
  const scale = Math.min(1, max / Math.max(width, height));

  return { width: Math.max(1, Math.round(width * scale)), height: Math.max(1, Math.round(height * scale)) };
}

const invalid = (reason: string) => ({ status: 422, code: "cert_asset_invalid", params: { reason } });

/**
 * An upright PNG (when the picture has transparency) or JPEG under `MAX_UPLOAD_BYTES`. Throws the
 * same shape of error as the API when the browser cannot read the file (HEIC outside Safari).
 */
export async function prepareImage(file: Blob): Promise<{ blob: Blob; name: string }> {
  let bitmap: ImageBitmap;

  try {
    bitmap = await createImageBitmap(file, { imageOrientation: "from-image" });
  } catch {
    throw invalid("format");
  }
  try {
    for (let side = MAX_SIDE; side >= 500; side = Math.round(side * 0.75)) {
      const { width, height } = fitSize(bitmap.width, bitmap.height, side);
      const canvas = document.createElement("canvas");

      canvas.width = width;
      canvas.height = height;
      const ctx = canvas.getContext("2d");

      if (!ctx) break;
      ctx.drawImage(bitmap, 0, 0, width, height);
      const pixels = ctx.getImageData(0, 0, width, height).data;
      let transparent = false;

      for (let i = 3; i < pixels.length && !transparent; i += 4) transparent = pixels[i] < 250;
      const type = transparent ? "image/png" : "image/jpeg";
      const blob = await new Promise<Blob | null>((done) => canvas.toBlob(done, type, 0.9));

      if (blob && blob.size <= MAX_UPLOAD_BYTES) return { blob, name: transparent ? "image.png" : "image.jpg" };
    }
  } finally {
    bitmap.close();
  }
  throw invalid("too_large");
}
