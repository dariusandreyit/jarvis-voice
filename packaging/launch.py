"""Entry point for the packaged Jarvis.exe (PyInstaller runs this file)."""
import multiprocessing
import sys

if __name__ == "__main__":
    multiprocessing.freeze_support()
    from jarvis.__main__ import main
    sys.exit(main())
