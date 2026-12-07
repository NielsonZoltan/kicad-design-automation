"""Fetch a datasheet PDF and add it to the project's searchable text cache.

WHAT IT DOES
  Why: datasheet facts get cited by section, which means reading the PDF. Web-fetch tools often can't read PDFs
  (2026-11-16: two flash datasheets came back as raw PDF objects), so we download once and keep the text.
  The result is a plain-text (.md) copy of the datasheet, with page markers, that can be searched and quoted.

HOW TO RUN (from a project repo; the tool lives in the tools/ submodule)
  python tools/fetch_datasheet.py <url> --name "S25FL256L - Infineon - Datasheet 002-00124 Rev N" [--md DIR] [--store DIR]
  `<url>` may also be a local PDF path (e.g. a browser download).
  --md DIR     text cache folder. Default: $DATASHEET_TEXT_CACHE if set (one shared cache for all projects, e.g. a
               _text/ folder next to the PDF store), else docs/datasheets/md (gitignored in project repos)
  --store DIR  also copy the PDF here (e.g. the NZ Datasheets folder); never overwrites

PSEUDOCODE
  1. Downloads into a new temporary folder (untrusted input stays isolated), checks it's a PDF ("%PDF" header), not a
     bot-check or login page. No header spoofing: if a site serves HTML instead, download it in a browser and pass
     the file path instead of a URL.
  2. Converts with `pdftotext -layout` (Poppler), falling back to PyMuPDF if available; keeps page markers ("## p. N").
  3. Writes <md>/<name>.md (default docs/datasheets/md, gitignored in project repos) with a source header: URL, date,
     md5, pages. With --store, also copies the PDF there as <name>.pdf (adds only; never deletes or overwrites).
     (md5 = a fingerprint of the file's bytes: same md5 = same PDF, so a later re-download can be checked.)
"""
import argparse, os, hashlib, pathlib, shutil, subprocess, sys, tempfile, time, urllib.request


# -----------------------------------------------------------------------------------------------------------------
# Step 1: get the PDF into the temp folder
# -----------------------------------------------------------------------------------------------------------------
def fetch(src, folder):
    """Copy a local file, or download a URL, to folder/in.pdf. Returns that path."""
    # A local file (e.g. a browser download): just copy it in
    if pathlib.Path(src).exists():
        dst = folder / "in.pdf"
        shutil.copyfile(src, dst)
        return dst
    # A URL: plain download; the User-Agent names this tool ("datasheet-fetch") rather than spoofing a browser
    req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0 (compatible; datasheet-fetch)"})
    # TODO: no size cap: a wrong URL serving a huge file is read fully into memory
    with urllib.request.urlopen(req, timeout=60) as r:
        data = r.read()
    dst = folder / "in.pdf"
    dst.write_bytes(data)
    return dst


# -----------------------------------------------------------------------------------------------------------------
# Step 2: PDF -> text with page markers
# -----------------------------------------------------------------------------------------------------------------
def to_text(pdf):
    """Return (text, converter name). Tries pdftotext first, then PyMuPDF; exits if neither gets text out."""
    # pdftotext (Poppler): -layout keeps table columns lined up; pages are split by form-feed characters (\f)
    exe = shutil.which("pdftotext")
    if exe:
        r = subprocess.run([exe, "-layout", str(pdf), "-"], capture_output=True)
        text = r.stdout.decode("utf-8", "replace")
        # under ~1000 characters means it found almost nothing: try the other converter
        if len(text.strip()) > 1000:
            return "".join(f"\n## p. {i + 1}\n" + pg for i, pg in enumerate(text.split("\f")) if pg.strip()), "pdftotext -layout"
    # Fallback: PyMuPDF (Python module "fitz")
    try:
        import fitz
        doc = fitz.open(str(pdf))
        return "".join(f"\n## p. {i + 1}\n" + page.get_text() for i, page in enumerate(doc)), "PyMuPDF"
    except Exception as e:
        # a scanned PDF is just pictures of pages: there is no text to extract
        sys.exit(f"could not extract text ({e}); is it a scanned PDF?")


# -----------------------------------------------------------------------------------------------------------------
# Main: steps 1-3
# -----------------------------------------------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("src", help="URL or local PDF path")
    ap.add_argument("--name", required=True, help='file stem, e.g. "PART - Vendor - Doc Rev"')
    ap.add_argument("--md", default=os.environ.get("DATASHEET_TEXT_CACHE") or "docs/datasheets/md",
                    help="text cache folder (default $DATASHEET_TEXT_CACHE, else docs/datasheets/md)")
    ap.add_argument("--store", help="also copy the PDF here (e.g. the NZ Datasheets folder); never overwrites")
    a = ap.parse_args()
    # The temp folder (and the downloaded file in it) is deleted when this block ends
    with tempfile.TemporaryDirectory(prefix="datasheet_") as tmp:
        # Step 1: fetch, and refuse anything that isn't really a PDF (bot-check / login pages are HTML)
        pdf = fetch(a.src, pathlib.Path(tmp))
        raw = pdf.read_bytes()
        if not raw.startswith(b"%PDF"):
            sys.exit(f"not a PDF ({raw[:60]!r}...): the site served a web page. Download it in a browser and pass the file path.")
        md5 = hashlib.md5(raw).hexdigest()

        # Step 2: convert
        text, how = to_text(pdf)
        pages = text.count("## p. ") or "?"

        # Step 3: write the .md with a one-line source header (where it came from, when, which exact file)
        out = pathlib.Path(a.md) / f"{a.name}.md"
        # QOL: an existing .md is overwritten without notice (unlike --store); say so when the md5 differs
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(f"<!-- source: {a.src} | fetched {time.strftime('%Y-%m-%d')} | md5 {md5} | {len(raw)} bytes | "
                       f"{pages} pages | {how} -->\n\n{text}", encoding="utf-8")
        msg = f"{out} ({len(text) // 1000} kB text, {pages} pages, md5 {md5})"

        # Step 3 (optional): keep the PDF in the store; an existing file is never replaced
        if a.store:
            dst = pathlib.Path(a.store) / f"{a.name}.pdf"
            if dst.exists():
                msg += f"; store: {dst.name} already exists, left as is"
            else:
                shutil.copyfile(pdf, dst)
                msg += f"; stored {dst}"
    print(msg)


if __name__ == "__main__":
    main()
