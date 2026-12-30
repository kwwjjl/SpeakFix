from pathlib import Path
import hashlib
import importlib.metadata as metadata
import shutil
import sys
import zipfile

root=Path(__file__).resolve().parent
dist=root/"dist"/"SpeakFix"
vendor=root/"vendor"
assert (dist/"SpeakFix.exe").is_file()
licenses=root/"licenses"
licenses.mkdir(exist_ok=True)
for d in metadata.distributions():
    pkg=d.metadata["Name"]
    if not pkg:
        continue
    for f in d.files or ():
        if f.is_absolute() or ".." in f.parts:
            continue
        if not any(x in f.name.lower() for x in ("license","copying","notice","copyright")):
            continue
        source=Path(d.locate_file(f))
        if source.is_file() and source.stat().st_size < 2_000_000:
            dest=licenses/pkg/f
            dest.parent.mkdir(parents=True,exist_ok=True)
            shutil.copy2(source,dest)
python_license=Path(sys.base_prefix)/"LICENSE.txt"
if python_license.is_file():
    shutil.copy2(python_license,licenses/"Python-LICENSE.txt")
for pattern in ("vosk-model-small-en-us-*","LanguageTool-*","jdk*"):
    choices=[p for p in vendor.glob(pattern) if p.is_dir()]
    assert len(choices)==1,(pattern,choices)
    destination=dist/"vendor"/choices[0].name
    shutil.copytree(choices[0],destination,dirs_exist_ok=True)
for path in ("README.md","ThirdPartyNotices.txt","speakfix.ico"):
    shutil.copy2(root/path,dist/path)
shutil.copytree(licenses,dist/"licenses",dirs_exist_ok=True)
tests=dist/"tests"
tests.mkdir(exist_ok=True)
for f in (root/"tests").glob("*.wav"):
    shutil.copy2(f,tests/f.name)
print("dist bytes",sum(f.stat().st_size for f in dist.rglob("*") if f.is_file()))
print("license files",sum(1 for f in licenses.rglob("*") if f.is_file()))
print("exe sha256",hashlib.sha256((dist/"SpeakFix.exe").read_bytes()).hexdigest())
