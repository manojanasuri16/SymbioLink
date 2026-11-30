# pytest runs the Python 3 PC tests. test_phone_server.py tests the phone-side
# code (Python 2.2 syntax) and must run under Python 2.7:
#   python2 tests/test_phone_server.py
collect_ignore = ["test_phone_server.py", "test_phone_link.py", "test_features.py"]

# Keep pairing keys and state written by in-process tests out of the real
# ~/.config/symbiolink.
import os as _os
import tempfile as _tempfile

_os.environ["XDG_CONFIG_HOME"] = _tempfile.mkdtemp(prefix="symdb-test-cfg-")
