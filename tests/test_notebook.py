import ast
import json
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


class NotebookTests(unittest.TestCase):
    def test_colab_notebook_valid_and_clean(self):
        nb_path = ROOT / "colab_speed_bench.ipynb"
        nb = json.loads(nb_path.read_text(encoding="utf-8"))
        cells = nb["cells"]
        self.assertGreaterEqual(len(cells), 6)
        self.assertEqual(cells[0]["cell_type"], "markdown")

        for idx, cell in enumerate(cells):
            if cell["cell_type"] != "code":
                continue
            src = "".join(cell["source"])
            # Strip IPython `!` shell-escape lines before ast.parse
            py_lines = [line for line in src.splitlines() if not line.lstrip().startswith("!")]
            ast.parse("\n".join(py_lines), filename=f"cell_{idx}")
            if "apt-get" in src:
                code_only = "\n".join(
                    line for line in py_lines if not line.lstrip().startswith("#")
                )
                self.assertNotIn("dstat", code_only)


if __name__ == "__main__":
    unittest.main()
