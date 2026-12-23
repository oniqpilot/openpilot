"""Load the pinned person model with the signal observer's pinned runtime. Local reads only."""
import importlib.util
import json
from pathlib import Path

from openpilot.oniq.signal6 import sidecar as signal_sidecar

RUNTIME = Path('/data/oniq/signal6')


def manifest():
  return json.loads(Path(__file__).with_name('sidecar.json').read_text())


def verified_files(root: Path, runtime: Path = RUNTIME) -> tuple[Path, Path]:
  specs = signal_sidecar.manifest()['runtime']['files']
  for spec in specs:
    signal_sidecar.check_file(runtime / spec['name'], spec)
  model = manifest()['model']
  signal_sidecar.check_file(root / model['name'], model)
  return runtime / specs[0]['name'], root / model['name']


def load_session(root: Path):
  library, model = verified_files(root)
  spec = importlib.util.spec_from_file_location('onnxruntime_pybind11_state', str(library))
  if spec is None or spec.loader is None:
    raise ImportError('runtime unavailable')
  runtime = importlib.util.module_from_spec(spec)
  spec.loader.exec_module(runtime)
  options = runtime.SessionOptions()
  options.intra_op_num_threads = 2
  options.inter_op_num_threads = 1
  session = runtime.InferenceSession(options, model.read_bytes(), False, False)
  session.initialize_session(['CPUExecutionProvider'], [{}], set())
  return session
