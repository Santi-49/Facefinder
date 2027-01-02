"""With the disk of the photos unplugged, nothing waits for photos that cannot be read."""

import time
from pathlib import Path


def test_the_photos_of_a_missing_disk_are_not_chosen(saver, con):
    everything = saver._find_out_of_reach(con)
    assert everything == set()
    folders = [Path(path) for (path,) in con.execute("SELECT path FROM folders WHERE active")]
    saver.miss(folders)
    out = saver._find_out_of_reach(con)
    photos = {photo for (photo,) in con.execute("SELECT DISTINCT photo_id FROM files") if photo}
    assert out and out <= photos
    kept = min(out)
    saver._media.save("preview", kept, b"a copy")
    assert kept not in saver._find_out_of_reach(con)
    other = max(out)
    digest = con.execute("SELECT hash FROM photos WHERE id = ?", (other,)).fetchone()[0]
    saver.near = lambda: {digest.hex()}  # another computer has it
    assert other not in saver._find_out_of_reach(con)


def test_a_photo_that_cannot_be_read_does_not_look_at_all_of_them_again(saver):
    saver._loaded = before = time.time()
    saver._drop({1})
    assert saver._loaded == before
    saver._forget({1})
    assert saver._loaded == 0
