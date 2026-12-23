"""The bridge cannot publish or send CAN. Params writes are restricted to explicit settings and Hioniq* keys; any other
setting is written only by oniq/settings/store.change(), which checks the registry's rules (oniq/settings/tests/test_store.py).

The guard walks the code that ships (bridged.py, ws.py, stock.py, the vendored hioniq_bridge/, ...; not these tests) and flags:
- PubMaster, PubSocket, pub_sock: anything that can publish on msgq;
- sendcan, as a name or inside a string;
- a Params write (put*, remove, clear_all) whose key is not a string literal starting with "Hioniq",
  or one of the explicit exceptions for that source file (OTHER_KEYS);
- store.commit, the write inside store.change, called past its checks;
- a Params object the guard cannot follow: Params() bound to a name without "params" in it, or passed along.
A Params write is a write method called on Params(...) or on a name or attribute containing "params".
"""
import ast
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
PUBLISHERS = {"PubMaster", "PubSocket", "pub_sock"}
WRITES = {"put", "put_bool", "put_int", "put_float", "put_nonblocking", "put_bool_nonblocking", "remove", "clear_all"}
OWN_PREFIX = "Hioniq"
# The older speed limit and personality requests can persist only these non-Hioniq params.
OTHER_KEYS = {"bridged.py": frozenset({"FollowRoadSpeedLimit", "SpeedLimitOffsetKph", "LongitudinalPersonality"})}


def _is_params_call(node: ast.AST) -> bool:
  return isinstance(node, ast.Call) and (
    (isinstance(node.func, ast.Name) and node.func.id == "Params") or
    (isinstance(node.func, ast.Attribute) and node.func.attr == "Params"))


def _params_like(node: ast.AST) -> bool:
  if _is_params_call(node):
    return True
  name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else ""
  return "params" in name.lower()


def _target_names(node: ast.AST) -> list[str]:
  if isinstance(node, ast.Name):
    return [node.id]
  if isinstance(node, ast.Attribute):
    return [node.attr]
  return [""]


def violations(source: str, other_keys: frozenset[str] = frozenset()) -> list[str]:
  tree = ast.parse(source)
  parents = {child: node for node in ast.walk(tree) for child in ast.iter_child_nodes(node)}
  found = []
  for node in ast.walk(tree):
    line = getattr(node, "lineno", 0)
    name = node.id if isinstance(node, ast.Name) else node.attr if isinstance(node, ast.Attribute) else \
      node.name.rsplit(".", 1)[-1] if isinstance(node, ast.alias) else None
    if name in PUBLISHERS:
      found.append(f"{name} at line {line}")
    if name == "sendcan" or (isinstance(node, ast.Constant) and isinstance(node.value, str) and "sendcan" in node.value):
      found.append(f"sendcan at line {line}")

    if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in WRITES \
       and _params_like(node.func.value):
      key = node.args[0] if node.args else None
      if not (isinstance(key, ast.Constant) and isinstance(key.value, str) and
              (key.value.startswith(OWN_PREFIX) or key.value in other_keys)):
        found.append(f"Params.{node.func.attr} without a literal {OWN_PREFIX}* key at line {line}")

    if (isinstance(node, ast.Attribute) and node.attr == "commit" and isinstance(node.value, ast.Name) and node.value.id == "store") or \
       (isinstance(node, ast.ImportFrom) and node.module == "openpilot.oniq.settings.store"):
      found.append(f"a settings write past store.change at line {line}")

    if _is_params_call(node):
      parent = parents.get(node)
      if isinstance(parent, ast.Attribute):
        continue
      if isinstance(parent, (ast.Assign, ast.AnnAssign)):
        targets = parent.targets if isinstance(parent, ast.Assign) else [parent.target]
        if all("params" in n.lower() for t in targets for n in _target_names(t)):
          continue
      found.append(f"Params() bound where the guard cannot follow it at line {line}")

    if isinstance(node, ast.arg) and isinstance(node.annotation, ast.Name) and node.annotation.id == "Params" \
       and "params" not in node.arg.lower():
      found.append(f"Params argument {node.arg!r} at line {line}")
  return found


def shipped_files() -> list[Path]:
  return sorted(p for p in HERE.rglob("*.py") if "tests" not in p.relative_to(HERE).parts)


CAUGHT = [
  "from openpilot.cereal.messaging import PubMaster",
  "pm = messaging.PubMaster(['carState'])",
  "messaging.PubSocket()",
  "sock = messaging.pub_sock('carState')",
  "sock = messaging.sub_sock('sendcan')",
  "can_send(sendcan, msgs)",
  "Params().put('CarParams', b'')",
  "params.put_bool('IsDriverViewEnabled', True)",
  "self.params.put_nonblocking('OpenpilotEnabledToggle', '0')",
  "params.put_int('ClusterHud', 1)",
  "params.put(key, value)",
  "params.put(f'Hioniq{x}', value)",
  "params.remove('CarParams')",
  "Params().clear_all()",
  "p = Params()",
  "use(Params())",
  "def f(p: Params): pass",
  "store.commit(params, setting, ctx, True, False)",
  "from openpilot.oniq.settings.store import commit",
]

ALLOWED = [
  "params.put('HioniqBridgeStatus', status)",
  "self.params.put_bool('HioniqBridgeTripped', True)",
  "params.remove('HioniqBridgeStatus')",
  "Params().get('CarParams')",
  "params = Params()",
  "self.params = Params()",
  "def f(params: Params): pass",
  "self.remove(ws)",
  "store.change(self.params, ctx, key, value, base)",
  "slot.put_nowait(frame)",
  "messaging.sub_sock('carState', conflate=True)",
]


class TestReadOnly(unittest.TestCase):
  def test_the_guard_covers_the_daemon_the_transport_and_the_vendored_package(self):
    names = {p.relative_to(HERE).as_posix() for p in shipped_files()}
    self.assertLessEqual({"bridged.py", "ws.py", "stock.py", "diagnostics.py", "frame_log.py", "settings_hub.py", "hioniq_bridge/server.py",
                          "hioniq_bridge/live.py", "hioniq_bridge/__main__.py"}, names)

  def test_shipped_code_cannot_publish_send_can_or_write_other_params(self):
    for path in shipped_files():
      with self.subTest(path.relative_to(HERE).as_posix()):
        self.assertEqual(violations(path.read_text(), OTHER_KEYS.get(path.relative_to(HERE).as_posix(), frozenset())), [])

  def test_the_guard_catches_each_kind_of_write(self):
    for snippet in CAUGHT:
      with self.subTest(snippet):
        self.assertTrue(violations(snippet))

  def test_the_guard_lets_reads_and_own_keys_through(self):
    for snippet in ALLOWED:
      with self.subTest(snippet):
        self.assertEqual(violations(snippet), [])


if __name__ == "__main__":
  unittest.main()
