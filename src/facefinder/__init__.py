"""Index a photo collection and find the people in it."""

import os

# Comparing faces would use the whole processor, and the computer would be slow for anything else.
# It has to be said before numpy is loaded
os.environ.setdefault("OPENBLAS_NUM_THREADS", str(max(1, (os.cpu_count() or 2) // 4)))
