"""Read videos: their frames, their length, and when and where they were recorded."""

import hashlib
import os
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import av
import cv2
import numpy as np
from PIL import Image

from .metadata import Position, read_video

EXTENSIONS = {
    ".mp4", ".mov", ".m4v", ".avi", ".mkv", ".3gp", ".mts", ".m2ts", ".mpg", ".mpeg", ".wmv",
    ".webm",
}  # fmt: skip
MOST_FRAMES = 600  # a long video is looked at less often
LONGEST_GAP = 3  # seconds between complete frames for them to be enough
PIECE = 1 << 20
MAX_SIDE = 1920
SOUND = 48000  # samples of sound per second in the copies
MOST_LATE = SOUND // 20  # samples that may be missing before silence fills their place
# What the window of the program can play. The rest needs a copy
SEEN = {"h264", "vp8", "vp9", "av1"}
SIMPLE = {"yuv420p", "yuvj420p"}
HEARD = {"aac", "mp3", "opus", "vorbis"}


@dataclass
class VideoInfo:
    """What a video says about itself."""

    duration: float
    taken: str | None
    position: Position


def is_video(path: str | Path) -> bool:
    """Tell videos from photos by their name."""
    return Path(path).suffix.lower() in EXTENSIONS


def content_hash(path: Path) -> bytes:
    """Identify a video by its size and five pieces of it, as reading it all takes too long."""
    size = os.path.getsize(path)
    digest = hashlib.sha256(size.to_bytes(8, "little"))
    with open(path, "rb") as file:
        for part in range(5):
            file.seek(max(0, (size - PIECE) * part // 4))
            digest.update(file.read(PIECE))
    return digest.digest()


def _image(frame: av.VideoFrame) -> np.ndarray:
    """Turn a frame into an image, the right way up and not too large."""
    scale = min(1.0, MAX_SIDE / max(frame.width, frame.height))
    if scale < 1:
        frame = frame.reformat(int(frame.width * scale) & ~1, int(frame.height * scale) & ~1)
    image = frame.to_ndarray(format="bgr24")
    turns = round(getattr(frame, "rotation", 0) / 90) % 4
    return np.ascontiguousarray(np.rot90(image, turns)) if turns else image


def _duration(container: av.container.InputContainer) -> float:
    stream = container.streams.video[0]
    if container.duration:
        return container.duration / av.time_base
    return float((stream.duration or 0) * stream.time_base)


def read_info(path: Path) -> VideoInfo:
    """Read the length, date and position of a video."""
    with av.open(str(path)) as container:
        tags = {**container.streams.video[0].metadata, **container.metadata}
        return VideoInfo(_duration(container), *read_video(tags))


def frames(path: Path) -> Iterator[tuple[float, np.ndarray]]:
    """Yield about one frame per second, with the second it belongs to."""
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        step = max(1.0, _duration(container) / MOST_FRAMES)
        # Complete frames can be read without those in between, which is much faster
        if _gap(path) <= max(LONGEST_GAP, step):
            stream.codec_context.skip_frame = "NONKEY"
        stream.codec_context.thread_type = "AUTO"
        following = 0.0
        for frame in container.decode(stream):
            second = frame.time or 0.0
            if second + 0.05 >= following:
                following = second + step
                yield second, _image(frame)


def _gap(path: Path) -> float:
    """Return the seconds between complete frames, measured at the beginning."""
    with av.open(str(path)) as container:
        times = []
        for packet in container.demux(video=0):
            if packet.is_keyframe and packet.pts is not None:
                times.append(float(packet.pts * packet.time_base))
                if len(times) == 4:
                    break
            elif times and packet.pts is not None:
                if float(packet.pts * packet.time_base) - times[-1] > 2 * LONGEST_GAP:
                    return float("inf")
        if len(times) > 1:
            return max(b - a for a, b in zip(times, times[1:], strict=False))
        return _duration(container)


def frame_at(path: Path, second: float) -> np.ndarray:
    """Return the frame at a second."""
    with av.open(str(path)) as container:
        stream = container.streams.video[0]
        container.seek(int(second / stream.time_base), stream=stream)
        image = None
        for frame in container.decode(stream):
            image = frame
            if (frame.time or 0) + 0.02 >= second:
                break
        if image is None:
            raise ValueError("not a readable video")
        return _image(image)


def write_time(seconds: float) -> str:
    """Write a moment of a video, such as 1:05."""
    minutes, seconds = divmod(int(seconds), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}" if hours else f"{minutes}:{seconds:02}"


def looks_new(view: np.ndarray, previous: np.ndarray | None) -> bool:
    """Tell whether a frame shows something different from another."""
    if previous is None:
        return True
    first, second = (
        cv2.resize(image, (32, 32), interpolation=cv2.INTER_AREA).astype(np.int16)
        for image in (view, previous)
    )
    return float(np.abs(first - second).mean()) > 6


def plays_anywhere(path: Path) -> bool:
    """Tell whether a browser can show a video, and play its sound, as it is."""
    if path.suffix.lower() not in {".mp4", ".m4v", ".mov", ".webm"}:
        return False
    with av.open(str(path)) as container:
        picture = container.streams.video[0].codec_context
        sounds = {stream.codec_context.name for stream in container.streams.audio}
        return picture.name in SEEN and picture.pix_fmt in SIMPLE and sounds <= HEARD


def make_film(path: Path, target: Path, going: Callable[[float], bool]) -> bool:
    """Copy a whole video in a format that plays anywhere.

    It says how much is done, from 0 to 1, and stops if the answer is no.
    """
    with av.open(str(path)) as container:
        start, length = (container.start_time or 0) / av.time_base, _duration(container)
    return make_clip(path, target, start, float("inf"), lambda s: going(s / max(length, 1)))


@lru_cache(maxsize=4096)
def _size(path: Path, moment: int) -> tuple[int, int]:
    with av.open(str(path)) as container:
        picture = container.streams.video[0].codec_context
        return picture.width, picture.height


def lost_shape(copy: Path, thumb: Path) -> bool:
    """Tell whether a copy is one of those that the versions before 1.51.2 squeezed.

    They came out with this size when the sound began first, whatever the shape of the video was.
    """
    try:
        if _size(copy, copy.stat().st_mtime_ns) != (640, 480):
            return False
        with Image.open(thumb) as image:
            return abs(image.width / image.height - 4 / 3) > 0.05
    except (OSError, ValueError, LookupError):  # nothing to compare it with
        return False


def _decode(source: av.container.InputContainer, streams: list) -> Iterator[av.frame.Frame]:
    """Yield what can be read, as a damaged piece is no reason to lose the rest of a video."""
    for packet in source.demux(streams):
        try:
            found = packet.decode()
        except av.FFmpegError:
            continue
        yield from found


def _silence(samples: int) -> av.AudioFrame:
    frame = av.AudioFrame.from_ndarray(np.zeros((2, samples), np.float32), "fltp", "stereo")
    frame.sample_rate = SOUND
    return frame


def make_clip(
    path: Path,
    target: Path,
    start: float,
    length: float,
    going: Callable[[float], bool] = lambda second: True,
) -> bool:
    """Copy a piece of a video in a format that any television plays."""
    with av.open(str(path)) as source, av.open(str(target), "w", format="mp4") as out:
        pictures = source.streams.video[0]
        pictures.codec_context.thread_type = "AUTO"
        sounds = source.streams.audio[0] if source.streams.audio else None
        film = out.add_stream("libx264", rate=30, options={"preset": "veryfast", "crf": "23"})
        film.pix_fmt = "yuv420p"
        film.time_base = film.codec_context.time_base = Fraction(1, 1000)
        track = out.add_stream("aac", rate=SOUND, layout="stereo") if sounds else None
        resampler = av.AudioResampler("fltp", "stereo", SOUND)
        source.seek(int(start * av.time_base))
        last, heard = -1.0, 0
        early = []  # sound that comes before the first picture, which gives the size of the film
        for frame in _decode(source, [s for s in (pictures, sounds) if s]):
            second = (frame.time or 0.0) - start
            if isinstance(frame, av.VideoFrame):
                if second >= length:
                    break
                if second < 0 or second - last < 1 / 31:
                    continue
                if not going(second):
                    return False
                last = second
                image = _image(frame)
                scale = min(1.0, 1280 / image.shape[1], 720 / image.shape[0])
                size = [max(2, int(side * scale) & ~1) for side in image.shape[1::-1]]
                if not film.codec_context.is_open:
                    film.width, film.height = size
                image = cv2.resize(image, size, interpolation=cv2.INTER_AREA)
                copy = av.VideoFrame.from_ndarray(image, format="bgr24")
                copy.pts, copy.time_base = round(second * 1000), Fraction(1, 1000)
                out.mux(film.encode(copy))
                out.mux(early)
                early = []
            elif 0 <= second < length:
                late = round(second * SOUND) - heard
                gaps = [_silence(min(SOUND, late - i)) for i in range(0, late, SOUND)]
                for piece in (gaps if late > MOST_LATE else []) + resampler.resample(frame):
                    piece.pts, piece.time_base = heard, Fraction(1, SOUND)
                    heard += piece.samples
                    if last < 0:
                        early += track.encode(piece)
                    else:
                        out.mux(track.encode(piece))
        if last < 0:
            raise ValueError("not a readable video")
        out.mux(film.encode())
        if track:
            out.mux(track.encode())
    return True
