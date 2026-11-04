"""Refresh pinned browser assets from npm; development-only network access."""

from __future__ import annotations

import base64
import hashlib
import io
import json
import tarfile
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PINS = {"mathlive": "0.111.4", "katex": "0.19.1", "dompurify": "3.4.17"}


def main():
    vendor = ROOT / "src/ollama_web/static/vendor"
    records = []
    for name, version in PINS.items():
        source = f"https://registry.npmjs.org/{name}/{version}"
        meta = json.load(urllib.request.urlopen(source))
        payload = urllib.request.urlopen(meta["dist"]["tarball"]).read()
        integrity = "sha512-" + base64.b64encode(hashlib.sha512(payload).digest()).decode()
        assert integrity == meta["dist"]["integrity"]
        files = {}
        with tarfile.open(fileobj=io.BytesIO(payload), mode="r:gz") as archive:
            for member in archive.getmembers():
                path = member.name.removeprefix("package/")
                target = None
                if name == "mathlive" and (path == "mathlive.min.js" or path.startswith("fonts/")):
                    target = vendor / "mathlive" / path
                if name == "katex" and (
                    path in {"dist/katex.min.js", "dist/katex.min.css"}
                    or path.startswith("dist/fonts/")
                ):
                    target = vendor / path.removeprefix("dist/")
                if name == "dompurify" and path in {"dist/purify.min.js", "dist/purify.min.js.map"}:
                    target = vendor / path.removeprefix("dist/")
                if path in {"LICENSE", "LICENSE.txt"}:
                    target = vendor / "licenses" / f"{name}.txt"
                if target and member.isfile():
                    data = archive.extractfile(member).read()
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_bytes(data)
                    files[str(target.relative_to(ROOT)).replace("\\", "/")] = hashlib.sha256(
                        data
                    ).hexdigest()
        records.append(
            dict(
                name=name,
                version=version,
                source=source,
                tarball=meta["dist"]["tarball"],
                integrity=integrity,
                license=meta["license"],
                files=files,
            )
        )
    (ROOT / "docs/math-assets.json").write_text(
        json.dumps(records, indent=2) + "\n", encoding="utf-8"
    )


if __name__ == "__main__":
    main()
