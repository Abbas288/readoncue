from pathlib import Path
from runpy import run_path

stage = Path(__file__).resolve().parents[1]
# Share ctypes signatures across all Tk tests in this process.
gui = run_path(str(stage / "src/reader_widget.pyw"))["Controller"].__init__.__globals__
