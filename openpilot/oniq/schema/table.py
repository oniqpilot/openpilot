"""Cap'n Proto ordinal tables: the wire identity of every struct field and enumerant.

A table maps (ordinal space, ordinal) -> (name, type). Group members are flattened into the
enclosing struct because groups share its ordinal space. Adapted from tools/merge_1_0/schema_ordinals.py
on feature/inherit-1-0 (stage 1a), reading schema directories instead of git revisions.

Two frozen tables live beside this file:
  stock_v1_0.tsv     openpilot v1.0 (8773a6b3, opendbc 66b40028): the core we build on. Never changes.
  fork_b5f3039c.tsv  the fork release 2026.12.16 (b5f3039c): how every old fork log was written.
"""
from __future__ import annotations

from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
STOCK_TSV = HERE / "stock_v1_0.tsv"
FORK_TSV = HERE / "fork_b5f3039c.tsv"
FORK_DIR = HERE / "fork"

# (cereal dir, car dir) of the stock tree and of the vendored fork schema
STOCK_DIRS = (ROOT / "openpilot" / "cereal", ROOT / "opendbc_repo" / "opendbc" / "car")
FORK_DIRS = (FORK_DIR / "cereal", FORK_DIR / "car")

Table = dict[tuple[str, int], tuple[str, str]]


def _type_name(t, names: dict[int, str]) -> str:
  kind = t.which()
  if kind == "list":
    return f"List({_type_name(t.list.elementType, names)})"
  if kind in ("struct", "enum", "interface"):
    return names.get(getattr(t, kind).typeId, f"0x{getattr(t, kind).typeId:x}")
  return kind


def load_modules(cereal_dir: Path, car_dir: Path) -> dict[str, object]:
  """{file name: module} of car.capnp, log.capnp, custom.capnp, deprecated.capnp, parsed with a private SchemaParser
  so a second schema (the fork's) can live in the same process as the stock one."""
  import capnp  # SchemaParser needs no import hook: whatever the process set up for `import x_capnp` is left alone
  imports = [str(cereal_dir), str(cereal_dir / "include"), str(car_dir), str(car_dir / "include")]
  parser = capnp.SchemaParser()
  modules = {"car.capnp": parser.load(str(car_dir / "car.capnp"), "/car.capnp", imports=imports)}
  for name in ("log.capnp", "custom.capnp", "deprecated.capnp"):
    modules[name] = parser.load(str(cereal_dir / name), f"/{name}", imports=imports)
  return modules


def table_from_modules(modules: dict[str, object]) -> tuple[Table, dict[str, str]]:
  """(table, {space: file name}) for every struct and enum reachable from the modules."""
  names: dict[int, str] = {}
  found: list[tuple[str, object, str]] = []

  def visit(owner, qual: str, source: str) -> None:
    for nested in owner.schema.node.nestedNodes:
      child = getattr(owner, nested.name, None)
      if child is None or not hasattr(child, "schema"):
        continue  # constants
      path = f"{qual}.{nested.name}" if qual else nested.name
      names[child.schema.node.id] = path
      found.append((path, child.schema, source))
      if child.schema.node.which() == "struct":
        visit(child, path, source)

  for source, module in modules.items():
    for nested in module.schema.node.nestedNodes:
      child = getattr(module, nested.name, None)
      if child is None or not hasattr(child, "schema"):
        continue
      names[child.schema.node.id] = nested.name
      found.append((nested.name, child.schema, source))
      if child.schema.node.which() == "struct":
        visit(child, nested.name, source)

  table: Table = {}
  sources: dict[str, str] = {}

  def add(space: str, ordinal: int, name: str, typ: str) -> None:
    key = (space, ordinal)
    if key in table and table[key] != (name, typ):
      raise ValueError(f"{space} @{ordinal} defined twice: {table[key][0]} and {name}")
    table[key] = (name, typ)

  def walk_struct(space: str, schema, prefix: str) -> None:
    for field in schema.node.struct.fields:
      if field.which() == "group":
        walk_struct(space, schema.fields[field.name].schema, f"{prefix}{field.name}.")
        continue
      add(space, field.ordinal.explicit, prefix + field.name, _type_name(field.slot.type, names))

  for path, schema, source in found:
    kind = schema.node.which()
    if kind == "struct" and not schema.node.struct.isGroup:
      sources[path] = source
      walk_struct(path, schema, "")
    elif kind == "enum":
      sources[path] = source
      for i, e in enumerate(schema.node.enum.enumerants):
        add(path, i, e.name, "enumerant")
  return table, sources


def load_table(cereal_dir: Path, car_dir: Path) -> tuple[Table, dict[str, str]]:
  return table_from_modules(load_modules(cereal_dir, car_dir))


def read_tsv(path: Path | str) -> Table:
  table: Table = {}
  with open(path) as f:
    for line in f:
      if line.startswith("#") or not line.strip():
        continue
      space, ordinal, name, typ = line.rstrip("\n").split("\t")
      table[(space, int(ordinal))] = (name, typ)
  return table


def dump(table: Table) -> str:
  return "".join(f"{s}\t{o}\t{n}\t{t}\n" for (s, o), (n, t) in sorted(table.items()))


def names_by_space(table: Table) -> dict[str, set[str]]:
  out: dict[str, set[str]] = {}
  for (space, _), (name, _) in table.items():
    out.setdefault(space, set()).add(name)
  return out


def clash(ours: Table, theirs: Table) -> list[tuple[str, int, str, str]]:
  """(space, ordinal, ours name:type, theirs name:type) wherever both define the ordinal differently."""
  rows = []
  for key in sorted(set(ours) & set(theirs)):
    if ours[key] != theirs[key]:
      rows.append((key[0], key[1], ":".join(ours[key]), ":".join(theirs[key])))
  return rows


if __name__ == "__main__":
  import sys
  which = sys.argv[1] if len(sys.argv) > 1 else "stock"
  dirs = STOCK_DIRS if which == "stock" else FORK_DIRS
  sys.stdout.write(dump(load_table(*dirs)[0]))
