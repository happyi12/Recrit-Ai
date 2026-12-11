import os
import sys

venv = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
site_packages = os.path.join(venv, ".venv312", "Lib", "site-packages")

dll_dirs = [
    os.path.join(site_packages, "pymupdf"),
    os.path.join(site_packages, "torch", "lib"),
    os.path.join(site_packages, "numpy.libs"),
    os.path.join(site_packages, "scipy.libs"),
]

for dll_dir in dll_dirs:
    if os.path.isdir(dll_dir):
        os.add_dll_directory(dll_dir)
        os.environ["PATH"] = dll_dir + os.pathsep + os.environ.get("PATH", "")

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import app


if __name__ == "__main__":
    app.app.run(debug=False, host="0.0.0.0", port=int(os.environ.get("PORT", 5000)), threaded=True)
