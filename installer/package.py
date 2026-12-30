"""Build a private-data-free installer payload from the application source."""
from pathlib import Path
import os
import re
import runpy
import sys
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo


LICENSES = (
    ("Apache License 2.0", "Apache-2.0.txt"),
    ("Ollama MIT License", "Ollama-MIT.txt"),
    ("GNU General Public License v3", "GPL-3.0.txt"),
    ("Desktop library notices", "desktop.txt"),
)


def read_notice(path):
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or unsafe notice: {path.name}")
    text = path.read_text(encoding="utf-8")
    if not text.strip():
        raise ValueError(f"Empty notice: {path.name}")
    return text


def offline_notices(root):
    """Render the repository notice as plain text and append the original licenses."""
    guide = read_notice(root / "THIRD_PARTY_NOTICES.md")

    def link(match):
        label, url = match.groups()
        return f"{label} <{url}>" if url.startswith("https://") else label

    lines = []
    for line in guide.splitlines():
        line = re.sub(r"\[([^]]+)\]\(([^)]+)\)", link, line).replace("`", "").replace("**", "")
        if line.startswith("|"):
            if line.startswith(("| Component |", "| ---")):
                continue
            component, role, terms = (field.strip() for field in line.strip("|").split("|"))
            lines.extend((component, "  " + role, "  License: " + terms, ""))
        elif line.startswith("#"):
            heading = line.lstrip("# ")
            lines.extend((heading, "=" * len(heading)))
        else:
            lines.append(line)

    for title, filename in LICENSES:
        text = read_notice(root / "docs" / "licenses" / filename)
        lines.extend(("", "=" * 72, title, "=" * 72, "", text))
    return "\n".join(lines)


def pack(root, desktop, work):
    notices = work / "THIRD_PARTY_NOTICES.txt"
    notices.write_text(offline_notices(root), encoding="utf-8-sig", newline="\r\n")
    demo = work / "OptiCue-demo.mp4"
    runpy.run_path(str(root / "tools/demo_media.py"))["create_sample"](demo)
    sources = {
        "OptiCue.exe": desktop,
        "output/demo/OptiCue-demo.mp4": demo,
        notices.name: notices,
    }
    # Same explicit paths on a Git checkout or the source distribution.
    for filename in (
        ".env.example", "speech_server/__init__.py", "speech_server/cohere_server.py",
        "app/static/index.html", "app/static/style.css", "app/static/app.js",
        "installer/resources_setup.py", "installer/models.py",
        "installer/api.lock", "installer/speech.lock", "installer/cu128.lock", "installer/cpu.lock",
    ):
        sources[filename] = root / filename
    for file in (root / "app").glob("*.py"):
        sources["app/" + file.name] = file
    if "app/main.py" not in sources:
        raise ValueError("Missing API")
    with ZipFile(work / "payload.zip", "w") as bundle:
        for name, source in sorted(sources.items()):
            if source.is_symlink() or not source.is_file():
                raise ValueError("Unexpected or missing payload file: " + name)
            data = source.read_bytes()
            if name == ".env.example":
                for line in data.decode("utf-8").splitlines():
                    key, _, value = line.partition("=")
                    if key.endswith(("_KEY", "_SECRET", "_TOKEN", "_PASSWORD")) and value.strip():
                        raise ValueError("Use a blank credential template")
            profile = os.environ.get("USERPROFILE")
            if profile and any(profile.encode(enc).lower() in data.lower() for enc in ("utf-8","utf-16le")):
                raise ValueError("Local profile path detected in " + name)
            item = ZipInfo(name)
            bundle.writestr(item, data, compress_type=ZIP_DEFLATED, compresslevel=9)


if __name__ == "__main__":
    pack(Path(__file__).resolve().parents[1], Path(sys.argv[1]), Path(sys.argv[2]))
