"""video_file.py: write pictures to a video with ffmpeg.

Copyright: GRANDE Robots and Aaron John Sabu
"""

from __future__ import annotations

from pathlib import Path
import shutil
import subprocess

from PySide6.QtCore import QSize
from PySide6.QtGui import QImage


class VideoFile:
    """A silent H.264 video that gets its pictures one after another."""

    RATE = 30

    def __init__(self, path: Path, size: QSize):
        """Start ffmpeg.

        Inputs:
            path: MP4 file to write; an older one is replaced.
            size: Size of every picture in pixels.
        Outputs:
            None. Raises RuntimeError when ffmpeg is not installed.
        """
        self.size, self.tool = size, self.ffmpeg()
        self.process = subprocess.Popen(
            [
                *(self.tool, "-y", "-loglevel", "error"),
                *("-f", "rawvideo", "-pix_fmt", "bgr0"),
                *("-s", f"{size.width()}x{size.height()}", "-r", str(self.RATE)),
                *("-i", "-", "-c:v", "libx264", "-preset", "slow", "-crf", "21"),
                *("-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)),
            ],
            stdin=subprocess.PIPE,
        )

    @staticmethod
    def ffmpeg() -> str:
        """The path of ffmpeg. Raises RuntimeError when it is not installed."""
        if tool := shutil.which("ffmpeg"):
            return tool
        raise RuntimeError("Install ffmpeg to write a video")

    def add(self, picture: QImage) -> None:
        """Append one picture, which must have the size of the video."""
        self.process.stdin.write(
            picture.convertToFormat(QImage.Format.Format_RGB32).constBits()
        )

    def close(self) -> None:
        """Finish the file. Raises RuntimeError when ffmpeg could not write it."""
        self.process.stdin.close()
        if self.process.wait():
            raise RuntimeError("ffmpeg could not write the video")

    @classmethod
    def animation(cls, video: Path, target: Path, start: float, seconds: float) -> None:
        """Turn a part of a video into a small animated GIF.

        Inputs:
            video: Video to read.
            target: GIF file to write; an older one is replaced.
            start: Start of the part, in seconds.
            seconds: Length of the part.
        """
        filters = (
            "fps=10,scale=880:-1:flags=lanczos,split[a][b];"
            "[a]palettegen=max_colors=80:stats_mode=diff[p];"
            "[b][p]paletteuse=dither=none:diff_mode=rectangle"
        )
        subprocess.run(
            [
                *(cls.ffmpeg(), "-y", "-loglevel", "error"),
                *("-ss", str(start), "-t", str(seconds), "-i", str(video)),
                *("-filter_complex", filters, str(target)),
            ],
            check=True,
        )
