"""
collect_code.py — Qovluqdakı .py, .html, .js, .css fayllarını bir .txt faylına yığır.

İstifadə:
      python collect_code.py                   # cari qovluq → code_dump.txt
    python collect_code.py ./CommerAI          # qovluq göstər → code_dump.txt
    python collect_code.py ./CommerAI out.txt  # qovluq + çıxış faylı
"""

import os
import sys
from pathlib import Path

EXTENSIONS = {".py", ".html", ".js", ".css"}

# Bu qovluqları keç
SKIP_DIRS = {
    ".git", ".venv", "venv", "env", "__pycache__", "node_modules",
    ".idea", ".vscode", ".pytest_cache", ".mypy_cache", "dist", "build",
    ".next", "staticfiles", "migrations",
}

# Çıxış faylının özünü və bu skripti daxil etmə
SKIP_FILES = {"collect_code.py"}


def collect(root: Path, out_path: Path) -> int:
    files = []
    for dirpath, dirnames, filenames in os.walk(root):
        # Skip qovluqları çıxar
        dirnames[:] = [d for d in dirnames if d not in SKIP_DIRS]

        for name in filenames:
            p = Path(dirpath) / name
            if p.suffix.lower() not in EXTENSIONS:
                continue
            if p.name in SKIP_FILES:
                continue
            if p.resolve() == out_path.resolve():
                continue
            files.append(p)

    # Sabit sıra: əvvəl .py, sonra .html, .js, .css; hər qrupda əlifba ilə
    order = {".py": 0, ".html": 1, ".js": 2, ".css": 3}
    files.sort(key=lambda p: (order.get(p.suffix.lower(), 99), str(p).lower()))

    with out_path.open("w", encoding="utf-8") as out:
        out.write(f"# CommerAI / kod dumpı\n")
        out.write(f"# Kök qovluq: {root.resolve()}\n")
        out.write(f"# Fayl sayı: {len(files)}\n")
        out.write(f"# Uzantılar: {', '.join(sorted(EXTENSIONS))}\n")
        out.write("=" * 80 + "\n\n")

        total_lines = 0
        for p in files:
            rel = p.relative_to(root)
            try:
                text = p.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                text = p.read_text(encoding="utf-8", errors="replace")
            except Exception as e:
                out.write(f"\n### XƏTA: {rel} oxunmadı ({e})\n")
                continue

            lines = text.count("\n") + (0 if text.endswith("\n") else 1)
            total_lines += lines

            out.write(f"\n{'=' * 80}\n")
            out.write(f"### FAYL: {rel}\n")
            out.write(f"### Sətir: {lines}\n")
            out.write(f"{'=' * 80}\n\n")
            out.write(text)
            if not text.endswith("\n"):
                out.write("\n")

        out.write(f"\n{'=' * 80}\n")
        out.write(f"# Cəmi: {len(files)} fayl, {total_lines} sətir\n")

    return len(files)


def main() -> None:
    root = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path.cwd()
    out_path = Path(sys.argv[2]).resolve() if len(sys.argv) > 2 else (root / "code_dump.txt")

    if not root.is_dir():
        print(f"Xəta: '{root}' qovluq deyil.")
        sys.exit(1)

    n = collect(root, out_path)
    size_kb = out_path.stat().st_size / 1024
    print(f"✓ {n} fayl yığıldı → {out_path}  ({size_kb:.1f} KB)")


if __name__ == "__main__":
    main()