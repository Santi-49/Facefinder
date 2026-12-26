"""Write static/labels.npz, what the labels of the trips look like.

Usage: make_labels.py MODELS PHOTOS. The second is a folder with some hundreds of ordinary photos,
not only of trips: they say how much any photo is like each label, to compare all the labels.
"""

import sys
from pathlib import Path

import cv2
import numpy as np

from facefinder.labels import FILE, LABELS, ORDINARY
from facefinder.look import Looker, Words, shrink_view

models, photos = map(Path, sys.argv[1:3])
words, looker = Words(models), Looker(models)
said = [words.describe(one) + words.describe(other) for one, other in LABELS.values()]
said += [words.describe(text) for text in ORDINARY]
vectors = np.array([vector / np.linalg.norm(vector) for vector in said])
images = filter(lambda image: image is not None, map(cv2.imread, map(str, photos.rglob("*.jpg"))))
like = np.array([looker.describe(shrink_view(image)) for image in images]) @ vectors.T
np.savez(
    FILE,
    vectors=vectors.astype(np.float16),
    usual=np.median(like, axis=0).astype(np.float32),
    spread=like.std(axis=0).astype(np.float32),
)
