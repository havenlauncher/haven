"""One-line rename once the project has a name:  python scripts/rename.py Corvane

Replaces the PROJECT_NAME placeholder in the four files that carry it and nothing else.
"""
import pathlib
import re
import sys

FILES = ["README.md", "LICENSE", "pyproject.toml", "launcher/config.py"]


def main() -> int:
    if len(sys.argv) != 2 or not re.fullmatch(r"[A-Za-z][A-Za-z0-9_-]{1,40}", sys.argv[1]):
        print(__doc__)
        return 2
    name = sys.argv[1]
    root = pathlib.Path(__file__).resolve().parent.parent
    for rel in FILES:
        p = root / rel
        text = p.read_text(encoding="utf-8")
        new = text.replace('PROJECT_NAME = "PROJECT_NAME"', f'PROJECT_NAME = "{name}"') if rel.endswith("config.py") \
            else text.replace("PROJECT_NAME", name)
        if rel == "pyproject.toml":
            new = new.replace(f'name = "{name}"', f'name = "{name.lower()}"')
        p.write_bytes(new.encode("utf-8"))
        print(f"{rel}: {'updated' if new != text else 'no placeholder found'}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
