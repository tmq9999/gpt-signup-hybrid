import py_compile
import sys

for path in ["browser_phase.py", "_browser_retry.py", "session_phase.py"]:
    try:
        py_compile.compile(path, doraise=True)
        print(f"[PASS] {path} compiled successfully")
    except Exception as e:
        print(f"[FAIL] {path}: {e}")
        sys.exit(1)
print("All files compiled successfully.")
