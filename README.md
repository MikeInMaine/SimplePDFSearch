# SimplePDFSearch

Searches one or more folders (and optionally their subfolders) for words inside PDFs. Scanned
PDFs are searched too: if a PDF has no text layer, the program reads the page
images (OCR) and adds an invisible text layer first. That file is then searchable
here, in Windows Search, in Acrobat and Edge, and by screen readers.

OCR runs entirely on your PC. Nothing is uploaded.

## Installing

1. Double-click **Install.bat**. You'll need Python 3.12; if you don't have it,
   the installer offers to install it with winget. The first install takes a few
   minutes.
2. When it finishes, SimplePDFSearch starts. A **SimplePDFSearch** shortcut is
   also added to your Desktop and Start Menu.

The program is installed to `%LOCALAPPDATA%\Programs\SimplePDFSearch`, so you can
delete the unzipped folder afterward. To update, run Install.bat from a newer
copy. If anything goes wrong, the details are in `install_log.txt` next to
Install.bat, and in `app_log.txt` in the install folder.

The program runs straight from Python rather than as a packaged .exe. Security
software often flags packaged .exe files built with PyInstaller as false
positives. (If you want a standalone .exe anyway, the GitHub workflow in
`.github/workflows` builds one on GitHub's servers.)

## Searching

1. **Folders:** click **Add folder...**. You can pick several folders at once with Ctrl+click or Shift+click. To take
   folders off the list, select them and click **Remove** or press Delete. The
   list and your option choices are remembered for next time. **Find:** type the
   word(s).
2. Use the search syntax below as needed. Hover over the **?** next to the Find
   box for a quick reminder; click it to keep the reminder open while you type.
3. Optional settings are **Whole words only** (on by default, so "acme" won't
   match "Acmeville"), **Match case**, and **Include subfolders**.
4. Press **Search** or Enter. Results appear as they're found, one row per file,
   with the text around the first match. A file with matches on several pages
   shows "N pages" and an arrow; click the arrow to list each matching page.
5. **Double-click** a result to open the PDF at that page in your web browser.
   You can also use **Open in PDF app** (your default viewer, which opens at page 1)
   or **Show in folder**. Right-clicking a result gives the same three choices.

### Search syntax

| You type | Finds pages with |
|---|---|
| `acme invoice` | both words. Words in a row must all be present. |
| `invoice \| receipt` | either word. `invoice OR receipt` (OR in capitals) works too. |
| `acme -void` | acme, but not void. `-` excludes a word, phrase or group. |
| `"boat supply"` | the exact phrase. Line breaks inside it are fine. |
| `invoic*` | invoice, invoices, invoicing... `*` stands for any letters or digits. |
| `acme (invoice \| bill)` | acme plus either invoice or bill. Parentheses group words. |

How the rules combine:

- **`|` binds tighter than AND,** as in web search engines. So
  `acme invoice | bill` means acme AND (invoice OR bill). That also applies to
  exclusions: `-void | paid` means (NOT void) OR paid. Use parentheses when in
  doubt.
- **Matching is per page:** all the required words must be on the same page.
- **Whole words only and Match case** apply to every word in the search.
- **The log shows how your search was understood,** for example
  `acme AND (invoice OR bill) AND NOT void`.
- **Highlighting:** the preview highlights the words you searched for, but not the
  excluded ones.

### Previewing a result

Click a single result to open a preview of that page on the right side of the
window, with your search words highlighted. Here's how it behaves:

- **Highlights:** they're drawn only in the preview. The PDF itself is never
  changed.
- **Navigation:** **< Prev** and **Next >** page through the file. **Open at
  page** opens the page shown in your browser.
- **Window size:** the window grows to make room for the preview when the screen
  has space. Otherwise the results area gives up some width. Drag the divider to
  resize; the preview's width is remembered.
- **Closing:** **Close preview** shrinks the window back. Clicking a result
  reopens the preview.

### More room for results

- **Hide settings:** this hides the folder list and the Scanned PDFs options. A
  one-line summary of the current settings shows in their place.
- **Hide log:** this gives the log's space to the results.
- **Resize by dragging:** with the log showing, drag the divider between results
  and log.

Both choices, plus the window's size, position and maximized state, are
remembered for next time.

### Checking files for copy, move and delete

Each file row has a checkbox. **Copy checked to...**, **Move checked to...** and
**Delete checked...** act on the checked files only.

- **Check one file:** click its box, or select its row and press Space. Clicking
  the box doesn't change which row is selected.
- **Check or uncheck everything:** click the box in the **File** column header,
  press Ctrl+A to check all, or use **Check all** / **Uncheck all** on the
  right-click menu.
- **The count of checked files** shows at the right end of the status line.

Clicking a row (not its box) selects it. The preview, **Open at page**, **Open in
PDF app** and **Show in folder** always use the selected row.

### Copying or moving the files you found

Check the files, click **Copy checked to...** or **Move checked to...** (also on
the right-click menu), and choose the destination folder.

How files are handled:

- **Name conflicts:** nothing at the destination is overwritten. A file with the
  same name gets " (2)", " (3)" and so on added to its name.
- **OCR'd copies come along.** If a file's searchable copy is in an `OCR`
  subfolder, it goes into the destination's `OCR` subfolder under the matching
  name, so later searches there reuse it.
- **Moving asks first.** Its `.bak` backup, if it has one, moves along with it.
  Moved files are taken off the results list.
- **Last destination remembered:** the folder you chose last time is offered first.

### Deleting files you found

Check the files, then click **Delete checked...** or choose **Delete checked
files...** on the right-click menu. The confirmation lists the files, and the default
button is **No**.

- **Recycle Bin:** files on your PC's own drives go to the Recycle Bin, so you can
  restore them.
- **Network and removable drives:** these have no Recycle Bin, so files there are
  deleted permanently. The confirmation warns you when that applies.
- **Companions go too:** each file's OCR copy and `.bak` backup are deleted along
  with it.
- **Results list:** deleted files are taken off the list.

### Scanned PDFs

The first search that finds a scanned PDF has to OCR it, at a few seconds per
page. After that the text layer is saved, so later searches are instant. You
choose where OCR'd files go:

- **OCR subfolder** (default): the new copies go into `<folder>\OCR\`, using the
  same subfolder layout. Your originals are never touched. Later searches read the
  OCR copy automatically.
- **Replace the original files:** the text layer is added to the files themselves.
  A `.bak` copy is kept unless you turn that off.

**OCR only (no search)** processes every scanned PDF in the folder without
searching, which is handy for preparing a big folder overnight.

Uncheck **Add a text layer** to search only the PDFs that already have text.

### When a PDF that already has text gets OCR'd

| File | Default | With the option turned on |
|---|---|---|
| Every page has text | Never OCR'd | **Re-OCR scanned pages that already have a text layer:** scanned pages carrying an old OCR layer from another program get that layer replaced |
| Some pages have text, some are image-only (mixed) | Skipped; searched with its existing text only | **Also OCR scanned pages inside PDFs that already have some text:** only the image-only pages are OCR'd |

How re-OCR decides what to redo:

- **Only scanned pages are redone.** A page counts as scanned when images cover at
  least half of it.
- **The page's existing text must be an old OCR layer or a small stamp.** An old
  OCR layer is invisible text. A small stamp is 40 or fewer visible characters,
  such as a page number or date. A page with real typed text is never touched,
  even if it has a background image.
- **Only invisible text is removed.** Visible text and the scanned image are kept,
  so a page-number stamp stays and also shows up in the new OCR text.
- **A backup always comes first.** When re-OCR replaces an original file, it
  saves the untouched original as `.bak` first, even if "keep a .bak copy" is
  off. An existing `.bak` is never overwritten, so it always holds the oldest
  original. In OCR subfolder mode the original is never changed anyway.
- **Each file is redone once.** Files OCR'd by SimplePDFSearch are marked as
  such, so re-OCR never redoes them on later runs.
- **Re-OCR also covers the image-only pages** in the same files, as if the mixed
  option were on.
The log then lists the scanned files that weren't searched.

## Running again

Running SimplePDFSearch again on the same folders only works on what's new:

- **Already-OCR'd files are skipped.** That covers OCR copies in the `OCR`
  subfolder and files SimplePDFSearch updated in place.
- **Scanned pages that had nothing readable are not retried.** Blank pages and
  photos inside an OCR'd file are left as they are.
- **Whole PDFs with no readable text are remembered and skipped.** Changing such
  a file makes it get checked again.

The log of the latest run is saved to
`%LOCALAPPDATA%\SimplePDFSearch\last_run_log.txt`.

## Limits

- Password-protected PDFs are skipped.
- Searching works page by page. Words on different pages of the same
  file don't count together.
- The invisible text uses Helvetica, which covers English and Western European
  characters.
- Handwriting and very poor scans recognize poorly.

## License

SimplePDFSearch is free software, licensed under the GNU Affero General Public
License v3.0 (AGPL-3.0). See the `LICENSE` file.

It uses [PyMuPDF](https://pymupdf.readthedocs.io/), which is also licensed under
the AGPL-3.0, and [RapidOCR](https://github.com/RapidAI/RapidOCR) for text
recognition.

## Project layout

```
SimplePDFSearch.py          entry point (what the shortcuts run)
simplepdfsearch/core.py     finding PDFs, OCR, text layer, metadata
simplepdfsearch/search.py   searching (no GUI)
simplepdfsearch/fileops.py  copy / move / delete of found files
simplepdfsearch/preview.py  page rendering with highlights
simplepdfsearch/preview_pane.py   the preview panel
simplepdfsearch/winfolders.py     Windows multi-select folder picker
simplepdfsearch/app.py      the window
Install.bat / install.ps1    one-click install + shortcuts
.github/workflows/          optional GitHub build
```
