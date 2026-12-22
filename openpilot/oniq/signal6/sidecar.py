"""Verify local sidecar files. Network access exists only in the explicit build CLI."""
import argparse
import hashlib
import io
import json
from pathlib import Path
import shutil
import urllib.request
import zipfile

MANIFEST = Path(__file__).with_name('sidecar.json')


def manifest():
  return json.loads(MANIFEST.read_text())


def check_file(path, spec):
  if path.is_symlink() or not path.is_file() or path.stat().st_size != spec['size']:
    raise ValueError(f"sidecar file missing or wrong size: {spec['name']}")
  digest = hashlib.sha256()
  with path.open('rb') as source:
    while block := source.read(1024 * 1024):
      digest.update(block)
  if digest.hexdigest() != spec['sha256']:
    raise ValueError(f"sidecar hash mismatch: {spec['name']}")


def verified_files(root: Path) -> tuple[Path, Path]:
  """Return extension and model after every pinned file has passed verification."""
  info = manifest()
  specs = info['runtime']['files'] + [info['model']]
  if sum(spec['size'] for spec in specs) >= info['max_bytes']:
    raise ValueError('sidecar exceeds size limit')
  for spec in specs:
    check_file(root / spec['name'], spec)
  return root / specs[0]['name'], root / info['model']['name']


def build(root: Path, model: Path):
  """Fetch the pinned official wheel and assemble a local build without installing it."""
  info = manifest()
  check_file(model, info['model'])
  wheel = info['runtime']['wheel']
  if wheel['size'] >= info['max_bytes']:
    raise ValueError('wheel exceeds size limit')
  request = urllib.request.Request(wheel['url'], headers={'User-Agent': 'signal6-sidecar/1'})
  with urllib.request.urlopen(request, timeout=30) as response:
    payload = response.read(wheel['size'] + 1)
  if len(payload) != wheel['size'] or hashlib.sha256(payload).hexdigest() != wheel['sha256']:
    raise ValueError('official wheel verification failed')
  root.mkdir(parents=True, exist_ok=True)
  with zipfile.ZipFile(io.BytesIO(payload)) as archive:
    for spec in info['runtime']['files']:
      payload = archive.read(spec['source'])
      if len(payload) != spec['size'] or hashlib.sha256(payload).hexdigest() != spec['sha256']:
        raise ValueError('wheel member verification failed')
      (root / spec['name']).write_bytes(payload)
  target = root / info['model']['name']
  if model.resolve() != target.resolve():
    shutil.copyfile(model, target)
  verified_files(root)
  return sum(spec['size'] for spec in info['runtime']['files']) + info['model']['size']


if __name__ == '__main__':
  parser = argparse.ArgumentParser(description='Assemble a local build sidecar. Does not install or contact a device.')
  parser.add_argument('--output', type=Path, required=True)
  parser.add_argument('--model', type=Path, required=True)
  args = parser.parse_args()
  print(f'{build(args.output, args.model)} verified bytes')
