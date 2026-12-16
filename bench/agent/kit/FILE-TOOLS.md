# File tools: openpyxl + headless LibreOffice

Paths for this Mac (also printed by "session start"):

    PY=~/chiselkit-bench/venv/bin/python          # python 3.13 with openpyxl 3.1.5
    SO=~/chiselkit-bench/tools/LibreOffice.app/Contents/MacOS/soffice   # LibreOffice 26.8.3, headless

## Read and edit with openpyxl

    import openpyxl
    wb = openpyxl.load_workbook("in.xlsx")                    # formulas as text, e.g. "=SUM(B2:B9)"
    wv = openpyxl.load_workbook("in.xlsx", data_only=True)    # the values stored in the file
    wb["Sheet"]["B2"] = 1.08 * 100                            # an input
    wb["Sheet"]["C2"] = "=B2*3"                               # a formula: any string starting with "="
    wb.save("out.xlsx")

openpyxl keeps formulas but does not calculate them, and a file it saves has no calculated values. To see the effect of an
edit, recalculate with LibreOffice and read the recalculated copy.

## Recalculate with headless LibreOffice

    "$SO" --headless --norestore -env:UserInstallation=file://<PROFILE_DIR> \
          --convert-to xlsx:"Calc MS Excel 2007 XML" --outdir <OUTDIR> out.xlsx

- <PROFILE_DIR> is any writable folder (use the lo-profile path printed by "session start"); it is created on first use. Run one soffice at a time per profile.
- The recalculated copy is <OUTDIR>/out.xlsx (same file name; use a different folder than the input). Read its values with load_workbook(..., data_only=True).
- It takes about 1 to 3 seconds. soffice can exit 0 without writing a file, so check that the output exists.
- The workbooks use only SUM, MAX, AVERAGE, SUMIFS, arithmetic and defined names, which openpyxl, LibreOffice and Excel all handle.

## Deliverables

Save the file you deliver to the path the step names. Either the openpyxl-saved file or the LibreOffice-recalculated copy is fine; the
formulas must still be formulas.
