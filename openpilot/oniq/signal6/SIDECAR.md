This local build uses the official PyPI ONNX Runtime 1.32.0 wheel for CPython 3.12, Linux aarch64, glibc 2.28 or newer. The exact download URL, wheel SHA256, extracted file hashes and model hash are pinned in sidecar.json. The module is loaded only after the optional feature is enabled and every sidecar file passes verification. Verification performs local reads only.

Build on the Mac from the isolated signal-round6 checkout with the following command, substituting explicit local output and trained-model paths.

```sh
python3 -m openpilot.oniq.signal6.sidecar --output /absolute/local/bundle --model /absolute/local/int416.onnx
```

The command fetches the official wheel, verifies its complete hash, extracts the pinned extension and shared provider bridge with their notices, and copies the verified local model. It does not invoke pip, install files, contact a device or download weights. The prepared files total 34,540,607 bytes, below the 100 MB limit. The temporary wheel download is 23,196,724 bytes. No individual file exceeds 100 MB. Binaries and trained weights are excluded from the commit. No installation was performed.

ONNX Runtime is distributed under MIT. LICENSE.onnxruntime and ThirdPartyNotices.txt come directly from the verified wheel and must accompany its extension and provider bridge. The source license is linked in the manifest. The YOLOX implementation is Apache-2.0. This model was trained on AI Hub 188 and its weights remain on user-owned machines. Distribution rights for the trained weights are not expanded by this runtime package.

The model is tiny2 selected YOLOX-tiny with unchanged trained weights, fixed 416 by 192 input and static int8 quantization. Its SHA256 is f616af6ebe6ace8664f9cbaea70c3de21cd7ca6a599735113fb6ed8dd56257bb. The local quantization recipe and calibration evidence remain in openpilot-lab under .work/artifacts/signal-round6. The observer must handle absent files, hash mismatch and loader failures by disabling this optional feature. This sidecar adds no braking connection.
