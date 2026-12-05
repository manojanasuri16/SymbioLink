"""The PC package and the phone server must carry the same version, so a
rebuilt package never looks like an unchanged one to the updater."""
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _find(path, pattern):
    m = re.search(pattern, (ROOT / path).read_text(), re.M)
    assert m, "no version in %s" % path
    return m.group(1)


def test_phone_and_pc_versions_match():
    pc = _find("src/symbiolink/__init__.py", r'^__version__ = "([^"]+)"')
    phone = _find("phone/server/linkserver.py", r"^VERSION = 'symbiolink ([^']+)'")
    # a .postN release only changes the PC package (README, docs), not the phone
    pc = re.sub(r"\.post\d+$", "", pc)
    assert pc == phone, "PC %s != phone %s: bump both" % (pc, phone)
