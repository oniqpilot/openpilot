"""The bridge only reads openpilot: no publishing, no CAN, and Params writes only to its own Ionview* keys.

The guard walks the code that ships (bridged.py and the vendored ionview_bridge/, not these tests) and flags:
- PubMaster, PubSocket, pub_sock: anything that can publish on msgq;
- sendcan, as a name or inside a string;
- a Params write (put*, remove, clear_all) whose key is not a string literal starting with "Ionview",
  or one of the few literal keys a non-bridge file in this package owns (OTHER_KEYS);
- a Params object the guard cannot follow: Params() bound to a name without "params" in it, or passed along.
A Params write is a write method called on Params(...) or on a name or attribute containing "params".
"""
import ast
from pathlib import Path

import pytest

HERE = Path(__file__).resolve().parents[1]
PUBLISHERS = {"PubMaster", "PubSocket", "pub_sock"}
WRITES = {"put", "put_bool", "put_int", "put_float", "put_nonblocking", "put_bool_nonblocking", "remove", "clear_all"}
OWN_PREFIX = "Ionview"
# Files here that are not the bridge, and the only other keys each may write.
OTHER_KEYS = {
  "release_info.py": frozenset({"IonpilotNewRelease"}),
  # adopt_target copies the slot into the adopted pick; reseed_target puts it back into the slot at manager_init
  "update_policy.py": frozenset({"IonpilotTargetBranch", "UpdaterTargetBranch"}),
}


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


def test_the_guard_covers_the_daemon_and_the_vendored_package():
  names = {p.relative_to(HERE).as_posix() for p in shipped_files()}
  assert {"bridged.py", "ionview_bridge/server.py", "ionview_bridge/live.py", "ionview_bridge/__main__.py"} <= names


@pytest.mark.parametrize("path", shipped_files(), ids=lambda p: p.relative_to(HERE).as_posix())
def test_shipped_code_cannot_publish_send_can_or_write_other_params(path):
  assert violations(path.read_text(), OTHER_KEYS.get(path.relative_to(HERE).as_posix(), frozenset())) == []


def test_release_info_is_guarded_and_may_write_only_its_own_keys():
  assert "release_info.py" in {p.relative_to(HERE).as_posix() for p in shipped_files()}
  keys = OTHER_KEYS["release_info.py"]
  assert violations("params.put('IonpilotNewRelease', v)\nparams.remove('IonpilotNewRelease')", keys) == []
  for snippet in ("params.put('IonpilotUpdateMode', 1)", "params.put('UpdaterTargetBranch', b)", "params.put(key, v)"):
    assert violations(snippet, keys), snippet
  assert violations("params.put('IonpilotNewRelease', v)"), "the bridge itself may not write it"


def test_update_policy_may_write_only_the_adopted_pick_and_the_slot():
  assert "update_policy.py" in {p.relative_to(HERE).as_posix() for p in shipped_files()}
  keys = OTHER_KEYS["update_policy.py"]
  assert violations("params.put('IonpilotTargetBranch', b)\nparams.put('UpdaterTargetBranch', b)", keys) == []
  for snippet in ("params.put('IonpilotCheckedPick', b)", "params.put('IonpilotUpdateMode', 1)", "params.put(key, v)"):
    assert violations(snippet, keys), snippet


@pytest.mark.parametrize("snippet", [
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
  "params.put(f'Ionview{x}', value)",
  "params.remove('CarParams')",
  "Params().clear_all()",
  "p = Params()",
  "use(Params())",
  "def f(p: Params): pass",
])
def test_the_guard_catches_each_kind_of_write(snippet):
  assert violations(snippet), snippet


@pytest.mark.parametrize("snippet", [
  "params.put('IonviewBridgeStatus', status)",
  "self.params.put_bool('IonviewBridgeTripped', True)",
  "params.remove('IonviewBridgeStatus')",
  "Params().get('CarParams')",
  "params = Params()",
  "self.params = Params()",
  "def f(params: Params): pass",
  "self.remove(ws)",
  "slot.put_nowait(frame)",
  "messaging.sub_sock('carState', conflate=True)",
])
def test_the_guard_lets_reads_and_own_keys_through(snippet):
  assert violations(snippet) == [], snippet
