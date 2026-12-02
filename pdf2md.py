"""PDF -> searchable Markdown with one '## p. N' heading per page (cite pages from grep hits).

Output is for searching, not reading: plain text per page (PyMuPDF, reading order). Rotated tables come out
scrambled; use vendor data (e.g. CubeMX XML) for pin tables. Vendor text is copyrighted: write it to a gitignored
folder (docs/datasheets/md/).

Run: python -I tools/pdf2md.py <out dir> <pdf> [<pdf> ...]      (needs PyMuPDF: pip install pymupdf)
From a project repo (<template> = your ai-hardware-design-template clone, wherever it is):
     python -I <template>/tools/pdf2md.py docs/datasheets/md "<datasheet store>/<file>.pdf"
Master copy (moved here from the STM32N6 repos 2026-11-23).
"""
import pathlib, sys
import pymupdf

out = pathlib.Path(sys.argv[1]); out.mkdir(parents=True, exist_ok=True)
for src in map(pathlib.Path, sys.argv[2:]):
    doc = pymupdf.open(src)
    parts = [f"# {src.stem}\n\nSource: `{src.name}` ({doc.page_count} pages). Text extract for search; cite the PDF.\n"]
    for i, page in enumerate(doc, 1):
        parts.append(f"\n## p. {i}\n\n{page.get_text('text', sort=True).strip()}\n")
    dst = out / (src.stem + ".md")
    dst.write_text("".join(parts), encoding="utf-8")
    print(f"{dst.name}: {doc.page_count} pages, {dst.stat().st_size // 1024} KB", flush=True)
