"""Record upstream security advisories and registry audit for pinned JS assets."""

import json
import urllib.request
from datetime import UTC, datetime

from vendor_math_assets import PINS, ROOT


def main():
    records = {}
    for name, repo in {
        "mathlive": "arnog/mathlive",
        "katex": "KaTeX/KaTeX",
        "dompurify": "cure53/DOMPurify",
    }.items():
        url = f"https://api.github.com/repos/{repo}/security-advisories?per_page=100"
        request = urllib.request.Request(url, headers={"User-Agent": "ollama-web-asset-audit"})
        values = json.load(urllib.request.urlopen(request))
        records[name] = dict(
            version=PINS[name],
            source=url,
            advisories=[
                {
                    key: a[key]
                    for key in [
                        "ghsa_id",
                        "html_url",
                        "summary",
                        "severity",
                        "published_at",
                        "updated_at",
                        "vulnerabilities",
                    ]
                }
                for a in values
            ],
        )
    url = "https://registry.npmjs.org/-/npm/v1/security/advisories/bulk"
    request = urllib.request.Request(
        url,
        data=json.dumps({k: [v] for k, v in PINS.items()}).encode(),
        headers={"Content-Type": "application/json"},
    )
    records["registry_audit"] = {
        "source": url,
        "result": json.load(urllib.request.urlopen(request)),
    }
    records["audit_date"] = datetime.now(UTC).date().isoformat()
    (ROOT / "docs/math-security-audit.json").write_text(
        json.dumps(records, indent=2) + "\n", encoding="utf-8"
    )
    print({name: len(records[name]["advisories"]) for name in PINS})
    print(records["registry_audit"])


if __name__ == "__main__":
    main()
