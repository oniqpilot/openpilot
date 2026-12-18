"""The ported files are the 12.16 / Carrot ones, unchanged.

navi_turn.py is pinned by its git blob id, the same in the 12.16 release (oniqpilot b5f3039cd
opendbc_repo/opendbc/car/hyundai/navi_turn.py) and in Carrot a8506841a (added in 34c677ef6). Each BO_ block of
oniq_navi.dbc is pinned by the SHA-256 of that block in the 12.16 release's
opendbc_repo/opendbc/dbc/hyundai_canfd_generated.dbc (blob 12402be016323c272bfc4c5cb00006b8ce1dcf7c).
"""
import hashlib
import re
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parents[1]
NAVI_TURN_BLOB = "79a65d3bb5416580ca28f6ef71f48158aa4bde25"
DBC_BLOCKS = {
  0x1FA: "cf7fd986ef553e050bec2139e40d000db60bfd1e22772a5d6f31145a067d5780",
  0x380: "1d8f856dfc89df69dcdfc1e3e1185555c5d6bbe278107f3a91b9bd1b97edfd28",
  0x4A3: "2d07ce7e97bf29e3b4274b4bb0d93573bef88b208db2bdeeb47369a50da0474f",
  0x4B4: "19d58fc39f78d6378ab93a1f5529b31505d2c82fb09eb5143f2d0c1964acb81c",
  0x4B9: "474e06998b5d8ce7d29890387f7fd7e338a3ffdff9c921b0b35e8a1ac9d61f94",
  0x4BA: "26d5ab8b8dee9b0d0623bf0a853654063b8e596776b4f86c25fa53776de4615f",
  0x4BE: "a51670e37ea7b580d120fc908fff719f310f4fb55b90aab57962a54029e658db",
  0x4BF: "a704e4e344b6904c0c0db39ddc559e7b6ea8db1ef8f1a54b091b024c7a874f5c",
}


def git_blob_id(data: bytes) -> str:
  return hashlib.sha1(b"blob %d\0" % len(data) + data).hexdigest()


class TestProvenance(unittest.TestCase):
  def test_navi_turn_is_the_carrot_file(self):
    self.assertEqual(git_blob_id((HERE / "navi_turn.py").read_bytes()), NAVI_TURN_BLOB)

  def test_dbc_blocks_are_the_12_16_blocks(self):
    text = (HERE / "oniq_navi.dbc").read_text()
    blocks = {int(m.group(1)): m.group(0).rstrip("\n") for m in re.finditer(r"^BO_ (\d+) .*?(?=^\s*$)", text, re.M | re.S)}
    self.assertEqual(sorted(blocks), sorted(DBC_BLOCKS))
    for address, digest in DBC_BLOCKS.items():
      self.assertEqual(hashlib.sha256(blocks[address].encode()).hexdigest(), digest, hex(address))


if __name__ == "__main__":
  unittest.main()
