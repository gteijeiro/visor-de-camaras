"""Install only the pinned, vendor-signed native libraries from a local Dahua Mac distribution."""
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile

TEAM = "MYCV2U8VPX"
ROOT = Path.home() / "Library/Application Support/VisorLocal/runtime/dahua-sdk"

def install(source):
    pins = json.loads(Path(__file__).with_name("netsdk-runtime-sha256.json").read_text())
    root = ROOT
    if root.is_symlink() or (root / "Frameworks").is_symlink():
        raise ValueError("El destino no admite enlaces.")
    root.mkdir(mode=0o700, parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=root) as temporary:
        stage = Path(temporary) / "Frameworks"
        stage.mkdir(mode=0o700)
        for name, expected in pins.items():
            original = source / name
            if original.is_symlink() or not original.is_file() or Path(name).name != name:
                raise ValueError("No se encontró la biblioteca de la versión esperada.")
            target = stage / name
            shutil.copyfile(original, target)
            target.chmod(0o500)
            with target.open("rb") as binary:
                if hashlib.file_digest(binary, "sha256").hexdigest() != expected:
                    raise ValueError("La versión de la biblioteca no coincide con la verificada.")
            subprocess.run(["/usr/bin/codesign", "--verify", "--strict", "--all-architectures",
                            f'-R=anchor apple generic and certificate leaf[subject.OU] = "{TEAM}"', str(target)],
                           check=True, capture_output=True)
        dest = root / "Frameworks"
        if dest.exists() and (not dest.is_dir() or set(p.name for p in dest.iterdir()) - set(pins)):
            raise ValueError("El destino contiene otros archivos y se conservó intacto.")
        previous = Path(temporary) / "previous"
        if dest.exists():
            os.rename(dest, previous)
        try:
            os.rename(stage, dest)
        except BaseException:
            if previous.exists():
                os.rename(previous, dest)
            raise
    print("Componente de microSD instalado y firma de Dahua verificada.")

if __name__ == "__main__":
    if sys.platform != "darwin" or len(sys.argv) != 2:
        raise SystemExit("Indicá la carpeta Frameworks de la distribución de Dahua para macOS.")
    install(Path(sys.argv[1]))
