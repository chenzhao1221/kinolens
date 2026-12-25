"""Create the Windows source ZIP from the same files as the tested sdist."""
import tarfile
import zipfile
from pathlib import Path

dist = Path("dist")
archive, = dist.glob("kinolens-*.tar.gz")
target = dist / (archive.name.removesuffix(".tar.gz") + "-windows.zip")
with tarfile.open(archive) as src, zipfile.ZipFile(target, "w", zipfile.ZIP_DEFLATED) as out:
    for item in src:
        if item.isfile():
            with src.extractfile(item) as f:
                content = f.read()
            if item.name.endswith(".cmd"):
                content = content.replace(b"\r\n", b"\n").replace(b"\n", b"\r\n")
            out.writestr(item.name, content)
print(target)
