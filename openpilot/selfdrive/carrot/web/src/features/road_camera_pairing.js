import { sha256Hex, utf8Bytes } from "./settings/documentation_hash.js";

export function roadCameraProof(pin, nonce) {
  const key = utf8Bytes(pin);
  const message = utf8Bytes(nonce);
  const inner = new Uint8Array(64 + message.length);
  const outer = new Uint8Array(64 + 32);
  inner.fill(0x36, 0, 64);
  outer.fill(0x5c, 0, 64);
  for (let index = 0; index < key.length; index += 1) {
    inner[index] ^= key[index];
    outer[index] ^= key[index];
  }
  inner.set(message, 64);
  const digest = sha256Hex(inner);
  for (let index = 0; index < 32; index += 1) {
    outer[64 + index] = Number.parseInt(digest.slice(index * 2, index * 2 + 2), 16);
  }
  return sha256Hex(outer);
}
