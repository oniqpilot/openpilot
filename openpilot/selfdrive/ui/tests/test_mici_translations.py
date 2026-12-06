import ast
from pathlib import Path

from openpilot.system.ui.lib.multilang import TRANSLATIONS_DIR, load_translations


def _static_message(node):
  if isinstance(node, ast.Constant) and isinstance(node.value, str):
    return node.value
  if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
    left, right = _static_message(node.left), _static_message(node.right)
    if left is not None and right is not None:
      return left + right
  return None


def test_mici_messages_have_korean_translations():
  translations, plurals = load_translations(TRANSLATIONS_DIR.joinpath("app_ko.po"))
  missing = []
  root = Path(__file__).resolve().parents[1] / "mici"
  for path in sorted(root.rglob("*.py")):
    if "tests" in path.relative_to(root).parts:
      continue
    for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
      if not isinstance(node, ast.Call) or not isinstance(node.func, ast.Name) or not node.args:
        continue
      message = _static_message(node.args[0])
      if message is None:
        continue
      if node.func.id in ("tr", "tr_noop"):
        translated = bool(translations.get(message, "").strip())
      elif node.func.id == "trn":
        translated = any(form.strip() for form in plurals.get(message, []))
      else:
        continue
      if not translated:
        missing.append(f"{path.relative_to(root)}:{node.lineno}: {message!r}")

  assert not missing, "Missing Korean translations:\n" + "\n".join(missing)
