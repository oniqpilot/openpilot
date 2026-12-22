import hashlib
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from . import sidecar


class TestSidecar(unittest.TestCase):
  def setUp(self):
    self.temp = tempfile.TemporaryDirectory()
    self.addCleanup(self.temp.cleanup)
    self.root = Path(self.temp.name)
    specs = []
    for name, data in [('runtime.so', b'extension'), ('LICENSE', b'license'), ('model.onnx', b'model')]:
      (self.root / name).write_bytes(data)
      specs.append({'name': name, 'size': len(data), 'sha256': hashlib.sha256(data).hexdigest()})
    self.info = {'max_bytes': 100, 'runtime': {'files': specs[:2]}, 'model': specs[2]}
    self.patch = patch.object(sidecar, 'manifest', return_value=self.info)
    self.patch.start()
    self.addCleanup(self.patch.stop)

  def test_valid_files(self):
    self.assertEqual(sidecar.verified_files(self.root), (self.root / 'runtime.so', self.root / 'model.onnx'))

  def test_missing_and_corrupt(self):
    for name in ('runtime.so', 'LICENSE', 'model.onnx'):
      with self.subTest(name=name):
        path = self.root / name
        data = path.read_bytes()
        path.unlink()
        with self.assertRaises(ValueError):
          sidecar.verified_files(self.root)
        path.write_bytes(b'?' * len(data))
        with self.assertRaises(ValueError):
          sidecar.verified_files(self.root)
        path.write_bytes(data)

  def test_symlink_rejected(self):
    model = self.root / 'model.onnx'
    target = self.root / 'external'
    model.rename(target)
    model.symlink_to(target)
    with self.assertRaises(ValueError):
      sidecar.verified_files(self.root)

  def test_size_limit(self):
    self.info['max_bytes'] = 1
    with self.assertRaises(ValueError):
      sidecar.verified_files(self.root)

  def test_bad_model_prevents_download(self):
    (self.root / 'model.onnx').write_bytes(b'wrong')
    with patch.object(sidecar.urllib.request, 'urlopen') as download:
      with self.assertRaises(ValueError):
        sidecar.build(self.root / 'output', self.root / 'model.onnx')
      download.assert_not_called()

  def test_wrong_wheel_prevents_output(self):
    self.info['runtime']['wheel'] = {'size': 5, 'sha256': '0' * 64, 'url': 'https://example.invalid/wheel'}
    response = unittest.mock.MagicMock()
    response.__enter__.return_value.read.return_value = b'wrong'
    with patch.object(sidecar.urllib.request, 'urlopen', return_value=response):
      with self.assertRaises(ValueError):
        sidecar.build(self.root / 'output', self.root / 'model.onnx')
    self.assertFalse((self.root / 'output').exists())
