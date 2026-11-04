"""Asset integrity and installed-package static serving, without browser/network."""

import hashlib
import json
from pathlib import Path

from starlette.testclient import TestClient

import ollama_web
from ollama_web.app import create_app
from ollama_web.config import settings


def test_vendored_math_integrity_and_serving(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "data_dir", str(tmp_path))
    monkeypatch.setattr(settings, "pin", "123456")
    package = Path(ollama_web.__file__).parent
    manifest = json.loads(Path("docs/math-assets.json").read_text(encoding="utf-8"))
    with TestClient(create_app()) as client:
        for library in manifest:
            assert library["files"], library["name"]
            for path, digest in library["files"].items():
                relative = path.removeprefix("src/ollama_web/")
                data = (package / relative).read_bytes()
                assert hashlib.sha256(data).hexdigest() == digest, path
                response = client.get("/" + relative)
                assert response.status_code == 200, path
                assert response.content == data, path
        for path in ["math-editor.js", "math-policy.js", "mathlive-config.js", "math-keyboard.js"]:
            assert client.get(f"/static/{path}").status_code == 200
