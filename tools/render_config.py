#!/usr/bin/env python3
"""Fill the passwords into the config of a device: private/<instance>/config.* + .env -> <instance>/config.*

  tools/render_config.py isense_esp32_bed           # writes isense_esp32_bed/config.json (git-ignored, mode 600)
  tools/render_config.py --all                      # every instance in the private repo
  tools/render_config.py isense_esp32_bed --check   # writes nothing, only says if the file is up to date
  tools/render_config.py isense_esp32_bed --out F   # writes to F

The template has placeholders inside double quotes: "passphrase": "{{WIFI_PASSWORD}}". Values come from the environment,
else from .env in the repo root (see .env.example). They are never printed. Stdlib only.
Private directory: PH4_PRIVATE_DIR, default <repo>/private.
"""
import argparse
import json
import os
import re
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PLACEHOLDER = re.compile(r"\{\{\s*([A-Z][A-Z0-9_]*)\s*\}\}")
NAMES = ("config.json", "config.yaml", "config.yml")


def private_dir():
    return Path(os.environ.get("PH4_PRIVATE_DIR") or REPO / "private").expanduser()


def load_env(path):
    values = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            line = line.strip()
            if line.startswith("export "):
                line = line[7:]
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = (x.strip() for x in line.split("=", 1))
            if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
                value = value[1:-1]
            values[key] = value
    values.update({k: v for k, v in os.environ.items() if v})
    return values


def find_template(instance):
    for name in NAMES:
        path = private_dir() / instance / name
        if path.is_file():
            return path
    return None


def render(text, values, name="config"):
    missing = sorted({key for key in PLACEHOLDER.findall(text) if not values.get(key)})
    if missing:
        raise ValueError(f"{name}: not set in .env: {', '.join(missing)}")
    for match in PLACEHOLDER.finditer(text):
        if text[match.start() - 1 : match.start()] != '"' or text[match.end() : match.end() + 1] != '"':
            raise ValueError(f"{name}: {match.group(0)} has to be alone inside double quotes")
    # JSON escaping is also right for a double quoted YAML string
    result = PLACEHOLDER.sub(lambda m: json.dumps(values[m.group(1)], ensure_ascii=False)[1:-1], text)
    if name.endswith(".json"):
        json.loads(result)
    return result


def write_private(path, text):
    """Mode 600 from the first byte, replaced in one step."""
    tmp = path.with_name(path.name + ".tmp")
    tmp.unlink(missing_ok=True)
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(text)
    os.replace(tmp, path)


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("instance", nargs="*", help="directory, for example isense_esp32_bed")
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--check", action="store_true")
    ap.add_argument("--out", type=Path)
    a = ap.parse_args(argv)
    instances = [x.strip("/") for x in a.instance]
    if a.all:
        instances = sorted(p.name for p in private_dir().glob("isense_*") if find_template(p.name))
    if not instances or (a.out and len(instances) != 1):
        ap.error("give one instance, or --all without --out")
    values = load_env(REPO / ".env")
    rc = 0
    for instance in instances:
        template = find_template(instance)
        try:
            if template is None:
                raise ValueError(f"no config.json/.yaml/.yml in {private_dir() / instance}")
            text = render(template.read_text(encoding="utf-8"), values, f"{instance}/{template.name}")
        except ValueError as e:
            print(f"ERROR: {e}", file=sys.stderr)
            rc = 1
            continue
        out = a.out or REPO / instance / template.name
        same = out.exists() and out.read_text(encoding="utf-8") == text
        if a.check:
            print(f"{'up to date' if same else 'DIFFERS or missing'}: {out}")
            rc = rc if same else 1
            continue
        if same:
            os.chmod(out, 0o600)
        else:
            write_private(out, text)
        print(f"{'unchanged' if same else 'written'}: {out}")
    return rc


if __name__ == "__main__":
    sys.exit(main())
