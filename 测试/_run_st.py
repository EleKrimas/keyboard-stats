# -*- coding: utf-8 -*-
import runpy, sys, os, traceback

BASE = os.path.dirname(os.path.abspath(__file__))
log_path = os.path.join(BASE, "_st.log")

buf = []
try:
    sys.argv = ["key_stats.py", "--selftest"]
    old = sys.stdout

    class Tee(object):
        def write(self, s):
            buf.append(s)
            return len(s)

        def flush(self):
            pass

        def isatty(self):
            return False

    sys.stdout = Tee()
    sys.stderr = Tee()
    try:
        runpy.run_path(os.path.join(BASE, "key_stats.py"), run_name="__main__")
    except SystemExit as e:
        buf.append("SystemExit(%r)\n" % (e.code,))
    except BaseException:
        buf.append(traceback.format_exc())
finally:
    with open(log_path, "w", encoding="utf-8") as f:
        f.write("".join(buf))
    sys.stdout = old
