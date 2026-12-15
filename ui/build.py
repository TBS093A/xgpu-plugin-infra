"""Compile UI sources into the root manifest consumed by both Git and HTTP installation."""
import argparse
import base64
import hashlib
import json
from pathlib import Path

UI = Path(__file__).parent
MANIFEST = UI.parent / "plugin.manifest.json"


def compile_ui():
    navigation = json.loads((UI / "navigation.json").read_text(encoding="utf-8"))
    for section in navigation["sections"]:
        pages = []
        for page_id in section["pages"]:
            page = json.loads((UI / "pages" / f"{page_id}.json").read_text(encoding="utf-8"))
            if page["id"] != page_id:
                raise ValueError(f"Incorrect page ID in {page_id}.json")
            for node in page["layout"]:
                frame = node["props"].get("frame")
                if frame:
                    script = (UI / ("workspace.js" if node["props"].get("hierarchy") else f"{page_id}.js")).read_text(encoding="utf-8")
                    digest = hashlib.sha256(script.encode()).digest()
                    frame["sha256"] = base64.b64encode(digest).decode()
            pages.append(page)
        section["pages"] = pages
    return navigation


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    manifest = json.loads(MANIFEST.read_text(encoding="utf-8"))
    compiled = compile_ui()
    if args.check:
        if manifest["ui"] != compiled:
            raise SystemExit("Run python ui/build.py to update the manifest")
    else:
        manifest["ui"] = compiled
        MANIFEST.write_text(json.dumps(manifest, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
