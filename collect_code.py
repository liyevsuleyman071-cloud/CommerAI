from pathlib import Path

# Hansı qovluğu axtarmaq istəyirsinizsə, buranı göstərin (cari qovluq üçün ".")
root_dir = Path(".")

# İstənməyən qovluqlar (məsələn, virtual mühitlər)
skip_dirs = {"venv", ".venv", "__pycache__", ".git", "node_modules"}

html_files = sorted(
    p for p in root_dir.rglob("*.html")
    if not any(part in skip_dirs for part in p.parts)
)

py_files = sorted(
    p for p in root_dir.rglob("*.py")
    if not any(part in skip_dirs for part in p.parts) and p.name != Path(__file__).name
)

def export_files(file_list, output_txt):
    with open(output_txt, "w", encoding="utf-8") as out:
        for file_path in file_list:
            out.write(f"========== {file_path.as_posix()} ==========\n")
            try:
                content = file_path.read_text(encoding="utf-8")
            except UnicodeDecodeError:
                content = file_path.read_text(encoding="latin-1")
            out.write(content)
            out.write("\n\n")

export_files(html_files, "html_kodlari.txt")
export_files(py_files, "py_kodlari.txt")

print(f"Hazırdır! {len(html_files)} HTML və {len(py_files)} PY faylı yazıldı.")