from pathlib import Path
import hashlib
import shutil
import zipfile

root=Path(__file__).resolve().parent
dist=root/"dist"/"SpeakFix"
for name in ("SelfTest.json","Smoke.json","WindowsSmoke.json","ListenFixture.json","PackagedSelfTest.json","PackagedWindowsSmoke.json"):
    p=root/"tests"/name
    if p.is_file():
        shutil.copy2(p,dist/"tests"/name)

def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f,"sha256").hexdigest()

manifest=dist/"Checksums.txt"
payloads=[f for f in dist.rglob("*") if f.is_file() and f!=manifest]
manifest.write_text("\n".join(f"{digest(f)}  {f.relative_to(dist).as_posix()}" for f in sorted(payloads))+"\n",encoding="utf-8")

sources=[root/n for n in ["main.py","engine.py","app.py","qa.py","requirements.txt","requirements-lock.txt","build.ps1","package.py","finalize.py","speakfix.ico","README.md","ThirdPartyNotices.txt"]]
sources+=list((root/"licenses").rglob("*"))
for p in (root/"tests").rglob("*"):
    if p.is_file() and p.suffix.lower() in {".wav",".py",".json"} and "__pycache__" not in p.parts and "Reviewer" not in p.name:
        sources.append(p)
files=sorted(set(p for p in sources if p.is_file()))
archive=root/"SpeakFix-Source.zip"
with zipfile.ZipFile(archive,"w",zipfile.ZIP_DEFLATED,compresslevel=6) as z:
    for p in files:
        z.write(p,p.relative_to(root).as_posix())
    z.writestr("SourceChecksums.txt","\n".join(f"{digest(p)}  {p.relative_to(root).as_posix()}" for p in files)+"\n")
with zipfile.ZipFile(archive) as z:
    assert z.testzip() is None
    assert len(z.namelist())==len(files)+1
    for p in files:
        assert z.read(p.relative_to(root).as_posix())==p.read_bytes()
print("dist files",len(payloads),"dist total bytes",sum(p.stat().st_size for p in payloads))
print("source zip",archive.stat().st_size,len(files)+1,"members",digest(archive))
