import io

import numpy as np
import pytest
from PIL import Image

from facefinder import db
from facefinder.engine import decode
from facefinder.metadata import read_photo


@pytest.fixture
def heic():
    """A photo as those of an iPhone held upright: blue above and red below once it is turned."""
    pixels = np.zeros((60, 120, 3), np.uint8)
    pixels[:, :60], pixels[:, 60:] = (0, 0, 255), (255, 0, 0)
    photo, exif, data = Image.fromarray(pixels), Image.Exif(), io.BytesIO()
    exif[274] = 6
    exif[306] = "2023:08:05 12:00:00"
    exif[0x8825] = {1: "N", 2: (41.0, 53.0, 24.0), 3: "E", 4: (12.0, 29.0, 32.0)}
    photo.save(data, "HEIF", exif=exif.tobytes(), quality=95)
    return data.getvalue()


def test_a_photo_of_an_iphone_is_read(heic):
    image = decode(heic)
    assert image.shape == (120, 60, 3)
    assert image[10, 30, 0] > 200 and image[10, 30, 2] < 60  # blue, in the order of OpenCV
    assert image[110, 30, 2] > 200 and image[110, 30, 0] < 60
    taken, (latitude, longitude) = read_photo(heic)
    assert taken.startswith("2023-08-05")
    assert round(latitude, 2) == 41.89 and round(longitude, 2) == 12.49
    with pytest.raises(ValueError):
        decode(heic[: len(heic) // 2])
    with pytest.raises(ValueError):
        decode(b"not a photo")


def test_it_is_like_the_rest(con, photos, index, heic):
    (photos / "IMG_1.HEIC").write_bytes(heic)
    index()
    (photo, taken) = con.execute(
        "SELECT photo_id, taken FROM files JOIN photos p ON p.id = photo_id WHERE path LIKE '%HEIC'"
    ).fetchone()
    assert taken.startswith("2023-08-05")
    preview = index.media.get("preview", photo)
    with Image.open(preview) as copy:  # the browser and the television only see this one
        assert copy.format == "JPEG" and copy.size == (60, 120)
    assert index.media.size(db.files_of(con, photo)[0]) == (60, 120)


def test_the_disk_of_the_television_has_it_as_a_jpeg(con, photos, index, heic, tmp_path):
    from types import SimpleNamespace

    from facefinder.disk import _copy

    (photos / "IMG_1.HEIC").write_bytes(heic)
    index()
    row = con.execute("SELECT photo_id FROM files WHERE path LIKE '%HEIC'").fetchone()
    photo = SimpleNamespace(id=row[0], duration=None)
    for original in (True, False):
        target = tmp_path / f"{original}.jpg"
        _copy(con, index.media, photo, target, original)
        with Image.open(target) as copy:
            assert copy.format == "JPEG" and copy.size == (60, 120)
