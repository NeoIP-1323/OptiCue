"""Create a small video with two switchable text tracks for a model-free demo."""
from pathlib import Path
import subprocess
from tempfile import TemporaryDirectory


LINES = (
    ("The last train is about to leave.", "最后一班列车快要出发了。"),
    ("Our tickets are on the table.", "我们的车票在桌子上。"),
    ("Take the blue umbrella with you.", "记得带上蓝色的雨伞。"),
    ("See you at the station.", "车站见。"),
)


def create_sample(destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory() as temp:
        tracks = []
        for column, name in enumerate(("English", "Simplified Chinese")):
            path = Path(temp) / f"{name}.srt"
            path.write_text("".join(
                f"{i+1}\n00:00:{i*3:02},250 --> 00:00:{i*3+2:02},750\n{pair[column]}\n\n"
                for i, pair in enumerate(LINES)
            ), encoding="utf-8")
            tracks.extend(["-i", str(path)])

        # One indicator lights up for each caption, including during silent playback.
        filters = ["color=c=0x141a30:s=960x540:r=24:d=12"]
        for i in range(4):
            bar = f"drawbox=x={268+110*i}:y=244:w=94:h=12"
            filters.extend([bar + ":color=0x424c6c:t=fill",
                            bar + f":color=0xff9059:t=fill:enable='between(t,{3*i+.25},{3*i+2.75})'"])
        subprocess.run([
            "ffmpeg", "-nostdin", "-v", "error", "-n",
            "-f", "lavfi", "-i", ",".join(filters), *tracks,
            "-map", "0:v", "-map", "1:s", "-map", "2:s",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:s", "mov_text",
            "-metadata:s:s:0", "language=eng", "-metadata:s:s:0", "handler_name=English",
            "-metadata:s:s:1", "language=zho", "-metadata:s:s:1", "handler_name=Simplified Chinese",
            "-movflags", "+faststart", str(destination),
        ], check=True)


if __name__ == "__main__":
    sample = Path("output/demo/OptiCue-demo.mp4")
    if not sample.exists():
        create_sample(sample)
    print(sample.resolve())
