# Running checks

Run from the project root.

```powershell
python -m unittest discover -s tests -t . -v
python -m tests.test_end_to_end
python -m tests.test_unified_workflows
python -m tests.test_corner_neighborhood
```

The OCR and desktop preview tests skip when Tesseract, `pytesseract`, or a
working Tk installation is unavailable. To compare the color tracer against
real artwork, pass image paths to `python -m tests.test_color_samples`.
