"""Where Facefinder.exe starts."""

import multiprocessing
import sys

from facefinder.cli import main

if __name__ == "__main__":
    multiprocessing.freeze_support()  # the window is another process of the same .exe
    main(sys.argv[1:] or ["app"])
