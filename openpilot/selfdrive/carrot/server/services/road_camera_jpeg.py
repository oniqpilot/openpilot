"""Read the live VisionIPC road buffer and write length-prefixed JPEGs to stdout."""

import select
import struct
import sys
import time

import cv2
import numpy as np
from msgq.visionipc import VisionIpcClient, VisionStreamType

MAX_WIDTH = 768
FRAME_INTERVAL = 0.125


def encode_frame(buffer):
  width, height, stride = buffer.width, buffer.height, buffer.stride
  y = np.frombuffer(buffer.data, dtype=np.uint8, count=height * stride).reshape(height, stride)[:, :width]
  uv = np.frombuffer(buffer.data, dtype=np.uint8, count=height * stride // 2, offset=buffer.uv_offset)
  uv = uv.reshape(height // 2, stride // 2, 2)[:, :width // 2]
  scaled_width = min(width, MAX_WIDTH)
  scaled_height = round(height * scaled_width / width / 2) * 2
  if (scaled_width, scaled_height) != (width, height):
    y = cv2.resize(y, (scaled_width, scaled_height), interpolation=cv2.INTER_AREA)
    uv = cv2.resize(uv, (scaled_width // 2, scaled_height // 2), interpolation=cv2.INTER_AREA)
  bgr = cv2.cvtColorTwoPlane(y, uv, cv2.COLOR_YUV2BGR_NV12)
  ok, jpeg = cv2.imencode(".jpg", bgr, [cv2.IMWRITE_JPEG_QUALITY, 72])
  return jpeg.tobytes() if ok else None


STREAMS = {
  "road": VisionStreamType.VISION_STREAM_ROAD,
  "wide": VisionStreamType.VISION_STREAM_WIDE_ROAD,
}


def main(camera_name="road"):
  cv2.setNumThreads(1)
  camera = VisionIpcClient("camerad", STREAMS[camera_name], True)
  out = sys.stdout.buffer
  # The server owns the write end of stdin. EOF also stops us if it crashes.
  while not select.select([sys.stdin], [], [], 0)[0]:
    if not camera.is_connected() and not camera.connect(False):
      time.sleep(FRAME_INTERVAL)
      continue
    start = time.monotonic()
    buffer = camera.recv(timeout_ms=100)
    if buffer is None:
      continue
    if jpeg := encode_frame(buffer):
      out.write(struct.pack(">I", len(jpeg)))
      out.write(jpeg)
      out.flush()
    time.sleep(max(0, FRAME_INTERVAL - (time.monotonic() - start)))


if __name__ == "__main__":
  main(*sys.argv[1:])
