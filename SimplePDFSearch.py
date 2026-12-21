"""Entry point. The installer's shortcuts run this with pythonw.exe (no console window)."""
import os
import sys

# pythonw.exe has no console, so print() and library warnings would have nowhere
# to go. Send them to a log file next to the program instead.
if sys.stdout is None or sys.stderr is None:
    log_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "app_log.txt")
    log_file = open(log_path, mode="a", encoding="utf-8", buffering=1)
    sys.stdout = sys.stdout or log_file
    sys.stderr = sys.stderr or log_file

from simplepdfsearch.app import main  # noqa: E402

if __name__ == "__main__":
    main()
