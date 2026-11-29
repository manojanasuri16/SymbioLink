# pytest runs the Python 3 PC tests. test_phone_server.py tests the phone-side
# code (Python 2.2 syntax) and must run under Python 2.7:
#   python2 tests/test_phone_server.py
collect_ignore = ["test_phone_server.py"]
